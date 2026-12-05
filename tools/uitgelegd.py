"""Draw the explained picture of the step race: an animated GIF plus a still (SVG and PNG) in docs/.

The animation follows one step through the platform: phone -> Databricks App -> Zerobus -> bronze, silver, gold ->
semantic layer -> what people see, and the personal message back to the phone. Every frame is an SVG; headless
Google Chrome turns it into a PNG and Pillow joins the PNGs into a GIF with one shared palette.

    uv run --with pillow python tools/uitgelegd.py [--frames DIR]
"""

from __future__ import annotations

import argparse
import bisect
import math
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

LOOP_S = 8.0  # one full loop of the animation
FRAME_MS = 80  # 12.5 frames per second
GIF_SIZE = (1200, 900)
STILL_AT_S = 7.0  # the moment the still shows: message on the phone, no glow
GLOW_S = 0.9  # how long a card stays lit after the step reaches it

FONT = "-apple-system, 'SF Pro Display', 'Helvetica Neue', Helvetica, Arial, sans-serif"
MONO = "'SF Mono', Menlo, Consolas, monospace"
WHITE = "#ffffff"
SOFT = "#b7cdd2"
DARK = "#1c2a2e"
BG = "#0b2a31"
PANEL = "#12363e"
RED = "#f04a2c"
RED_DEEP = "#b8301b"
RED_LINE = "#ff6a3d"
AMBER = "#f9b52a"
AMBER_LINE = "#f5b301"
GREEN = "#18b47e"
GREEN_LINE = "#20c288"

# Cards that light up, as (x, y, width, height, corner radius).
BOX = {
    "lopers": (50, 220, 350, 330, 22),
    "vooruitgang": (50, 575, 350, 325, 22),
    "app": (464, 220, 326, 160, 20),
    "zerobus": (810, 220, 326, 160, 20),
    "bronze": (488, 420, 196, 120, 12),
    "silver": (712, 420, 196, 120, 12),
    "gold": (936, 420, 176, 120, 12),
    "lakebase": (464, 640, 326, 236, 20),
    "semantic": (810, 640, 326, 236, 20),
    "scorebord": (1200, 220, 350, 155, 22),
    "verslag": (1200, 395, 350, 155, 22),
    "genie": (1200, 570, 350, 155, 22),
    "dashboard": (1200, 745, 350, 155, 22),
}


def lerp(a: tuple[float, float], b: tuple[float, float], f: float) -> tuple[float, float]:
    return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)


def bezier(p0, p1, p2, p3, u: float) -> tuple[float, float]:
    a, b, c, d = (1 - u) ** 3, 3 * (1 - u) ** 2 * u, 3 * (1 - u) * u**2, u**3
    return (
        a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0],
        a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1],
    )


class Route:
    """A connector: straight parts (one point) and cubic curves (two control points and an end point)."""

    def __init__(self, start: tuple[float, float], *segments: tuple):
        self.start = start
        self.end = start
        self.d = f"M{start[0]} {start[1]}"
        points = [start]
        for seg in segments:
            if len(seg) == 1:
                (end,) = seg
                self.d += f" L{end[0]} {end[1]}"
                points += [lerp(self.end, end, i / 20) for i in range(1, 21)]
            else:
                c1, c2, end = seg
                self.d += f" C{c1[0]} {c1[1]} {c2[0]} {c2[1]} {end[0]} {end[1]}"
                points += [bezier(self.end, c1, c2, end, i / 40) for i in range(1, 41)]
            self.end = end
        self.points = points
        self.cum = [0.0]
        for a, b in zip(points, points[1:], strict=False):
            self.cum.append(self.cum[-1] + math.dist(a, b))

    def at(self, u: float) -> tuple[float, float]:
        """The point at fraction u of the length."""
        target = u * self.cum[-1]
        i = min(max(bisect.bisect_left(self.cum, target), 1), len(self.points) - 1)
        part = self.cum[i] - self.cum[i - 1]
        return lerp(self.points[i - 1], self.points[i], 0 if part == 0 else (target - self.cum[i - 1]) / part)


def corner(x: float, y: float, end: tuple[float, float]) -> tuple:
    """A rounded corner: a curve with both control points on the corner."""
    return ((x, y), (x, y), end)


