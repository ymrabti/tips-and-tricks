import json
import re
import shlex
import sys
import tkinter as tk
import tkinter.font as tkfont
import urllib.parse
from tkinter import filedialog

# --- Parsing (pure, testable) -------------------------------------------------

_XY = re.compile(r"^\s*(-?[\d.]+(?:[eE][-+]?\d+)?)[\s,;]+(-?[\d.]+(?:[eE][-+]?\d+)?)(.*)$")


class LineError(ValueError):
    def __init__(self, line_no: int, msg: str):
        super().__init__(f"Line {line_no}: {msg}")
        self.line_no = line_no


def _coerce(value: str):
    try:
        return json.loads(value)  # 12 -> int, 3.5 -> float, true -> bool, null -> None
    except ValueError:
        return value


def parse_line(line: str, line_no: int = 1) -> tuple[float, float, dict]:
    """Parse 'X Y key1:value1 key2:"value with spaces"' into (x, y, props)."""
    m = _XY.match(line)
    if not m:
        raise LineError(line_no, f"expected 'X Y key:value …', got '{line.strip()}'")
    try:
        x, y = float(m[1]), float(m[2])
    except ValueError:
        raise LineError(line_no, f"invalid number in '{line.strip()}'") from None
    try:
        tokens = shlex.split(m[3])
    except ValueError as e:
        raise LineError(line_no, str(e)) from None
    props = {}
    for tok in tokens:
        key, sep, value = tok.partition(":")
        if not sep or not key:
            raise LineError(line_no, f"expected key:value, got '{tok}'")
        props[key] = _coerce(value)
    return x, y, props


# --- Apple HIG–inspired palette & type ----------------------------------------


class Palette:
    BG = "#F5F5F7"
    CARD = "#FFFFFF"
    HAIRLINE = "#D2D2D7"
    TEXT = "#1D1D1F"
    SECONDARY = "#6E6E73"
    ACCENT = "#007AFF"
    ACCENT_HOVER = "#0062CC"
    SUCCESS = "#34C759"
    ERROR = "#FF3B30"
    ERROR_SOFT = "#FFE5E3"
    CODE = "#FBFBFD"
    FILL = "#E8E8ED"  # segmented track / secondary button
    FILL_HOVER = "#DCDCE1"


def _pick(families: set[str], *names: str) -> str:
    return next((n for n in names if n in families), names[-1])


# --- App ----------------------------------------------------------------------

SAMPLE = '818043 457664 name:"Point A" id:1\n807488 449167 name:"Point B" id:2'


