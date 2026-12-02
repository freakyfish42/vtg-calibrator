"""HTML report with charts (pure SVG, no internet or extra packages needed)."""
import html
import math

# CIE 1931 2-degree spectral locus (x, y), 380-700 nm
LOCUS = [(0.1741, 0.0050), (0.1738, 0.0049), (0.1733, 0.0048), (0.1726, 0.0048), (0.1714, 0.0051),
         (0.1689, 0.0069), (0.1644, 0.0109), (0.1566, 0.0177), (0.1440, 0.0297), (0.1241, 0.0578),
         (0.1096, 0.0868), (0.0913, 0.1327), (0.0687, 0.2007), (0.0454, 0.2950), (0.0235, 0.4127),
         (0.0082, 0.5384), (0.0039, 0.6548), (0.0139, 0.7502), (0.0389, 0.8120), (0.0743, 0.8338),
         (0.1142, 0.8262), (0.1547, 0.8059), (0.1929, 0.7816), (0.2296, 0.7543), (0.2658, 0.7243),
         (0.3016, 0.6923), (0.3373, 0.6589), (0.3731, 0.6245), (0.4087, 0.5896), (0.4441, 0.5547),
         (0.4788, 0.5202), (0.5125, 0.4866), (0.5448, 0.4544), (0.5752, 0.4242), (0.6029, 0.3965),
         (0.6270, 0.3725), (0.6658, 0.3340), (0.6915, 0.3083), (0.7079, 0.2920), (0.7190, 0.2809),
         (0.7260, 0.2740), (0.7300, 0.2700), (0.7334, 0.2666), (0.7347, 0.2653)]

CSS = """
body{font-family:Segoe UI,Arial,sans-serif;margin:24px;color:#222;max-width:1100px}
h1{font-size:22px;margin:0 0 4px} h2{font-size:16px;margin:28px 0 8px}
.sub{color:#666;font-size:13px}
.tiles{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0}
.tile{border:1px solid #ddd;border-radius:6px;padding:10px 14px;min-width:120px}
.tile b{display:block;font-size:20px} .tile span{color:#666;font-size:12px}
.good{color:#1a7f37} .warn{color:#b35900} .bad{color:#c62828}
table{border-collapse:collapse;font-size:13px} td,th{padding:3px 10px;text-align:right;border-bottom:1px solid #eee}
th{background:#f6f6f6} .charts{display:flex;gap:24px;flex-wrap:wrap}
ul{margin:4px 0} svg text{font-family:Segoe UI,Arial,sans-serif}
"""


def _cls(de):
    return "good" if de < 1 else "warn" if de < 3 else "bad"


def _balance_chart(rows):
    """Grouped R/G/B bars around 100% per grey level."""
    W, H, L, B = 520, 260, 40, 30
    levels = [r for r in rows if isinstance(r[0], int) and r[0] >= 10]
    if not levels:
        return ""
    span = max(4.0, max(abs(v - 100) for r in levels for v in r[3:6]) * 1.15)
    y0 = lambda v: 10 + (H - B - 10) * (0.5 - (v - 100) / (2 * span))
    out = [f'<svg width="{W}" height="{H}" role="img" aria-label="RGB balance per grey level">']
    for t in (-span, -span / 2, 0, span / 2, span):
        y = y0(100 + t)
        out.append(f'<line x1="{L}" x2="{W - 5}" y1="{y:.1f}" y2="{y:.1f}" stroke="{"#999" if t == 0 else "#eee"}"/>'
                   f'<text x="{L - 4}" y="{y + 4:.1f}" font-size="10" text-anchor="end">{100 + t:.0f}%</text>')
    gw = (W - L - 10) / len(levels)
    for i, r in enumerate(levels):
        x = L + i * gw + gw * 0.15
        bw = gw * 0.7 / 3
        for j, (v, col) in enumerate(zip(r[3:6], ("#d32f2f", "#2e7d32", "#1565c0"))):
            ya, yb = sorted((y0(100), y0(v)))
            out.append(f'<rect x="{x + j * bw:.1f}" y="{ya:.1f}" width="{bw - 1:.1f}" height="{max(yb - ya, 0.5):.1f}" '
                       f'fill="{col}"><title>{r[0]}%: {"RGB"[j]} {v:.1f}%</title></rect>')
        out.append(f'<text x="{L + i * gw + gw / 2:.1f}" y="{H - 10}" font-size="10" text-anchor="middle">{r[0]}%</text>')
    out.append("</svg>")
    return "".join(out)