TO_APP = Route((400, 400), ((432, 400), (432, 300), (462, 300)))
TO_ZEROBUS = Route((790, 300), ((810, 300),))
TO_BRONZE = Route((973, 380), ((973, 390),), ((600, 390),), corner(586, 390, (586, 404)), ((586, 418),))
TO_LAKEBASE = Route((464, 350), corner(452, 350, (452, 362)), ((452, 748),), corner(452, 760, (464, 760)))
TO_SEMANTIC = Route((1060, 542), ((1060, 638),))
TO_SCOREBORD = Route((1112, 470), ((1172, 470), (1160, 297), (1198, 297)))
TO_VERSLAG = Route((1136, 700), ((1172, 700), (1164, 472), (1198, 472)))
TO_GENIE = Route((1136, 740), ((1172, 740), (1164, 647), (1198, 647)))
TO_DASHBOARD = Route((1136, 780), ((1172, 780), (1168, 822), (1198, 822)))
TO_PHONE = Route(
    (973, 878),
    ((973, 914),),
    corner(973, 922, (965, 922)),
    ((428, 922),),
    corner(420, 922, (420, 914)),
    ((420, 748),),
    corner(420, 740, (412, 740)),
    ((402, 740),),
)
B_TO_S = Route((686, 480), ((710, 480),))
S_TO_G = Route((910, 480), ((934, 480),))

ROUTES = [
    (TO_APP, RED_LINE),
    (TO_ZEROBUS, RED_LINE),
    (TO_BRONZE, RED_LINE),
    (TO_LAKEBASE, AMBER_LINE),
    (TO_SEMANTIC, WHITE),
    (TO_SCOREBORD, RED_LINE),
    (TO_VERSLAG, AMBER_LINE),
    (TO_GENIE, AMBER_LINE),
    (TO_DASHBOARD, GREEN_LINE),
    (TO_PHONE, GREEN_LINE),
]

# (route, start, arrival, colour): the step on its way.
MOVES = [
    (TO_APP, 0.35, 1.05, RED_LINE),
    (TO_ZEROBUS, 1.10, 1.35, RED_LINE),
    (TO_LAKEBASE, 1.10, 1.80, AMBER_LINE),
    (TO_BRONZE, 1.40, 2.00, RED_LINE),
    (B_TO_S, 2.10, 2.45, WHITE),
    (S_TO_G, 2.55, 2.90, WHITE),
    (TO_SEMANTIC, 3.00, 3.30, WHITE),
    (TO_SCOREBORD, 3.00, 3.60, RED_LINE),
    (TO_VERSLAG, 3.35, 3.90, AMBER_LINE),
    (TO_GENIE, 3.50, 4.05, AMBER_LINE),
    (TO_DASHBOARD, 3.65, 4.20, GREEN_LINE),
    (TO_PHONE, 4.50, 5.70, GREEN_LINE),
]

# (card, moment it lights up)
GLOWS = [
    ("app", 1.05),
    ("zerobus", 1.35),
    ("lakebase", 1.80),
    ("bronze", 2.00),
    ("silver", 2.45),
    ("gold", 2.90),
    ("semantic", 3.30),
    ("scorebord", 3.60),
    ("verslag", 3.90),
    ("genie", 4.05),
    ("dashboard", 4.20),
    ("vooruitgang", 5.70),
]
TICK_S = 0.30  # the phone counts the step
TYPING_S = (4.50, 5.70)  # the phone waits for its message
MESSAGE_S = (5.70, 7.90)  # the message is on the phone


def ease(u: float) -> float:
    return 4 * u**3 if u < 0.5 else 1 - (-2 * u + 2) ** 3 / 2


def clamp(v: float) -> float:
    return max(0.0, min(1.0, v))


def span(t: float, t0: float, t1: float) -> float | None:
    return (t - t0) / (t1 - t0) if t0 <= t <= t1 else None


def decay(t: float, t0: float) -> float:
    d = t - t0
    return (1 - d / GLOW_S) ** 1.5 if 0 <= d < GLOW_S else 0.0


def txt(x, y, s, size=16, fill=WHITE, weight=None, anchor=None, italic=False, mono=False, opacity=None, spacing=None):
    attrs = [f'x="{x:g}"', f'y="{y:g}"', f'font-size="{size}"', f'fill="{fill}"']
    if spacing:
        attrs.append(f'letter-spacing="{spacing}"')
    if weight:
        attrs.append(f'font-weight="{weight}"')
    if anchor:
        attrs.append(f'text-anchor="{anchor}"')
    if italic:
        attrs.append('font-style="italic"')
    if mono:
        attrs.append(f'font-family="{MONO}"')
    if opacity is not None:
        attrs.append(f'opacity="{opacity:.3f}"')
    return f"<text {' '.join(attrs)}>{s}</text>"


def rect(x, y, w, h, fill, rx=20, stroke=None, extra="", stroke_width=1.5) -> str:
    line = f' stroke="{stroke}" stroke-width="{stroke_width}"' if stroke else ""
    return f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{rx:g}" fill="{fill}"{line}{extra}/>'