class GeoJsonConverterApp:
    def __init__(self, root: tk.Tk):
        from pyproj import Transformer  # lazy: keeps --selftest dependency-free

        self.root = root
        self.root.title("Merchich → WGS 84")
        self.root.geometry("980x640")
        self.root.minsize(760, 520)
        self.root.configure(bg=Palette.BG)

        # EPSG:26191 Merchich / Nord Maroc -> WGS 84
        self.transformer = Transformer.from_crs("EPSG:26191", "EPSG:4326", always_xy=True)
        self._pending = None

        fams = set(tkfont.families(root))
        ui = _pick(fams, "Segoe UI Variable Text", "Segoe UI", "Helvetica")
        ui_display = _pick(fams, "Segoe UI Variable Display", "Segoe UI Semibold", ui)
        mono = _pick(fams, "Cascadia Mono", "Consolas", "Courier New")
        self.f_title = (ui_display, 20, "bold")
        self.f_head = (ui, 11, "bold")
        self.f_body = (ui, 10)
        self.f_caption = (ui, 9)
        self.f_mono = (mono, 10)

        self._build_ui()
        self._bind_shortcuts()
        self.convert_coordinates()

    # ---- widgets ----

    def _build_ui(self):
        P = Palette
        main = tk.Frame(self.root, bg=P.BG, padx=24, pady=20)
        main.pack(fill=tk.BOTH, expand=True)

        # Header
        tk.Label(main, text="Merchich → WGS 84", font=self.f_title, bg=P.BG, fg=P.TEXT).pack(anchor=tk.W)
        tk.Label(
            main, text="Convert EPSG:26191 coordinates to GeoJSON (EPSG:4326)",
            font=self.f_body, bg=P.BG, fg=P.SECONDARY,
        ).pack(anchor=tk.W, pady=(2, 16))

        # Toolbar
        bar = tk.Frame(main, bg=P.BG)
        bar.pack(fill=tk.X, pady=(0, 16))
        self.geom_type_var = tk.StringVar(value="Point")
        self.structure_var = tk.StringVar(value="FeatureCollection")
        self._segmented(bar, "Geometry", self.geom_type_var,
                        [("Point", "Point"), ("Line", "LineString"), ("Polygon", "Polygon")])
        self._segmented(bar, "Output", self.structure_var,
                        [("Collection", "FeatureCollection"), ("Geometry", "Geometry Only")])
        self.use_api_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            bar, text="ArcGIS REST URL", variable=self.use_api_var, command=self.convert_coordinates,
            font=self.f_body, bg=P.BG, fg=P.TEXT, activebackground=P.BG, selectcolor=P.CARD,
            bd=0, highlightthickness=0, cursor="hand2",
        ).pack(side=tk.LEFT, padx=(8, 0))

        # Cards
        paned = tk.PanedWindow(main, orient=tk.HORIZONTAL, bg=P.BG, sashwidth=12, bd=0)
        paned.pack(fill=tk.BOTH, expand=True)

        in_card, in_body = self._card(paned, "Input", "EPSG:26191")
        tk.Label(
            in_body, text='One point per line:  X Y key:value key:"value with spaces"',
            font=self.f_caption, bg=P.CARD, fg=P.SECONDARY, anchor=tk.W,
        ).pack(fill=tk.X, pady=(0, 8))
        self.input_text = self._text(in_body, bg=P.CARD)
        self.input_text.insert("1.0", SAMPLE)
        self.input_text.tag_configure("error", background=P.ERROR_SOFT)
        self.input_text.edit_modified(False)
        self.input_text.bind("<<Modified>>", self._on_modified)
        paned.add(in_card, minsize=300, stretch="always")

        out_card, out_body = self._card(paned, "GeoJSON", "EPSG:4326")
        self.output_text = self._text(out_body, bg=P.CODE)
        self.output_text.configure(state=tk.DISABLED)
        paned.add(out_card, minsize=320, stretch="always")
        self.root.after_idle(lambda: paned.sash_place(0, int(paned.winfo_width() * 0.42), 0))

        # Footer: status (left), actions (right, primary last)
        foot = tk.Frame(main, bg=P.BG)
        foot.pack(fill=tk.X, pady=(16, 0))
        self.status_dot = tk.Label(foot, text="●", font=self.f_caption, bg=P.BG, fg=P.SECONDARY)
        self.status_dot.pack(side=tk.LEFT)
        self.status_var = tk.StringVar(value="Ready")
        tk.Label(foot, textvariable=self.status_var, font=self.f_body, bg=P.BG, fg=P.SECONDARY).pack(
            side=tk.LEFT, padx=(6, 0)
        )

        self.copy_btn = self._button(foot, "Copy", self.copy_to_clipboard, P.ACCENT, P.ACCENT_HOVER, "#FFFFFF")
        self.copy_btn.pack(side=tk.RIGHT)
        self._button(foot, "Save…", self.save_geojson, P.FILL, P.FILL_HOVER, P.TEXT).pack(side=tk.RIGHT, padx=8)
        self._button(foot, "Clear", self.clear_all, P.BG, P.FILL, P.ACCENT).pack(side=tk.RIGHT)

    def _card(self, parent, title: str, subtitle: str):
        P = Palette
        border = tk.Frame(parent, bg=P.HAIRLINE, padx=1, pady=1)
        body = tk.Frame(border, bg=P.CARD, padx=16, pady=14)
        body.pack(fill=tk.BOTH, expand=True)
        head = tk.Frame(body, bg=P.CARD)
        head.pack(fill=tk.X, pady=(0, 4))
        tk.Label(head, text=title, font=self.f_head, bg=P.CARD, fg=P.TEXT).pack(side=tk.LEFT)
        tk.Label(head, text=subtitle, font=self.f_caption, bg=P.CARD, fg=P.SECONDARY).pack(
            side=tk.LEFT, padx=(8, 0), pady=(2, 0)
        )
        return border, body

    def _text(self, parent, bg: str) -> tk.Text:
        P = Palette
        holder = tk.Frame(parent, bg=bg)
        holder.pack(fill=tk.BOTH, expand=True)
        txt = tk.Text(
            holder, font=self.f_mono, wrap=tk.NONE, bg=bg, fg=P.TEXT, insertbackground=P.ACCENT,
            selectbackground="#B3D7FF", selectforeground=P.TEXT, relief=tk.FLAT, bd=0,
            highlightthickness=0, padx=4, pady=4, undo=True,
        )
        ys = tk.Scrollbar(holder, orient=tk.VERTICAL, command=txt.yview, width=10)
        xs = tk.Scrollbar(holder, orient=tk.HORIZONTAL, command=txt.xview, width=10)
        txt.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        ys.pack(side=tk.RIGHT, fill=tk.Y)
        xs.pack(side=tk.BOTTOM, fill=tk.X)
        txt.pack(fill=tk.BOTH, expand=True)
        return txt

    def _segmented(self, parent, label: str, var: tk.StringVar, options):
        P = Palette
        tk.Label(parent, text=label, font=self.f_caption, bg=P.BG, fg=P.SECONDARY).pack(side=tk.LEFT, padx=(0, 8))
        track = tk.Frame(parent, bg=P.FILL, padx=2, pady=2)
        track.pack(side=tk.LEFT, padx=(0, 24))
        segs = {}

        def paint(*_):
            for value, seg in segs.items():
                on = var.get() == value
                seg.configure(bg=P.CARD if on else P.FILL, fg=P.TEXT if on else P.SECONDARY,
                              font=(self.f_body[0], self.f_body[1], "bold" if on else "normal"))

        def pick(value):
            var.set(value)
            self.convert_coordinates()

        for text, value in options:
            seg = tk.Label(track, text=text, font=self.f_body, padx=14, pady=4, cursor="hand2")
            seg.pack(side=tk.LEFT, padx=1)
            seg.bind("<Button-1>", lambda _e, v=value: pick(v))
            segs[value] = seg
        var.trace_add("write", paint)
        paint()

    def _button(self, parent, text, command, bg, hover, fg) -> tk.Label:
        btn = tk.Label(parent, text=text, font=(self.f_body[0], self.f_body[1], "bold"),
                       bg=bg, fg=fg, padx=16, pady=6, cursor="hand2")
        btn.bind("<Button-1>", lambda _e: command())
        btn.bind("<Enter>", lambda _e: btn.configure(bg=hover))
        btn.bind("<Leave>", lambda _e: btn.configure(bg=bg))
        return btn

    def _bind_shortcuts(self):
        self.root.bind("<Control-Shift-C>", lambda _e: self.copy_to_clipboard())
        self.root.bind("<Control-s>", lambda _e: self.save_geojson())
        self.root.bind("<Escape>", lambda _e: self._status("Ready", Palette.SECONDARY))

    # ---- behaviour ----

    def _on_modified(self, _event=None):
        if not self.input_text.edit_modified():
            return
        self.input_text.edit_modified(False)
        if self._pending:
            self.root.after_cancel(self._pending)
        self._pending = self.root.after(250, self.convert_coordinates)

    def _status(self, text: str, color: str):
        self.status_var.set(text)
        self.status_dot.configure(fg=color)

    def _set_output(self, text: str):
        self.output_text.configure(state=tk.NORMAL)
        self.output_text.delete("1.0", tk.END)
        self.output_text.insert("1.0", text)
        self.output_text.configure(state=tk.DISABLED)

    def _parse_input(self) -> list[tuple[float, float, dict]]:
        # Line numbers match the Text widget so errors can be highlighted.
        raw = self.input_text.get("1.0", "end-1c")
        return [parse_line(line, n) for n, line in enumerate(raw.splitlines(), start=1) if line.strip()]

    def convert_coordinates(self):
        self._pending = None
        self.input_text.tag_remove("error", "1.0", tk.END)
        try:
            rows = self._parse_input()
            if not rows:
                self._set_output("")
                self._status("Enter X Y coordinates on the left.", Palette.SECONDARY)
                return

            # [lng, lat] rounded to 8 decimals (~1.1 mm)
            pts = [[round(v, 8) for v in self.transformer.transform(x, y)] for x, y, _ in rows]
            geom_type = self.geom_type_var.get()
            geometry_only = self.structure_var.get() == "Geometry Only"
            n_props = sum(len(p) for _, _, p in rows)

            if geom_type == "Point":
                if geometry_only:
                    result = (
                        {"type": "Point", "coordinates": pts[0]} if len(pts) == 1
                        else {"type": "MultiPoint", "coordinates": pts}
                    )
                else:
                    result = _collection([
                        _feature({"source_x": x, "source_y": y, "crs": "EPSG:26191", **props},
                                 {"type": "Point", "coordinates": pt})
                        for (x, y, props), pt in zip(rows, pts)
                    ])
            else:
                if geom_type == "LineString":
                    if len(pts) < 2:
                        raise ValueError("A line needs at least 2 points.")
                    geom = {"type": "LineString", "coordinates": pts}
                else:
                    if len(pts) < 3:
                        raise ValueError("A polygon needs at least 3 points.")
                    ring = pts + ([pts[0]] if pts[0] != pts[-1] else [])
                    geom = {"type": "Polygon", "coordinates": [ring]}
                # ponytail: one feature, so per-line props are merged (later lines win); per-vertex arrays if needed
                merged = {k: v for _, _, p in rows for k, v in p.items()}
                result = geom if geometry_only else _collection([_feature(merged, geom)])

            out = json.dumps(result, indent=2, ensure_ascii=False)
            if self.use_api_var.get():
                esri = json.dumps(
                    {"geometryType": "esriGeometryPoint", "geometries": [{"x": x, "y": y} for x, y, _ in rows]},
                    separators=(",", ":"),
                )
                out += (
                    "\n\n// ArcGIS REST API URL:\n// https://sampleserver6.arcgisonline.com/arcgis/rest/services/"
                    f"Utilities/Geometry/GeometryServer/project?inSR=26191&outSR=4326"
                    f"&geometries={urllib.parse.quote(esri)}&f=pjson"
                )
            self._set_output(out)

            msg = f"{len(rows)} point{'s' * (len(rows) != 1)} · {n_props} propert{'ies' if n_props != 1 else 'y'}"
            if geometry_only and n_props:
                msg += " · properties ignored in Geometry output"
            self._status(msg, Palette.SUCCESS)

        except ValueError as e:
            if isinstance(e, LineError):
                n = e.line_no
                self.input_text.tag_add("error", f"{n}.0", f"{n}.end+1c")
            self._status(str(e), Palette.ERROR)

    def copy_to_clipboard(self):
        content = self.output_text.get("1.0", "end-1c").strip()
        if not content:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self.copy_btn.configure(text="Copied ✓")
        self.root.after(1200, lambda: self.copy_btn.configure(text="Copy"))

    def save_geojson(self):
        content = self.output_text.get("1.0", "end-1c").strip()
        if not content:
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".geojson",
            filetypes=[("GeoJSON Files", "*.geojson"), ("JSON Files", "*.json")],
            initialfile="converted_26191.geojson",
        )
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            self._status(f"Saved to {path}", Palette.SUCCESS)

    def clear_all(self):
        self.input_text.delete("1.0", tk.END)
        self.input_text.focus_set()


def _feature(props: dict, geom: dict) -> dict:
    return {"type": "Feature", "properties": props, "geometry": geom}


def _collection(features: list) -> dict:
    return {"type": "FeatureCollection", "features": features}


def _selftest():
    assert parse_line("818043 457664") == (818043.0, 457664.0, {})
    assert parse_line("1,2") == (1.0, 2.0, {})
    assert parse_line("1;2\tid:7")[2] == {"id": 7}
    assert parse_line('1 2 name:"Ain Sebaa" h:3.5 ok:true')[2] == {"name": "Ain Sebaa", "h": 3.5, "ok": True}
    assert parse_line("1 2 url:http://x.y/z code:A1")[2] == {"url": "http://x.y/z", "code": "A1"}
    for bad in ("1 2 foo", "abc", "1 2 :v"):
        try:
            parse_line(bad, 4)
        except LineError as e:
            assert e.line_no == 4
        else:
            raise AssertionError(bad)
    print("selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    else:
        root = tk.Tk()
        GeoJsonConverterApp(root)
        root.mainloop()