def _gamma_chart(rows, target):
    W, H, L, B = 420, 260, 40, 30
    pts = [(r[0], r[2]) for r in rows if isinstance(r[0], int) and 0 < r[0] < 100 and not math.isnan(r[2])]
    if not pts:
        return ""
    lo, hi = min([p[1] for p in pts] + [target]) - 0.1, max([p[1] for p in pts] + [target]) + 0.1
    X = lambda p: L + (W - L - 10) * (p - 10) / 80
    Y = lambda g: 10 + (H - B - 10) * (hi - g) / (hi - lo)
    out = [f'<svg width="{W}" height="{H}" role="img" aria-label="Gamma per level">']
    for k in range(5):
        g = lo + (hi - lo) * k / 4
        out.append(f'<line x1="{L}" x2="{W - 5}" y1="{Y(g):.1f}" y2="{Y(g):.1f}" stroke="#eee"/>'
                   f'<text x="{L - 4}" y="{Y(g) + 4:.1f}" font-size="10" text-anchor="end">{g:.2f}</text>')
    out.append(f'<line x1="{L}" x2="{W - 5}" y1="{Y(target):.1f}" y2="{Y(target):.1f}" stroke="#999" stroke-dasharray="4 3"/>'
               f'<text x="{W - 8}" y="{Y(target) - 4:.1f}" font-size="10" text-anchor="end">target {target}</text>')
    path = " ".join(("M" if i == 0 else "L") + f"{X(p):.1f},{Y(g):.1f}" for i, (p, g) in enumerate(pts))
    out.append(f'<path d="{path}" fill="none" stroke="#6a1b9a" stroke-width="2"/>')
    for p, g in pts:
        out.append(f'<circle cx="{X(p):.1f}" cy="{Y(g):.1f}" r="3.5" fill="#6a1b9a"><title>{p}%: gamma {g:.2f}</title></circle>'
                   f'<text x="{X(p):.1f}" y="{H - 10}" font-size="10" text-anchor="middle">{p}%</text>')
    out.append("</svg>")
    return "".join(out)