def pill(x, y, w, label, fill, color=WHITE, h=38, size=16) -> str:
    return rect(x, y, w, h, fill, rx=h / 2) + txt(x + w / 2, y + h / 2 + size * 0.36, label, size, color, 700, "middle")


def number(cx, cy, n, fill) -> str:
    return f'<circle cx="{cx}" cy="{cy}" r="17" fill="{fill}" stroke="{WHITE}" stroke-width="2"/>' + txt(
        cx, cy + 6, n, 17, WHITE, 800, "middle"
    )


def side_card(name, icon, icon_bg, label, label_color, title, line) -> str:
    x, y, w, h, rx = BOX[name]
    return "".join(
        [
            rect(x, y, w, h, PANEL, rx, "rgba(255,255,255,0.07)"),
            rect(x + 20, y + 22, 52, 52, icon_bg, 14),
            txt(x + 46, y + 58, icon, 28, anchor="middle"),
            txt(x + 90, y + 42, label, 13, label_color, 700, spacing=1.6),
            txt(x + 90, y + 70, title, 23, WHITE, 750),
            txt(x + 20, y + 120, line, 16, SOFT),
        ]
    )


def base() -> str:
    """Everything that stands still."""
    parts = [
        rect(0, 0, 1600, 1200, BG, 0),
        # corner tiles and the title
        rect(40, 34, 78, 78, "#143a42", 20),
        txt(79, 88, "✳", 42, "#a9c2c8", anchor="middle"),
        rect(1482, 34, 78, 78, "#143a42", 20),
        txt(1521, 88, "✳", 42, "#a9c2c8", anchor="middle"),
        txt(800, 94, "De stappenwedstrijd op Databricks, uitgelegd", 52, WHITE, 750, "middle"),
        rect(700, 116, 200, 5, "#ff4b26", 2.5),
        # column headers
        pill(137, 159, 176, "Deelnemers", WHITE, DARK, 40, 19),
        pill(1287, 159, 176, "Wat je ziet", WHITE, DARK, 40, 19),
    ]

    # left: the runners
    x, y, w, h, rx = BOX["lopers"]
    parts += [
        rect(x, y, w, h, PANEL, rx, "rgba(255,255,255,0.07)"),
        f'<circle cx="86" cy="250" r="11" fill="none" stroke="{AMBER_LINE}" stroke-width="3"/>',
        f'<path d="M68 284 C 70 268, 102 268, 104 284" fill="none" stroke="{AMBER_LINE}" stroke-width="3" '
        'stroke-linecap="round"/>',
        txt(120, 264, "Lopers", 26, WHITE, 750),
        txt(120, 290, "op een ingelogde telefoon", 16, SOFT),
        # the phone
        rect(76, 322, 108, 206, "#0a1f24", 22, "#6f9099", stroke_width=2.5),
        rect(84, 332, 92, 186, "#0f2f36", 14),
        rect(114, 337, 32, 6, "#0a1f24", 3),
        '<circle cx="130" cy="404" r="32" fill="none" stroke="#1f4a52" stroke-width="7"/>',
        f'<circle cx="130" cy="404" r="32" fill="none" stroke="{GREEN_LINE}" stroke-width="7" stroke-linecap="round" '
        'stroke-dasharray="145 201" transform="rotate(-90 130 404)"/>',
        txt(130, 425, "stappen", 11, SOFT, anchor="middle"),
        f'<circle cx="116" cy="476" r="4.5" fill="{GREEN_LINE}"/>',
        txt(126, 481, "live", 13, GREEN_LINE, 700),
        # beside the phone
        txt(206, 372, "Telt je stappen", 17, WHITE, 750),
        txt(206, 396, "met de bewegingssensor", 15, SOFT),
        txt(206, 438, "Geen app nodig", 17, WHITE, 750),
        txt(206, 462, "gewoon de browser", 15, SOFT),
        txt(206, 504, "Bots lopen mee", 17, WHITE, 750),
    ]
    x, y, w, h, rx = BOX["vooruitgang"]
    parts += [
        rect(x, y, w, h, PANEL, rx, "rgba(255,255,255,0.07)"),
        txt(74, 622, "📈", 26),
        txt(112, 622, "Jouw vooruitgang", 24, WHITE, 750),
        txt(74, 652, "na elke ronde, op je telefoon", 16, SOFT),
        txt(74, 846, f'berekend met <tspan font-family="{MONO}" fill="{WHITE}">ronde_persoonlijk()</tspan>', 14, SOFT),
        txt(74, 870, "vaste regels, dus altijd juist", 14, SOFT),
    ]

    # right: what people see
    parts += [
        side_card(
            "scorebord",
            "🏆",
            "#1d4a53",
            "DATABRICKS APPS",
            "#ff8a6b",
            "Scorebord",
            "stand uit goud, ± 10 s na de stap",
        ),
        side_card(
            "verslag", "✨", "#4a3a12", "AI FUNCTIONS", "#ffc23d", "AI-verslag", "de ronde in zinnen, mét de SQL erbij"
        ),
        side_card("genie", "💬", "#4a3a12", "GENIE", "#ffc23d", "Vraag het gewoon", "“Wie was gisteren de beste?”"),
        side_card("dashboard", "📊", "#1d4a53", "AI/BI DASHBOARDS", "#ff8a6b", "Dashboard", "rondes, units en tempo"),
    ]

    # centre: Databricks, with the connectors under the cards
    parts.append(rect(440, 180, 720, 720, "#3a1519", 28, "#5a1f24"))
    for route, color in ROUTES:
        parts.append(
            f'<path d="{route.d}" fill="none" stroke="{color}" stroke-width="2.5" stroke-linecap="round" '
            'opacity="0.55"/>'
        )
    parts += [
        rect(596, 159, 408, 42, WHITE, 21),
        rect(620, 170, 22, 20, "#ff3621", 4),
        rect(624, 175, 14, 2.5, WHITE, 0),
        rect(624, 179.5, 14, 2.5, WHITE, 0),
        rect(624, 184, 14, 2.5, WHITE, 0),
        txt(654, 187, "Databricks · in je eigen workspace", 19, DARK, 700),
    ]
    # 1 app
    x, y, w, h, rx = BOX["app"]
    parts += [
        rect(x, y, w, h, RED, rx),
        number(493, 252, "1", "#8f2413"),
        txt(521, 261, "Databricks App", 25, WHITE, 750),
        txt(488, 310, "ontvangt elke stap,", 17, "#ffe2da"),
        txt(488, 335, "controleert en meldt aan", 17, "#ffe2da"),
    ]
    # 2 zerobus
    x, y, w, h, rx = BOX["zerobus"]
    parts += [
        rect(x, y, w, h, RED, rx),
        number(839, 252, "2", "#8f2413"),
        txt(867, 261, "Zerobus Ingest", 25, WHITE, 750),
        txt(834, 330, "0,1 s", 52, WHITE, 800),
        txt(834, 362, "bevestigd, rechtstreeks in Delta", 16, "#ffe2da"),
    ]
    # Bronze is the Zerobus landing table (Delta, append-only), outside the pipeline; 3 the pipeline: silver and gold
    parts += [
        rect(464, 400, 236, 220, "#5e2a1c", 20),
        rect(*BOX["bronze"][:4], "#8a4a2a", 12),
        txt(504, 458, "Bronze", 23, WHITE, 750),
        txt(504, 488, "ruw, alleen", 15, "#f3d9c9"),
        txt(504, 510, "toevoegen", 15, "#f3d9c9"),
        txt(488, 591, "Delta · via Zerobus", 19, WHITE, 700),
        rect(704, 400, 432, 220, RED, 20),
        rect(*BOX["silver"][:4], "#d5dee1", 12),
        txt(728, 458, "Silver", 23, "#16333a", 750),
        txt(728, 488, "gecontroleerd,", 15, "#2c4a51"),
        txt(728, 510, "fouten apart", 15, "#2c4a51"),
        rect(*BOX["gold"][:4], "#e9bd3c", 12),
        txt(952, 458, "Gold", 23, "#3b2a00", 750),
        txt(952, 488, "stand per loper", 15, "#4d3700"),
        txt(952, 510, "(een view)", 15, "#4d3700"),
        f'<path d="M686 480 H708 M702 474 L709 480 L702 486" stroke="{WHITE}" stroke-width="3" fill="none"/>',
        f'<path d="M910 480 H932 M926 474 L933 480 L926 486" stroke="{WHITE}" stroke-width="3" fill="none"/>',
        number(733, 582, "3", "#8f2413"),
        txt(760, 576, "Lakeflow Spark", 20, WHITE, 750),
        txt(760, 600, "Declarative Pipelines", 20, WHITE, 750),
    ]
    # 4 lakebase
    x, y, w, h, rx = BOX["lakebase"]
    parts += [
        rect(x, y, w, h, AMBER, rx),
        number(493, 672, "4", "#2b1d00"),
        txt(521, 681, "Lakebase", 25, "#2b1d00", 750),
        txt(488, 715, "Postgres, naast het lakehouse", 16.5, "#3d2a00"),
        '<circle cx="508" cy="775" r="20" fill="#fff4dc"/>',
        txt(508, 782, "🏁", 19, anchor="middle"),
        txt(540, 782, "Rondes", 19, "#2b1d00", 750),
        '<circle cx="508" cy="835" r="20" fill="#fff4dc"/>',
        txt(508, 842, "✋", 19, anchor="middle"),
        txt(540, 842, "Aanmeldingen", 19, "#2b1d00", 750),
    ]
    # 5 semantic layer
    x, y, w, h, rx = BOX["semantic"]
    parts += [
        rect(x, y, w, h, GREEN, rx),
        number(839, 672, "5", "#0b5f43"),
        txt(867, 681, "Semantische laag", 24, WHITE, 750),
        txt(834, 712, "één definitie, in Unity Catalog", 15.5, "#e2fff4"),
        rect(830, 728, 286, 130, "#0b4d37", 12),
        txt(846, 758, 'wedstrijdcijfers <tspan fill="#7fe6b8"># metric view</tspan>', 14.5, WHITE, mono=True),
        txt(846, 786, "├ vooruitgang()", 14.5, WHITE, mono=True),
        txt(846, 814, "├ ronde_verslag()", 14.5, WHITE, mono=True),
        txt(846, 842, "└ ronde_persoonlijk()", 14.5, WHITE, mono=True),
    ]
    # connector end points, on top of the cards
    for route, color in ROUTES:
        for px, py in (route.start, route.end):
            parts.append(f'<circle cx="{px}" cy="{py}" r="4" fill="{WHITE}" stroke="{color}" stroke-width="3"/>')
    parts.append(pill(602, 909, 176, "persoonlijk bericht", GREEN_LINE, "#06301f", 26, 13.5))

    # governance and the footer
    parts += [
        rect(50, 950, 1500, 70, WHITE, 18),
        f'<rect x="76" y="976" width="22" height="18" rx="4" fill="none" stroke="{DARK}" stroke-width="3"/>',
        f'<path d="M81 976 V970 C81 962, 93 962, 93 970 V976" fill="none" stroke="{DARK}" stroke-width="3"/>',
        txt(112, 995, "Unity Catalog", 25, DARK, 750),
        pill(300, 966, 176, "Rechten per tabel", "#ff3d22"),
        pill(488, 966, 104, "Lineage", "#ff3d22"),
        pill(604, 966, 270, "AI blijft binnen het platform", "#ff3d22"),
        txt(1525, 991, "één plek voor alle governance", 16, "#4b5d61", anchor="end"),
        txt(52, 1100, "Gebouwd op Databricks", 22, "#d7e5e8", 700),
        txt(52, 1128, "persoonlijk project · gemeten op Free Edition · geïnspireerd door Zerostream", 15, "#7b9aa2"),
        rect(1100, 1078, 450, 48, "#0a2026", 12, "#1f4a52"),
        txt(
            1120,
            1108,
            '<tspan fill="#ff8a6b">$</tspan> tools/deploy.sh<tspan fill="#6f9099">   # bundle, pipeline, app</tspan>',
            16,
            WHITE,
            mono=True,
        ),
    ]
    return "".join(parts)


