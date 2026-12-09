import json
import re
import shlex
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tkinter import filedialog

APP_ID = "tipsandtricks.MerchichToWGS84"


def resource(name: str) -> Path:
    """Path to a bundled asset, both from source and inside a PyInstaller exe."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "assets" / name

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


def map_collection(rows: list, pts: list, geom_type: str) -> dict:
    """FeatureCollection for the live map: one point per input line, plus the line/polygon shape if valid."""
    features = [
        {"type": "Feature", "properties": {**props, "_i": i, "_x": x, "_y": y},
         "geometry": {"type": "Point", "coordinates": pt}}
        for i, ((x, y, props), pt) in enumerate(zip(rows, pts), start=1)
    ]
    shape = None
    if geom_type == "LineString" and len(pts) >= 2:
        shape = {"type": "LineString", "coordinates": pts}
    elif geom_type == "Polygon" and len(pts) >= 3:
        shape = {"type": "Polygon", "coordinates": [pts + ([pts[0]] if pts[0] != pts[-1] else [])]}
    if shape:
        merged = {k: v for _, _, p in rows for k, v in p.items()}
        features.append({"type": "Feature", "properties": {**merged, "_shape": True}, "geometry": shape})
    return {"type": "FeatureCollection", "features": features}


def feature_title(p: dict) -> str:
    """Display name for a map feature: name, else first user property, else a fallback."""
    if "name" in p:
        return str(p["name"])
    user = [v for k, v in p.items() if not k.startswith("_")]
    return str(user[0]) if user else ("Shape" if p.get("_shape") else f"Point {p.get('_i', '')}".strip())


TILES = {
    "Map": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    "Satellite": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
}


# --- Live map page (served on 127.0.0.1, polls /data) -------------------------

MAP_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Live Map · Merchich → WGS 84</title>
<link rel="icon" type="image/png" href="/favicon.png">
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.css">
<script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.js"></script>
<style>
  :root { --accent:#007AFF; --text:#1D1D1F; --secondary:#6E6E73; --ok:#34C759; --err:#FF3B30;
          --font:-apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI Variable Text","Segoe UI",Roboto,sans-serif; }
  html, body, #map { height:100%; margin:0; background:#F5F5F7; }
  body, .leaflet-container { font:14px/1.4 var(--font); color:var(--text); }
  .pill { position:absolute; z-index:1000; top:12px; left:50%; transform:translateX(-50%);
          max-width:calc(100% - 140px); padding:7px 14px; border-radius:999px; white-space:nowrap;
          overflow:hidden; text-overflow:ellipsis; font-size:13px; font-weight:600;
          background:rgba(255,255,255,.78); backdrop-filter:blur(16px) saturate(180%);
          -webkit-backdrop-filter:blur(16px) saturate(180%); box-shadow:0 2px 12px rgba(0,0,0,.12); }
  .pill::before { content:"●"; margin-right:6px; }
  .pill.ok::before { color:var(--ok); } .pill.err { color:var(--err); } .pill.off { color:var(--secondary); }
  .leaflet-bar { border:none !important; box-shadow:0 2px 12px rgba(0,0,0,.15) !important; border-radius:10px !important; overflow:hidden; }
  .leaflet-bar a { color:var(--text); }
  .leaflet-control-layers { border:none !important; border-radius:10px !important; box-shadow:0 2px 12px rgba(0,0,0,.15) !important; }
  .leaflet-tooltip { font:600 13px/1.35 var(--font); border:none; border-radius:8px; padding:6px 10px;
                     box-shadow:0 2px 10px rgba(0,0,0,.15); }
  .leaflet-popup-content-wrapper { border-radius:14px; box-shadow:0 8px 30px rgba(0,0,0,.18); }
  .leaflet-popup-content { margin:14px 16px; }
  .pop h3 { margin:0 0 8px; font-size:15px; }
  .pop table { border-collapse:collapse; width:100%; }
  .pop th, .pop td { text-align:left; padding:4px 0; border-top:1px solid #E8E8ED; vertical-align:top; word-break:break-word; }
  .pop th { color:var(--secondary); font-weight:500; padding-right:12px; white-space:nowrap; }
  .meta { color:var(--secondary); font-size:12px; font-weight:400; }
  .pop .meta { margin-top:10px; }
  .copy { display:inline-block; margin-top:8px; color:var(--accent); text-decoration:none; font-weight:600; }
  @media (max-width:600px) {
    .pill { top:auto; bottom:calc(28px + env(safe-area-inset-bottom)); max-width:calc(100% - 32px); }
    .leaflet-bar a { width:44px !important; height:44px !important; line-height:44px !important; font-size:20px !important; }
  }
</style>
</head>
<body>
<div id="map"></div>
<div id="pill" class="pill off">Connecting…</div>
<script>
const map = L.map('map').setView([34, -5], 6);
const osm = L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
  { maxZoom: 19, attribution: '&copy; OpenStreetMap contributors' }).addTo(map);
const sat = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
  { maxZoom: 19, attribution: 'Imagery &copy; Esri' });
L.control.layers({ Map: osm, Satellite: sat }).addTo(map);
L.control.scale().addTo(map);

let layer = null, rev = -1, count = -1;
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const userProps = p => Object.entries(p).filter(([k]) => !k.startsWith('_'));
const fmt = v => (v !== null && typeof v === 'object') ? JSON.stringify(v) : String(v);
function title(p) {
  if (p.name != null) return fmt(p.name);
  const e = userProps(p);
  return e.length ? fmt(e[0][1]) : (p._shape ? 'Shape' : 'Point ' + p._i);
}
function popup(p, ll) {
  const rows = userProps(p).map(([k, v]) => `<tr><th>${esc(k)}</th><td>${esc(fmt(v))}</td></tr>`).join('');
  const meta = ll ? `<div class="meta">${ll.lat.toFixed(6)}, ${ll.lng.toFixed(6)}<br>X ${esc(p._x)} · Y ${esc(p._y)} (EPSG:26191)</div>
    <a href="#" class="copy" data-c="${ll.lat.toFixed(8)}, ${ll.lng.toFixed(8)}">Copy coordinates</a>` : '';
  return `<div class="pop"><h3>${esc(title(p))}</h3>${rows ? `<table>${rows}</table>` : '<div class="meta">No properties</div>'}${meta}</div>`;
}
function fit() {
  if (layer && layer.getLayers().length) map.fitBounds(layer.getBounds(), { padding: [48, 48], maxZoom: 16 });
}
function render(fc) {
  if (layer) layer.remove();
  layer = L.geoJSON(fc, {
    style: () => ({ color: '#007AFF', weight: 3, fillColor: '#007AFF', fillOpacity: .15 }),
    pointToLayer: (f, ll) => L.circleMarker(ll, { radius: 7, color: '#fff', weight: 2, fillColor: '#007AFF', fillOpacity: 1 }),
    onEachFeature: (f, l) => {
      const p = f.properties, ll = l.getLatLng ? l.getLatLng() : null;
      l.bindTooltip(esc(title(p)) + (ll ? `<br><span class="meta">${ll.lat.toFixed(6)}, ${ll.lng.toFixed(6)}</span>` : ''),
                    { direction: 'top', offset: [0, -8], sticky: !ll });
      l.bindPopup(() => popup(p, ll), { maxWidth: Math.min(320, innerWidth - 48) });
      if (ll) { l.on('mouseover', () => l.setRadius(10)); l.on('mouseout', () => l.setRadius(7)); }
    },
  }).addTo(map);
  layer.eachLayer(l => { if (l.getLatLng) l.bringToFront(); });  // points above shapes
}
const pillEl = document.getElementById('pill');
function pill(cls, text) { pillEl.className = 'pill ' + cls; pillEl.textContent = text; pillEl.title = text; }

const Fit = L.Control.extend({ options: { position: 'topleft' }, onAdd() {
  const a = L.DomUtil.create('a', '', L.DomUtil.create('div', 'leaflet-bar'));
  a.href = '#'; a.title = 'Fit to data'; a.innerHTML = '⤢'; a.setAttribute('role', 'button');
  L.DomEvent.on(a, 'click', e => { L.DomEvent.preventDefault(e); fit(); });
  L.DomEvent.disableClickPropagation(a.parentNode);
  return a.parentNode;
}});
map.addControl(new Fit());

document.addEventListener('click', e => {
  const a = e.target.closest('.copy'); if (!a) return;
  e.preventDefault();
  navigator.clipboard.writeText(a.dataset.c).then(() => { a.textContent = 'Copied ✓'; });
});

async function poll() {
  try {
    const d = await (await fetch('/data', { cache: 'no-store' })).json();
    if (d.rev !== rev && d.data) {
      rev = d.rev; render(d.data);
      const n = d.data.features.length;
      if (n !== count) { count = n; fit(); }
    }
    const n = d.data ? d.data.features.filter(f => !f.properties._shape).length : 0;
    d.error ? pill('err', d.error) : pill('ok', `Live · ${n} point${n === 1 ? '' : 's'}`);
  } catch (e) {
    pill('off', 'App closed');
  }
  setTimeout(poll, 1000);
}
poll();
</script>
</body>
</html>
"""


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
STACK_BELOW = 820  # px: panes go vertical
COMPACT_BELOW = 640  # px: toolbar/footer stack, subtitle hides