def _cie_chart(rows, wp, rec709):
    S, P = 360, 30          # size and padding; x 0..0.8, y 0..0.9
    X = lambda x: P + x / 0.8 * (S - 2 * P)
    Y = lambda y: S - P - y / 0.9 * (S - 2 * P)
    out = [f'<svg width="{S}" height="{S}" role="img" aria-label="CIE 1931 chromaticity diagram">']
    for t in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7):
        out.append(f'<line x1="{X(t):.1f}" x2="{X(t):.1f}" y1="{Y(0):.1f}" y2="{Y(0.9):.1f}" stroke="#f0f0f0"/>'
                   f'<line x1="{X(0):.1f}" x2="{X(0.8):.1f}" y1="{Y(t):.1f}" y2="{Y(t):.1f}" stroke="#f0f0f0"/>'
                   f'<text x="{X(t):.1f}" y="{S - P + 14}" font-size="9" text-anchor="middle">{t}</text>'
                   f'<text x="{P - 4}" y="{Y(t) + 3:.1f}" font-size="9" text-anchor="end">{t}</text>')
    loc = " ".join(f"{X(x):.1f},{Y(y):.1f}" for x, y in LOCUS)
    out.append(f'<polygon points="{loc}" fill="#fafafa" stroke="#888"/>')
    ref = " ".join(f"{X(x):.1f},{Y(y):.1f}" for x, y in (rec709["red"], rec709["green"], rec709["blue"]))
    out.append(f'<polygon points="{ref}" fill="none" stroke="#999" stroke-dasharray="4 3"><title>Rec.709 target</title></polygon>')
    prim = {r[0]: (r[7], r[8]) for r in rows if r[0] in ("red", "green", "blue")}
    if len(prim) == 3:
        tri = " ".join(f"{X(x):.1f},{Y(y):.1f}" for x, y in (prim["red"], prim["green"], prim["blue"]))
        out.append(f'<polygon points="{tri}" fill="none" stroke="#222" stroke-width="1.5"><title>Measured primaries</title></polygon>')
    for r in rows:
        if r[0] in ("red", "green", "blue", "cyan", "magenta", "yellow"):
            col = {"red": "#d32f2f", "green": "#2e7d32", "blue": "#1565c0", "cyan": "#00838f",
                   "magenta": "#ad1457", "yellow": "#f9a825"}[r[0]]
            out.append(f'<circle cx="{X(r[7]):.1f}" cy="{Y(r[8]):.1f}" r="4" fill="{col}" stroke="#222">'
                       f'<title>{r[0]}: {r[7]:.4f}, {r[8]:.4f}</title></circle>')
    out.append(f'<circle cx="{X(wp[0]):.1f}" cy="{Y(wp[1]):.1f}" r="5" fill="none" stroke="#000"><title>target white</title></circle>')
    for r in rows:
        if isinstance(r[0], int) and r[0] >= 10:
            out.append(f'<circle cx="{X(r[7]):.1f}" cy="{Y(r[8]):.1f}" r="1.8" fill="#555"><title>{r[0]}% grey</title></circle>')
    out.append("</svg>")
    # zoomed view of the greys around the white point
    Z, d = 220, 0.02
    zx = lambda x: 20 + (x - wp[0] + d) / (2 * d) * (Z - 40)
    zy = lambda y: Z - 20 - (y - wp[1] + d) / (2 * d) * (Z - 40)
    z = [f'<svg width="{Z}" height="{Z}" role="img" aria-label="Grey points around the target white">'
         f'<rect x="20" y="20" width="{Z - 40}" height="{Z - 40}" fill="#fafafa" stroke="#ddd"/>'
         f'<line x1="{zx(wp[0]):.1f}" x2="{zx(wp[0]):.1f}" y1="20" y2="{Z - 20}" stroke="#ddd"/>'
         f'<line y1="{zy(wp[1]):.1f}" y2="{zy(wp[1]):.1f}" x1="20" x2="{Z - 20}" stroke="#ddd"/>'
         f'<circle cx="{zx(wp[0]):.1f}" cy="{zy(wp[1]):.1f}" r="5" fill="none" stroke="#000"/>'
         f'<text x="{Z / 2}" y="14" font-size="10" text-anchor="middle">greys vs target (+-{d})</text>']
    for r in rows:
        if isinstance(r[0], int) and r[0] >= 10:
            x, y = max(wp[0] - d, min(wp[0] + d, r[7])), max(wp[1] - d, min(wp[1] + d, r[8]))
            z.append(f'<circle cx="{zx(x):.1f}" cy="{zy(y):.1f}" r="4" fill="#6a1b9a" fill-opacity="{0.3 + 0.7 * r[0] / 100:.2f}">'
                     f'<title>{r[0]}%: {r[7]:.4f}, {r[8]:.4f}</title></circle>')
    z.append("</svg>")
    return "".join(out) + "".join(z)