def glow(name: str, a: float, boxes: dict | None = None) -> str:
    if a <= 0:
        return ""
    x, y, w, h, rx = (boxes or BOX)[name]
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{WHITE}" opacity="{0.12 * a:.3f}"/>'
        f'<rect x="{x - 4}" y="{y - 4}" width="{w + 8}" height="{h + 8}" rx="{rx + 4}" fill="none" '
        f'stroke="{WHITE}" stroke-width="4" opacity="{a:.3f}"/>'
    )


def dot(route: Route, u: float, color: str) -> str:
    out = []
    for lag, r, alpha in ((0.10, 4, 0.25), (0.05, 5.5, 0.45)):
        if u - lag > 0:
            x, y = route.at(u - lag)
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{color}" opacity="{alpha}"/>')
    x, y = route.at(u)
    out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="15" fill="{color}" opacity="0.30"/>')
    out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="7.5" fill="{WHITE}" stroke="{color}" stroke-width="3"/>')
    return "".join(out)


def phone(t: float) -> str:
    out = [txt(130, 412, "106" if t >= TICK_S else "105", 22, WHITE, 800, "middle")]
    u = span(t, TICK_S, TICK_S + 0.8)
    if u is not None:
        out.append(
            f'<circle cx="130" cy="404" r="{32 + 18 * u:.1f}" fill="none" stroke="{GREEN_LINE}" stroke-width="3" '
            f'opacity="{0.6 * (1 - u):.3f}"/>'
        )
        out.append(txt(160, 372 - 26 * u, "+1", 16, GREEN_LINE, 800, "middle", opacity=1 - u))
    return "".join(out)