class GeoJsonConverterApp:
    def __init__(self, root: tk.Tk):
        from pyproj import Transformer  # lazy: keeps --selftest dependency-free

        self.root = root
        self.root.title("Merchich → WGS 84")
        self.root.geometry("980x640")
        self.root.minsize(420, 480)
        self.root.configure(bg=Palette.BG)
        try:
            if sys.platform == "win32":
                self.root.iconbitmap(default=str(resource("merwgs.ico")))  # crisp 16/32px title bar
            self._icon = tk.PhotoImage(file=str(resource("merwgs.png")))
            self.root.iconphoto(True, self._icon)
        except tk.TclError:
            pass  # missing asset is cosmetic only

        # EPSG:26191 Merchich / Nord Maroc -> WGS 84
        self.transformer = Transformer.from_crs("EPSG:26191", "EPSG:4326", always_xy=True)
        self._pending = None
        self._layout = None
        self._server = None
        self._rev = 0
        self._map_data = None
        self._map_payload = b'{"rev":0,"data":null,"error":null}'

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
        self.root.bind("<Configure>", self._on_resize)
        self.convert_coordinates()

    # ---- widgets ----

    def _build_ui(self):
        P = Palette
        main = tk.Frame(self.root, bg=P.BG, padx=24, pady=20)
        main.pack(fill=tk.BOTH, expand=True)

        # Header
        self.title_lbl = tk.Label(main, text="Merchich → WGS 84", font=self.f_title, bg=P.BG, fg=P.TEXT)
        self.title_lbl.pack(anchor=tk.W)
        self.subtitle_lbl = tk.Label(
            main, text="Convert EPSG:26191 coordinates to GeoJSON (EPSG:4326)",
            font=self.f_body, bg=P.BG, fg=P.SECONDARY,
        )
        self.subtitle_lbl.pack(anchor=tk.W, pady=(2, 0))

        # Toolbar (re-gridded by _on_resize)
        bar = tk.Frame(main, bg=P.BG)
        bar.pack(fill=tk.X, pady=16)
        self.geom_type_var = tk.StringVar(value="Point")
        self.structure_var = tk.StringVar(value="FeatureCollection")
        self.use_api_var = tk.BooleanVar(value=False)
        self.toolbar_items = [
            self._segmented(bar, "Geometry", self.geom_type_var,
                            [("Point", "Point"), ("Line", "LineString"), ("Polygon", "Polygon")]),
            self._segmented(bar, "Output", self.structure_var,
                            [("Collection", "FeatureCollection"), ("Geometry", "Geometry Only")]),
            tk.Checkbutton(
                bar, text="ArcGIS REST URL", variable=self.use_api_var, command=self.convert_coordinates,
                font=self.f_body, bg=P.BG, fg=P.TEXT, activebackground=P.BG, selectcolor=P.CARD,
                bd=0, highlightthickness=0, cursor="hand2",
            ),
        ]

        # Footer: status + actions (packed before the cards so it never gets squeezed out)
        foot = tk.Frame(main, bg=P.BG)
        foot.pack(side=tk.BOTTOM, fill=tk.X, pady=(16, 0))
        foot.columnconfigure(0, weight=1)
        self.status_row = tk.Frame(foot, bg=P.BG)
        self.status_dot = tk.Label(self.status_row, text="●", font=self.f_caption, bg=P.BG, fg=P.SECONDARY)
        self.status_dot.pack(side=tk.LEFT, anchor=tk.N)
        self.status_var = tk.StringVar(value="Ready")
        self.status_lbl = tk.Label(self.status_row, textvariable=self.status_var, font=self.f_body,
                                   bg=P.BG, fg=P.SECONDARY, justify=tk.LEFT, anchor=tk.W)
        self.status_lbl.pack(side=tk.LEFT, padx=(6, 0))

        self.actions = tk.Frame(foot, bg=P.BG)
        self._button(self.actions, "Clear", self.clear_all, P.BG, P.FILL, P.ACCENT).pack(side=tk.LEFT)
        self._button(self.actions, "Save…", self.save_geojson, P.FILL, P.FILL_HOVER, P.TEXT).pack(side=tk.LEFT, padx=(8, 0))
        self._button(self.actions, "Web Map ↗", self.open_map, P.FILL, P.FILL_HOVER, P.TEXT).pack(side=tk.LEFT, padx=8)
        self.copy_btn = self._button(self.actions, "Copy", self.copy_to_clipboard, P.ACCENT, P.ACCENT_HOVER, "#FFFFFF")
        self.copy_btn.pack(side=tk.LEFT)

        # Cards
        self.paned = tk.PanedWindow(main, orient=tk.HORIZONTAL, bg=P.BG, sashwidth=12, bd=0)
        self.paned.pack(fill=tk.BOTH, expand=True)

        in_card, in_body, _ = self._card(self.paned, "Input", "EPSG:26191")
        tk.Label(
            in_body, text='X Y key:value key:"value with spaces"   ·   Ctrl+M opens the web map',
            font=self.f_caption, bg=P.CARD, fg=P.SECONDARY, anchor=tk.W, justify=tk.LEFT,
        ).pack(fill=tk.X, pady=(0, 8))
        self.input_text = self._text(in_body, bg=P.CARD)
        self.input_text.insert("1.0", SAMPLE)
        self.input_text.tag_configure("error", background=P.ERROR_SOFT)
        self.input_text.edit_modified(False)
        self.input_text.bind("<<Modified>>", self._on_modified)
        self.paned.add(in_card, minsize=140, stretch="always")

        out_card, out_body, out_head = self._card(self.paned, "Output", "EPSG:4326")
        self.view_var = tk.StringVar(value="json")
        self._segmented(out_head, None, self.view_var, [("GeoJSON", "json"), ("Map", "map")],
                        bg=P.CARD, on_pick=self._show_view).pack(side=tk.RIGHT)
        self.output_text = self._text(out_body, bg=P.CODE)
        self.output_text.configure(state=tk.DISABLED)
        self._out_body = out_body
        self.inner_map = None  # created on first switch to the Map view
        self.paned.add(out_card, minsize=140, stretch="always")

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
        return border, body, head

    def _text(self, parent, bg: str) -> tk.Text:
        P = Palette
        holder = tk.Frame(parent, bg=bg)
        holder.pack(fill=tk.BOTH, expand=True)
        txt = tk.Text(
            holder, font=self.f_mono, wrap=tk.NONE, bg=bg, fg=P.TEXT, insertbackground=P.ACCENT,
            selectbackground="#B3D7FF", selectforeground=P.TEXT, relief=tk.FLAT, bd=0,
            highlightthickness=0, padx=4, pady=4, undo=True, width=1, height=1,
        )
        ys = tk.Scrollbar(holder, orient=tk.VERTICAL, command=txt.yview, width=10)
        xs = tk.Scrollbar(holder, orient=tk.HORIZONTAL, command=txt.xview, width=10)
        txt.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        ys.pack(side=tk.RIGHT, fill=tk.Y)
        xs.pack(side=tk.BOTTOM, fill=tk.X)
        txt.pack(fill=tk.BOTH, expand=True)
        return txt

    def _segmented(self, parent, label, var: tk.StringVar, options, bg=Palette.BG, on_pick=None) -> tk.Frame:
        P = Palette
        box = tk.Frame(parent, bg=bg)
        if label:
            tk.Label(box, text=label, font=self.f_caption, bg=bg, fg=P.SECONDARY, width=8, anchor=tk.W).pack(side=tk.LEFT)
        track = tk.Frame(box, bg=P.FILL, padx=2, pady=2)
        track.pack(side=tk.LEFT)
        segs = {}

        def paint(*_):
            for value, seg in segs.items():
                on = var.get() == value
                seg.configure(bg=P.CARD if on else P.FILL, fg=P.TEXT if on else P.SECONDARY,
                              font=(self.f_body[0], self.f_body[1], "bold" if on else "normal"))

        def pick(value):
            var.set(value)
            (on_pick or self.convert_coordinates)()

        for text, value in options:
            seg = tk.Label(track, text=text, font=self.f_body, padx=14, pady=4, cursor="hand2")
            seg.pack(side=tk.LEFT, padx=1)
            seg.bind("<Button-1>", lambda _e, v=value: pick(v))
            segs[value] = seg
        var.trace_add("write", paint)
        paint()
        return box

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
        self.root.bind("<Control-m>", lambda _e: self.open_map())
        self.root.bind("<Escape>", lambda _e: self._status("Ready", Palette.SECONDARY))

    # ---- responsive layout ----

    def _on_resize(self, event):
        if event.widget is not self.root:
            return
        w = event.width
        stack, compact = w < STACK_BELOW, w < COMPACT_BELOW
        self.status_lbl.configure(wraplength=max(160, w - (60 if compact else 420)))
        if self._layout == (stack, compact):
            return
        self._layout = (stack, compact)

        for i, item in enumerate(self.toolbar_items):
            if compact:
                item.grid(row=i, column=0, sticky=tk.W, pady=(0, 8 if i < 2 else 0))
            else:
                item.grid(row=0, column=i, sticky=tk.W, padx=(0, 24))

        if compact:
            self.subtitle_lbl.pack_forget()
            self.status_row.grid(row=0, column=0, columnspan=2, sticky=tk.W)
            self.actions.grid(row=1, column=0, columnspan=2, sticky=tk.E, pady=(8, 0))
        else:
            self.subtitle_lbl.pack(anchor=tk.W, pady=(2, 0), after=self.title_lbl)
            self.status_row.grid(row=0, column=0, columnspan=1, sticky=tk.W)
            self.actions.grid(row=0, column=1, columnspan=1, sticky=tk.E, pady=0)

        self.paned.configure(orient=tk.VERTICAL if stack else tk.HORIZONTAL)
        self.root.after_idle(self._place_sash)

    def _place_sash(self):
        self.paned.update_idletasks()
        if str(self.paned.cget("orient")) == tk.VERTICAL:
            self.paned.sash_place(0, 0, int(self.paned.winfo_height() * 0.4))
        else:
            self.paned.sash_place(0, int(self.paned.winfo_width() * 0.42), 0)

    # ---- inner map (tkintermapview) ----

    def _show_view(self):
        holder = self.output_text.master
        if self.view_var.get() == "map":
            holder.pack_forget()
            self._ensure_map().pack(fill=tk.BOTH, expand=True)
            self.root.after(150, lambda: self._render_inner_map(fit=True))  # wait for real widget size
        else:
            if self.inner_map:
                self._map_frame.pack_forget()
            holder.pack(fill=tk.BOTH, expand=True)

    def _ensure_map(self) -> tk.Frame:
        if self.inner_map is None:
            import tkintermapview  # lazy: only loaded when the Map view is first opened

            P = Palette
            self._map_frame = tk.Frame(self._out_body, bg=P.CARD)
            m = tkintermapview.TkinterMapView(self._map_frame, corner_radius=0)
            m.pack(fill=tk.BOTH, expand=True)
            m.set_position(34.0, -5.0)
            m.set_zoom(6)
            m.add_left_click_map_command(self._on_map_click)
            m.canvas.bind("<Motion>", self._on_map_hover, add="+")
            m.canvas.bind("<Leave>", lambda _e: self._tip.place_forget(), add="+")
            for seq in ("<B1-Motion>", "<MouseWheel>", "<Button-4>", "<Button-5>"):
                m.canvas.bind(seq, lambda _e: self._close_popup(), add="+")

            overlay = tk.Frame(m, bg=P.CARD, padx=2, pady=2)
            overlay.place(relx=1.0, x=-10, y=10, anchor=tk.NE)
            self._button(overlay, "Fit", lambda: self._render_inner_map(fit=True), P.CARD, P.FILL, P.ACCENT).pack(side=tk.LEFT)
            self.tiles_var = tk.StringVar(value="Map")
            self._segmented(overlay, None, self.tiles_var, [("Map", "Map"), ("Satellite", "Satellite")],
                            bg=P.CARD, on_pick=lambda: m.set_tile_server(TILES[self.tiles_var.get()])).pack(side=tk.LEFT)

            self._tip = tk.Label(m, font=(self.f_body[0], 9, "bold"), bg=P.TEXT, fg="#FFFFFF",
                                 padx=8, pady=4, justify=tk.LEFT)
            self._popup = None
            self._popup_skip = False
            self._inner_objs = []
            self._inner_count = -1
            self.inner_map = m
        return self._map_frame

    def _render_inner_map(self, fit: bool = False):
        if self.inner_map is None or self.view_var.get() != "map" or not self._map_data:
            return
        m, P = self.inner_map, Palette
        self._close_popup()
        for obj in self._inner_objs:
            obj.delete()
        self._inner_objs = []

        feats = self._map_data["features"]
        for f in sorted(feats, key=lambda f: f["geometry"]["type"] == "Point"):  # shapes first, points on top
            g = f["geometry"]
            cmd = lambda _obj, f=f: self._open_popup(f)
            if g["type"] == "Point":
                lon, lat = g["coordinates"]
                obj = m.set_marker(lat, lon, marker_color_circle="#FFFFFF", marker_color_outside=P.ACCENT,
                                   command=cmd, data=f)
            elif g["type"] == "LineString":
                obj = m.set_path([(la, lo) for lo, la in g["coordinates"]], color=P.ACCENT, width=4,
                                 command=cmd, data=f)
            else:  # canvas has no alpha, so the polygon is outline-only
                obj = m.set_polygon([(la, lo) for lo, la in g["coordinates"][0]], outline_color=P.ACCENT,
                                    fill_color=None, border_width=3, command=cmd, data=f)
            self._inner_objs.append(obj)

        pts = [f["geometry"]["coordinates"] for f in feats if f["geometry"]["type"] == "Point"]
        if pts and (fit or len(pts) != self._inner_count):
            lons, lats = [p[0] for p in pts], [p[1] for p in pts]
            pad = 0.002 + 0.1 * max(max(lats) - min(lats), max(lons) - min(lons))  # never a zero-size box
            m.fit_bounding_box((max(lats) + pad, min(lons) - pad), (min(lats) - pad, max(lons) + pad))
        self._inner_count = len(pts)

    def _hit(self, x: int, y: int):
        items = set(self.inner_map.canvas.find_overlapping(x - 2, y - 2, x + 2, y + 2))
        for obj in reversed(self._inner_objs):  # topmost (points) first
            ids = {getattr(obj, a, None) for a in ("big_circle", "polygon", "canvas_line", "canvas_polygon")}
            if ids & items:
                return obj.data
        return None

    def _on_map_hover(self, e):
        f = self._hit(e.x, e.y) if not self._popup else None
        if not f:
            self._tip.place_forget()
            return
        text = feature_title(f["properties"])
        if f["geometry"]["type"] == "Point":
            lon, lat = f["geometry"]["coordinates"]
            text += f"\n{lat:.6f}, {lon:.6f}"
        self._tip.configure(text=text)
        w = self._tip.winfo_reqwidth()
        self._tip.place(x=min(e.x + 14, self.inner_map.winfo_width() - w - 6), y=max(6, e.y - 44))
        self._tip.lift()

    def _open_popup(self, f: dict):
        P, m = Palette, self.inner_map
        self._close_popup()
        self._tip.place_forget()
        self._popup_skip = True  # the release of this same click must not close it
        p, g = f["properties"], f["geometry"]

        border = tk.Frame(m, bg=P.HAIRLINE, padx=1, pady=1)
        card = tk.Frame(border, bg=P.CARD, padx=14, pady=12)
        card.pack()
        head = tk.Frame(card, bg=P.CARD)
        head.pack(fill=tk.X)
        tk.Label(head, text=feature_title(p), font=self.f_head, bg=P.CARD, fg=P.TEXT).pack(side=tk.LEFT)
        close = tk.Label(head, text="✕", font=self.f_caption, bg=P.CARD, fg=P.SECONDARY, padx=6, cursor="hand2")
        close.pack(side=tk.RIGHT, padx=(16, 0))
        close.bind("<Button-1>", lambda _e: self._close_popup())

        grid = tk.Frame(card, bg=P.CARD)
        grid.pack(fill=tk.X, pady=(8, 0))
        user = [(k, v) for k, v in p.items() if not k.startswith("_")]
        for r, (k, v) in enumerate(user):
            tk.Label(grid, text=k, font=self.f_caption, bg=P.CARD, fg=P.SECONDARY, anchor=tk.W).grid(
                row=r, column=0, sticky=tk.NW, padx=(0, 12), pady=1)
            tk.Label(grid, text=v if isinstance(v, str) else json.dumps(v), font=self.f_body, bg=P.CARD,
                     fg=P.TEXT, anchor=tk.W, justify=tk.LEFT, wraplength=220).grid(row=r, column=1, sticky=tk.W, pady=1)
        if not user:
            tk.Label(grid, text="No properties", font=self.f_caption, bg=P.CARD, fg=P.SECONDARY).grid(row=0, column=0)

        if g["type"] == "Point":
            lon, lat = g["coordinates"]
            tk.Label(card, text=f"{lat:.6f}, {lon:.6f}\nX {p['_x']} · Y {p['_y']}  (EPSG:26191)",
                     font=self.f_caption, bg=P.CARD, fg=P.SECONDARY, justify=tk.LEFT).pack(anchor=tk.W, pady=(10, 0))
            coords = f"{lat:.8f}, {lon:.8f}"
            copy = self._button(card, "Copy coordinates", lambda: self._copy_text(coords, copy, "Copy coordinates"),
                                P.CARD, P.FILL, P.ACCENT)
            copy.configure(padx=4, pady=2)
            copy.pack(anchor=tk.W, pady=(6, 0))

        # Anchor above the pointer, clamped inside the map.
        border.update_idletasks()
        w, h = border.winfo_reqwidth(), border.winfo_reqheight()
        px, py = m.winfo_pointerx() - m.winfo_rootx(), m.winfo_pointery() - m.winfo_rooty()
        x = max(8, min(px - w // 2, m.winfo_width() - w - 8))
        y = py - h - 18 if py - h - 18 >= 8 else min(py + 18, max(8, m.winfo_height() - h - 8))
        border.place(x=x, y=y)
        self._popup = border

    def _close_popup(self):
        if self._popup:
            self._popup.destroy()
            self._popup = None

    def _on_map_click(self, _coords):
        if self._popup_skip:
            self._popup_skip = False
            return
        self._close_popup()

    # ---- live map ----

    def _publish(self, error: str | None = None):
        self._map_payload = json.dumps({"rev": self._rev, "data": self._map_data, "error": error}).encode()

    def open_map(self):
        if not self._server:
            app = self

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    path = self.path.split("?")[0]
                    if path == "/data":
                        body, ctype = app._map_payload, "application/json"
                    elif path in ("/", "/index.html"):
                        body, ctype = MAP_HTML.encode(), "text/html; charset=utf-8"
                    elif path == "/favicon.png" and resource("merwgs.png").exists():
                        body, ctype = resource("merwgs.png").read_bytes(), "image/png"
                    else:
                        self.send_error(404)
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *_):
                    pass

            # Bound to localhost only; daemon thread dies with the app.
            self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=self._server.serve_forever, daemon=True).start()
        webbrowser.open(f"http://127.0.0.1:{self._server.server_port}/")
        self._status(f"Live map at http://127.0.0.1:{self._server.server_port}/", Palette.ACCENT)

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
            # [lng, lat] rounded to 8 decimals (~1.1 mm)
            pts = [[round(v, 8) for v in self.transformer.transform(x, y)] for x, y, _ in rows]
            geom_type = self.geom_type_var.get()
            self._rev += 1
            self._map_data = map_collection(rows, pts, geom_type)
            self._publish()
            self._render_inner_map()

            if not rows:
                self._set_output("")
                self._status("Enter X Y coordinates on the left.", Palette.SECONDARY)
                return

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
            self._publish(str(e))  # map keeps last good data, shows the error
            self._status(str(e), Palette.ERROR)

    def copy_to_clipboard(self):
        content = self.output_text.get("1.0", "end-1c").strip()
        if content:
            self._copy_text(content, self.copy_btn, "Copy")

    def _copy_text(self, text: str, btn: tk.Label, label: str):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        btn.configure(text="Copied ✓")
        self.root.after(1200, lambda: btn.winfo_exists() and btn.configure(text=label))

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

    rows = [(1.0, 2.0, {"a": 1}), (3.0, 4.0, {"b": 2}), (5.0, 6.0, {"a": 3})]
    pts = [[0, 0], [1, 0], [1, 1]]
    pt_fc = map_collection(rows, pts, "Point")["features"]
    assert len(pt_fc) == 3 and pt_fc[1]["properties"] == {"b": 2, "_i": 2, "_x": 3.0, "_y": 4.0}
    poly = map_collection(rows, pts, "Polygon")["features"]
    assert len(poly) == 4 and poly[-1]["properties"] == {"a": 3, "b": 2, "_shape": True}
    assert poly[-1]["geometry"]["coordinates"][0][-1] == [0, 0]  # ring closed
    assert len(map_collection(rows[:1], pts[:1], "LineString")["features"]) == 1  # no shape for 1 point
    assert feature_title({"name": "A", "_i": 1}) == "A"
    assert feature_title({"id": 7, "_i": 1}) == "7"
    assert feature_title({"_i": 3}) == "Point 3" and feature_title({"_shape": True}) == "Shape"

    # Bundling checks (what a broken PyInstaller build would lose): proj.db and the map widget.
    from pyproj import Transformer
    import tkintermapview  # noqa: F401

    lon, lat = Transformer.from_crs("EPSG:26191", "EPSG:4326", always_xy=True).transform(818043, 457664)
    assert abs(lon + 1.9273) < 1e-3 and abs(lat - 34.6714) < 1e-3, (lon, lat)
    assert resource("merwgs.png").exists() and resource("merwgs.ico").exists(), "icon assets not bundled"
    if sys.stdout:  # None in a --windowed exe
        print("selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        try:
            _selftest()
        except Exception:
            if sys.stderr:
                import traceback

                traceback.print_exc()
            sys.exit(1)  # exit code instead of PyInstaller's blocking traceback dialog
    else:
        if sys.platform == "win32":  # own taskbar group + icon instead of python.exe's
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        root = tk.Tk()
        GeoJsonConverterApp(root)
        root.mainloop()