def _history_chart(history):
    if len(history) < 2:
        return ""
    W, H, L = 520, 200, 44
    ws = [h["white"] for h in history]
    des = [h["avg_de"] for h in history]
    wmax, dmax = max(ws) * 1.1, max(max(des) * 1.2, 3)
    X = lambda i: L + (W - L - 40) * i / (len(history) - 1)
    def path(vals, top):
        return " ".join(("M" if i == 0 else "L") + f"{X(i):.1f},{170 - 150 * v / top:.1f}" for i, v in enumerate(vals))
    out = [f'<svg width="{W}" height="{H}" role="img" aria-label="Peak white and greyscale error over time">']
    out.append(f'<path d="{path(ws, wmax)}" fill="none" stroke="#e65100" stroke-width="2"/>')
    out.append(f'<path d="{path(des, dmax)}" fill="none" stroke="#1565c0" stroke-width="2" stroke-dasharray="5 3"/>')
    for i, h in enumerate(history):
        out.append(f'<circle cx="{X(i):.1f}" cy="{170 - 150 * h["white"] / wmax:.1f}" r="3" fill="#e65100">'
                   f'<title>{html.escape(h["date"])}: {h["white"]:.1f} cd/m2</title></circle>'
                   f'<circle cx="{X(i):.1f}" cy="{170 - 150 * h["avg_de"] / dmax:.1f}" r="3" fill="#1565c0">'
                   f'<title>{html.escape(h["date"])}: dE {h["avg_de"]:.2f}</title></circle>')
    out.append(f'<text x="{L}" y="190" font-size="10">{html.escape(history[0]["date"][:10])}</text>'
               f'<text x="{W - 40}" y="190" font-size="10" text-anchor="end">{html.escape(history[-1]["date"][:10])}</text>'
               f'<text x="{W - 36}" y="{170 - 150 * ws[-1] / wmax + 4:.1f}" font-size="10" fill="#e65100">white</text>'
               f'<text x="{W - 36}" y="{170 - 150 * des[-1] / dmax + 4:.1f}" font-size="10" fill="#1565c0">dE avg</text>')
    out.append("</svg>")
    return "".join(out)


def build(cfg, rows, summary, tips, history, wp, rec709):
    e = html.escape
    worst = summary["worst_de"]
    tiles = [("Peak white", f'{summary["white"]:.1f} cd/m2', f'target {cfg["white_target"]:.0f}', ""),
             ("Black", f'{summary["black"]:.3f} cd/m2', f'{summary["white"] / max(summary["black"], 1e-3):.0f}:1', ""),
             ("Greyscale dE avg", f'{summary["avg_de"]:.2f}', "under 1 excellent, under 3 invisible", _cls(summary["avg_de"])),
             ("Worst grey dE", f"{worst:.2f}", "", _cls(worst)),
             ("Gamma (10-90%)", f'{summary["gamma"]:.2f}', f'target {cfg["gamma"]}', "")]
    t = "".join(f'<div class="tile"><span>{e(a)}</span><b class="{c}">{e(b)}</b><span>{e(s)}</span></div>'
                for a, b, s, c in tiles)
    table = ["<table><tr><th>Level</th><th>Y cd/m2</th><th>gamma</th><th>R%</th><th>G%</th><th>B%</th>"
             "<th>dE2000</th><th>x</th><th>y</th></tr>"]
    for r in rows:
        if isinstance(r[0], int):
            g = "-" if math.isnan(r[2]) else f"{r[2]:.2f}"
            table.append(f"<tr><td>{r[0]}%</td><td>{r[1]:.3f}</td><td>{g}</td><td>{r[3]:.1f}</td><td>{r[4]:.1f}</td>"
                         f'<td>{r[5]:.1f}</td><td class="{_cls(r[6])}">{r[6]:.2f}</td><td>{r[7]:.4f}</td><td>{r[8]:.4f}</td></tr>')
    table.append("</table>")
    hist = _history_chart(history)
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>{e(cfg["name"])} - calibration report</title>
<style>{CSS}</style></head><body>
<h1>{e(cfg["name"])}</h1>
<div class="sub">{e(summary["date"])} &middot; target white {e(str(cfg["white_point"]))} &middot; gamma {cfg["gamma"]}</div>
<div class="tiles">{t}</div>
<h2>What to do next</h2><ul>{"".join(f"<li>{e(x)}</li>" for x in tips) or "<li>Nothing - this set is well calibrated.</li>"}</ul>
<div class="charts">
<div><h2>Grey balance (R/G/B per level, 100% = perfect)</h2>{_balance_chart(rows)}</div>
<div><h2>Gamma per level</h2>{_gamma_chart(rows, cfg["gamma"])}</div>
</div>
<h2>Colour (CIE 1931) - measured primaries vs Rec.709 (dashed), greys and target white</h2>
<div class="charts">{_cie_chart(rows, wp, rec709)}</div>
{f"<h2>History: peak white and greyscale error</h2>{hist}" if hist else ""}
<h2>Measurements</h2>{"".join(table)}
</body></html>"""