def bubble(t: float) -> str:
    shown = clamp((t - MESSAGE_S[0]) / 0.3) * clamp((MESSAGE_S[1] - t) / 0.3)
    waiting = 1.0 if t < TYPING_S[0] else clamp((t - (MESSAGE_S[1] - 0.3)) / 0.3)
    out = [rect(70, 680, 310, 124, "#0d2a31", 16, "#1f4a52")]
    if shown > 0:
        out.append(rect(70, 680, 310, 124, "#10463a", 16, GREEN_LINE, f' opacity="{shown:.3f}"'))
        out.append(txt(90, 722, "Goed bezig! 🎉", 22, WHITE, 750, opacity=shown))
        out.append(txt(90, 754, "14 stappen meer dan", 17, WHITE, opacity=shown))
        out.append(txt(90, 778, "je vorige ronde", 17, WHITE, opacity=shown))
    if TYPING_S[0] <= t < TYPING_S[1]:
        for i, cx in enumerate((209, 225, 241)):
            lift = 6 * max(0.0, math.sin(2 * math.pi * 1.5 * t - i * 0.9))
            out.append(f'<circle cx="{cx}" cy="{742 - lift:.1f}" r="5" fill="{SOFT}"/>')
    if waiting > 0 and shown < 1:
        out.append(txt(90, 734, "Na de ronde verschijnt", 15, SOFT, italic=True, opacity=waiting))
        out.append(txt(90, 758, "hier jouw bericht", 15, SOFT, italic=True, opacity=waiting))
    return "".join(out)


def frame(t: float, width: int, height: int, still: str) -> str:
    parts = [still, phone(t), bubble(t)]
    parts += [glow(name, decay(t, t0)) for name, t0 in GLOWS]
    for route, t0, t1, color in MOVES:
        u = span(t, t0, t1)
        if u is not None:
            parts.append(dot(route, ease(u), color))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 1600 1200" '
        f'font-family="{FONT}">'
        "<title>De stappenwedstrijd op Databricks, uitgelegd</title>"
        "<desc>Een stap gaat van de telefoon naar een Databricks App en via Zerobus Ingest in een bronze-tabel in Delta. "
        "Een Lakeflow Spark Declarative Pipeline controleert hem (silver) en houdt de stand bij (gold, een view). Het "
        "scorebord leest gold; het AI-verslag, Genie en het dashboard lezen de semantische laag in Unity Catalog, en "
        "het persoonlijke bericht gaat terug naar de telefoon. "
        "Lakebase houdt rondes en aanmeldingen bij.</desc>" + "".join(parts) + "</svg>"
    )


# --- Portrait (4:5) for a phone feed: the same story as one column, with fewer words and larger text ----------------

STAAND = (1080, 1350)
S_BOX = {
    "telefoon": (60, 165, 960, 110, 22),
    "app": (60, 309, 960, 110, 20),
    "zerobus": (60, 453, 960, 110, 20),
    "bronze": (84, 652, 284, 82, 12),
    "silver": (398, 652, 284, 82, 12),
    "gold": (712, 652, 284, 82, 12),
    "semantic": (60, 781, 960, 110, 20),
    "scorebord": (60, 925, 470, 110, 20),
    "verslag": (550, 925, 470, 110, 20),
    "genie": (60, 1050, 470, 110, 20),
    "dashboard": (550, 1050, 470, 110, 20),
    "bericht": (60, 1190, 960, 100, 22),
}
RAIL = Route((34, 220), ((34, 1240),))
# (moment, height on the rail): the step stops at each card, and waits in the pipeline while the tiles light up.
S_STOPS = [(0.30, 220), (1.00, 364), (1.60, 508), (2.20, 672), (3.10, 672), (3.50, 836), (4.10, 1040), (5.20, 1240)]
S_GLOWS = [
    ("telefoon", 0.30),
    ("app", 1.00),
    ("zerobus", 1.60),
    ("bronze", 2.30),
    ("silver", 2.70),
    ("gold", 3.10),
    ("semantic", 3.50),
    ("scorebord", 4.10),
    ("verslag", 4.30),
    ("genie", 4.50),
    ("dashboard", 4.70),
    ("bericht", 5.20),
]
S_TYPING = (4.70, 5.20)
S_MESSAGE = (5.20, 7.90)


def base_staand() -> str:
    def card(name, fill, title, line, title_color=WHITE, line_color="#ffe2da"):
        x, y, w, h, rx = S_BOX[name]
        return (
            rect(x, y, w, h, fill, rx)
            + txt(x + 28, y + 48, title, 34, title_color, 750)
            + (txt(x + 28, y + 86, line, 24, line_color) if line else "")
        )

    def tile(name, fill, title, line, color):
        x, y, w, h, rx = S_BOX[name]
        return (
            rect(x, y, w, h, fill, rx)
            + txt(x + 20, y + 36, title, 26, color, 750)
            + txt(x + 20, y + 66, line, 20, color)
        )

    def screen(name, icon, title, line):
        x, y, w, h, rx = S_BOX[name]
        return (
            rect(x, y, w, h, PANEL, rx, "rgba(255,255,255,0.07)")
            + txt(x + 24, y + 50, icon, 34)
            + txt(x + 78, y + 48, title, 30, WHITE, 750)
            + txt(x + 24, y + 88, line, 22, SOFT)
        )

    parts = [
        rect(0, 0, 1080, 1350, BG, 0),
        txt(540, 86, "De stappenwedstrijd op Databricks", 52, WHITE, 750, "middle"),
        txt(540, 128, "één stap, van telefoon tot inzicht", 28, SOFT, anchor="middle"),
        f'<path d="{RAIL.d}" stroke="{RED_LINE}" stroke-width="3" opacity="0.5" fill="none"/>',
        rect(*S_BOX["telefoon"][:4], PANEL, 22, "rgba(255,255,255,0.07)"),
        txt(88, 230, "📱", 40),
        txt(146, 213, "Je loopt, je telefoon telt", 34, WHITE, 750),
        txt(146, 251, "in de browser, op een ingelogde telefoon", 24, SOFT),
        card("app", RED, "Databricks App", "ontvangt en controleert elke stap"),
        pill(610, 360, 386, "Lakebase · rondes, aanmeldingen", AMBER, "#2b1d00", 42, 20),
        card("zerobus", RED, "Zerobus Ingest", "rechtstreeks in Delta, zonder Kafka"),
        txt(992, 532, "0,1 s", 64, WHITE, 800, "end"),
        rect(60, 597, 324, 150, "#5e2a1c", 20),
        txt(84, 638, "Delta · via Zerobus", 26, WHITE, 750),
        rect(388, 597, 632, 150, RED, 20),
        txt(412, 638, "Lakeflow Spark Declarative Pipelines", 26, WHITE, 750),
        tile("bronze", "#8a4a2a", "Bronze", "ruw, alleen toevoegen", WHITE),
        tile("silver", "#d5dee1", "Silver", "gecontroleerd", "#16333a"),
        tile("gold", "#e9bd3c", "Gold", "stand per loper (view)", "#3b2a00"),
        card(
            "semantic",
            GREEN,
            "Semantische laag · Unity Catalog",
            "één definitie: metric view en vaste functies",
            line_color="#e2fff4",
        ),
        screen("scorebord", "🏆", "Scorebord", "stand uit goud, ± 10 s"),
        screen("verslag", "✨", "AI-verslag", "de ronde in zinnen (ai_gen)"),
        screen("genie", "💬", "Genie", "vraag het in gewone taal"),
        screen("dashboard", "📊", "Dashboard", "AI/BI, dezelfde cijfers"),
        txt(
            540,
            1326,
            "Gebouwd op Databricks · persoonlijk project · gemeten op Free Edition",
            20,
            "#7b9aa2",
            anchor="middle",
        ),
    ]
    for _, y in S_STOPS:
        parts.append(f'<circle cx="34" cy="{y}" r="6" fill="{WHITE}" stroke="{RED_LINE}" stroke-width="3"/>')
    return "".join(parts)


def rail_y(t: float) -> float | None:
    for (t0, y0), (t1, y1) in zip(S_STOPS, S_STOPS[1:], strict=False):
        if t0 <= t <= t1:
            return y0 + (y1 - y0) * ease((t - t0) / (t1 - t0))
    return None


def bericht(t: float) -> str:
    x, y, w, h, rx = S_BOX["bericht"]
    shown = clamp((t - S_MESSAGE[0]) / 0.3) * clamp((S_MESSAGE[1] - t) / 0.3)
    waiting = 1.0 if t < S_TYPING[0] else clamp((t - (S_MESSAGE[1] - 0.3)) / 0.3)
    out = [rect(x, y, w, h, "#0d2a31", rx, "#1f4a52")]
    if shown > 0:
        out.append(rect(x, y, w, h, "#10463a", rx, GREEN_LINE, f' opacity="{shown:.3f}"'))
        out.append(
            txt(x + 28, y + 44, "Goed bezig! 🎉 14 stappen meer dan je vorige ronde", 28, WHITE, 750, opacity=shown)
        )
        out.append(txt(x + 28, y + 80, "terug op je telefoon, na elke ronde", 22, SOFT, opacity=shown))
    if S_TYPING[0] <= t < S_TYPING[1]:
        for i, cx in enumerate((516, 540, 564)):
            lift = 7 * max(0.0, math.sin(2 * math.pi * 1.5 * t - i * 0.9))
            out.append(f'<circle cx="{cx}" cy="{y + h / 2 - lift:.1f}" r="7" fill="{SOFT}"/>')
    if waiting > 0 and shown < 1:
        out.append(
            txt(
                540,
                y + 60,
                "na de ronde: jouw persoonlijke bericht",
                24,
                SOFT,
                anchor="middle",
                italic=True,
                opacity=waiting,
            )
        )
    return "".join(out)


def frame_staand(t: float, width: int, height: int, still: str) -> str:
    parts = [still, bericht(t)]
    parts += [glow(name, decay(t, t0), S_BOX) for name, t0 in S_GLOWS]
    y = rail_y(t)
    if y is not None:
        parts.append(dot(RAIL, (y - 220) / (1240 - 220), RED_LINE))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 1080 1350" '
        f'font-family="{FONT}">'
        "<title>De stappenwedstrijd op Databricks</title>"
        "<desc>Eén stap van de telefoon via een Databricks App en Zerobus Ingest in bronze (Delta), dan door een "
        "Lakeflow-pipeline (silver, gold) naar de semantische laag in Unity Catalog; het scorebord leest gold, het "
        "AI-verslag, Genie en het dashboard de semantische laag, en een persoonlijk bericht gaat terug.</desc>"
        + "".join(parts)
        + "</svg>"
    )


def render(svg: Path, png: Path, width: int, height: int, scale: int = 1) -> None:
    profile = svg.with_suffix(".profile")
    subprocess.run(
        [
            CHROME,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            f"--user-data-dir={profile}",
            f"--force-device-scale-factor={scale}",
            f"--window-size={width},{height}",
            f"--screenshot={png}",
            svg.as_uri(),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    shutil.rmtree(profile, ignore_errors=True)


def build_gif(pngs: list[Path], out: Path) -> None:
    from PIL import Image

    frames = [Image.open(p).convert("RGB") for p in pngs]
    w, h = frames[0].size
    picks = frames[:: max(1, len(frames) // 8)]
    sample = Image.new("RGB", (w, h * len(picks)))
    for i, f in enumerate(picks):
        sample.paste(f, (0, h * i))
    palette = sample.quantize(colors=255, method=Image.Quantize.MEDIANCUT)
    quantized = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
    quantized[0].save(out, save_all=True, append_images=quantized[1:], duration=FRAME_MS, loop=0, disposal=1)


def build(name: str, frame_fn, size: tuple[int, int], still: str, frames_dir: Path) -> None:
    """One animated GIF and its still (SVG, and a PNG at twice the size)."""
    count = round(LOOP_S * 1000 / FRAME_MS)
    jobs = []
    for i in range(count):
        svg = frames_dir / f"{name}_{i:03d}.svg"
        text = frame_fn(i * FRAME_MS / 1000, *size, still)
        ET.fromstring(text)  # Chrome draws a broken SVG only up to the first error: stop here instead
        svg.write_text(text, encoding="utf-8")
        jobs.append((svg, svg.with_suffix(".png")))
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda job: render(job[0], job[1], *size), jobs))
    build_gif([png for _, png in jobs], DOCS / f"{name}.gif")
    svg = DOCS / f"{name}.svg"
    svg.write_text(frame_fn(STILL_AT_S, *size, still) + "\n", encoding="utf-8")
    render(svg, DOCS / f"{name}.png", *size, scale=2)
    for ext in ("gif", "png", "svg"):
        print(f"{name}.{ext}: {(DOCS / f'{name}.{ext}').stat().st_size / 1e6:.2f} MB")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--frames", type=Path, help="folder for the frames (default: a new temporary folder)")
    args = parser.parse_args()
    frames_dir = args.frames or Path(tempfile.mkdtemp(prefix="uitgelegd-"))
    frames_dir.mkdir(parents=True, exist_ok=True)
    build("uitgelegd", frame, GIF_SIZE, base(), frames_dir)  # landscape (4:3), for the README
    build("uitgelegd-staand", frame_staand, STAAND, base_staand(), frames_dir)  # portrait (4:5), for a feed


if __name__ == "__main__":
    main()
