#!/usr/bin/env python3
"""Render every SVG the profile README shows, in light and dark.

    pip install fonttools
    python3 scripts/render.py

The look follows biko-2024.xyz: warm paper with a grid, Space Grotesk, a yellow
accent used sparingly, and neobrutalist cards (hard border, hard offset shadow).
Dark mode is the site's Tokyo Night theme.

An SVG shown through <img> cannot fetch anything, so fonts are subset to the
characters each file uses and embedded as data URIs. Embedding Space Mono also
means the ASCII art lines up the same in every browser.
"""

import base64
import html
import io
import json
import pathlib
import re
import sys
import urllib.request
from collections import defaultdict

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

ROOT = pathlib.Path(__file__).resolve().parent
OUT = ROOT.parent / "assets"
FONT_DIR = ROOT / ".fonts"
VIEWS = ROOT / "views.json"

FONT_URLS = {
    "SpaceGrotesk.ttf": "https://github.com/google/fonts/raw/main/ofl/spacegrotesk/SpaceGrotesk%5Bwght%5D.ttf",
    "SpaceMono-Regular.ttf": "https://github.com/google/fonts/raw/main/ofl/spacemono/SpaceMono-Regular.ttf",
}

# Tokens from portfolio-canvas design/DIRECTION.md and content/themes.ts.
THEMES = {
    "light": dict(
        paper="#F7F5EE", glow="rgba(255,255,255,0.8)", grid="rgba(22,22,22,0.07)",
        surface="#FFFFFF", sunken="#F4F2EA", bar="#FDF7C4",
        ink="#161616", muted="rgba(22,22,22,0.62)", subtle="rgba(22,22,22,0.45)",
        accent="#FACC00", accent_ink="#161616", border="#161616",
        # The site's recessed band: 9% ink mixed into the paper.
        band="#E3E1DB", signal="#E4572E", page="#FFFFFF",
    ),
    "dark": dict(
        paper="#1A1B26", glow="rgba(192,202,245,0.05)", grid="rgba(192,202,245,0.07)",
        surface="#16161E", sunken="#1F2335", bar="#24283B",
        ink="#C0CAF5", muted="#A9B1D6", subtle="#949EC8",
        accent="#E0AF68", accent_ink="#1A1B26", border="#C0CAF5",
        band="#292B39", signal="#E0AF68", page="#0D1117",
    ),
}


# ----------------------------------------------------------------- fonts

def font_file(name):
    path = FONT_DIR / name
    if not path.exists():
        FONT_DIR.mkdir(exist_ok=True)
        urllib.request.urlretrieve(FONT_URLS[name], path)
    return path


_static = {}


def static_font(face):
    """Raw bytes of one face: ('G', weight) for Space Grotesk, ('M', 400) for Space Mono."""
    if face not in _static:
        family, weight = face
        if family == "G":
            font = instancer.instantiateVariableFont(TTFont(font_file("SpaceGrotesk.ttf")), {"wght": weight})
        else:
            font = TTFont(font_file("SpaceMono-Regular.ttf"))
        buf = io.BytesIO()
        font.save(buf)
        _static[face] = buf.getvalue()
    return _static[face]


_metrics = {}


def advance(face, s, size, spacing=0.0):
    """Width of s in px, from the font's own advance widths (kerning ignored)."""
    if face not in _metrics:
        font = TTFont(io.BytesIO(static_font(face)))
        _metrics[face] = (font.getBestCmap(), font["hmtx"], font["head"].unitsPerEm)
    cmap, hmtx, upm = _metrics[face]
    units = sum(hmtx[cmap.get(ord(ch), ".notdef")][0] for ch in s)
    return units / upm * size + spacing * size * len(s)


MONO = 0.612  # Space Mono's advance, in em


def font_face(face, chars):
    font = TTFont(io.BytesIO(static_font(face)))
    opts = subset.Options()
    opts.flavor = "woff"
    opts.layout_features = ["kern"]
    opts.name_IDs = []
    sub = subset.Subsetter(opts)
    sub.populate(text="".join(sorted(chars)))
    sub.subset(font)
    buf = io.BytesIO()
    font.save(buf)
    data = base64.b64encode(buf.getvalue()).decode()
    family = "G" if face[0] == "G" else "M"
    return (f"@font-face{{font-family:{family};font-weight:{face[1]};"
            f"src:url(data:font/woff;base64,{data}) format('woff')}}")


# ------------------------------------------------------------ svg builder

def esc(s):
    return html.escape(s, quote=True)


class Svg:
    """One SVG file: collects elements, keyframes and the glyphs it uses."""

    def __init__(self, w, h, theme, title, still):
        self.w, self.h, self.t = w, h, THEMES[theme]
        self.title = title
        self.still = still  # the moment shown when motion is reduced
        self.parts, self.rules, self.defs = [], [], []
        self.used = defaultdict(set)

    def add(self, *parts):
        self.parts.extend(parts)

    def text(self, x, y, s, size=14, weight=400, mono=False, fill="ink", attrs="",
             spacing=None, anchor=None):
        face = ("M", 400) if mono else ("G", weight)
        self.used[face] |= set(s)
        fill = self.t.get(fill, fill)
        extra = ""
        if spacing:
            extra += f' letter-spacing="{spacing}em"'
        if anchor:
            extra += f' text-anchor="{anchor}"'
        return (f'<text x="{x:.2f}" y="{y:.2f}" font-family="{face[0]}" font-weight="{face[1]}" '
                f'font-size="{size}" fill="{fill}" xml:space="preserve"{extra} {attrs}>{esc(s)}</text>')

    def rich(self, x, y, runs, size=12, attrs=""):
        """One monospace line in several colours; runs are (text, colour-token)."""
        for s, _ in runs:
            self.used[("M", 400)] |= set(s)
        spans = "".join(f'<tspan fill="{self.t.get(c, c)}">{esc(s)}</tspan>' for s, c in runs)
        return (f'<text x="{x:.2f}" y="{y:.2f}" font-family="M" font-size="{size}" '
                f'xml:space="preserve" {attrs}>{spans}</text>')

    def win(self, spans, period, loop=False):
        """Attributes that show an element only during (start, end) spans, in seconds.

        step-end holds each keyframe until the next, so every switch is a hard cut.
        end=None keeps it on. Elements visible at self.still get class `fin`, which
        is what a reader who prefers reduced motion sees."""
        name = f"k{len(self.rules)}"
        frames = {0.0: 0}
        for start, end in spans:
            frames[round(start / period * 100, 3)] = 1
            if end is not None:
                frames[round(end / period * 100, 3)] = 0
        if 100.0 not in frames:
            frames[100.0] = frames[max(frames)]
        body = "".join(f"{p}%{{opacity:{v}}}" for p, v in sorted(frames.items()))
        self.rules.append(f"@keyframes {name}{{{body}}}")
        at = self.still % period if loop else self.still
        on = any(s <= at and (e is None or at < e) for s, e in spans)
        cls = ' class="fin"' if on else ""
        count = "infinite" if loop else "1"
        return f'{cls} style="opacity:0;animation:{name} {period}s step-end {count} forwards"'

    def rule(self, css):
        self.rules.append(css)

    def card(self, x, y, w, h, fill="surface", r=14, shadow=6):
        t = self.t
        return (f'<rect x="{x + shadow}" y="{y + shadow}" width="{w}" height="{h}" rx="{r}" fill="{t["border"]}"/>'
                f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{t.get(fill, fill)}" '
                f'stroke="{t["border"]}" stroke-width="2"/>')

    def window(self, x, y, w, h, title, bar=32):
        """A card with a title bar, like the windows on the site's canvas."""
        t = self.t
        r = 14
        path = (f"M{x} {y + bar}V{y + r}a{r} {r} 0 0 1 {r}-{r}h{w - 2 * r}"
                f"a{r} {r} 0 0 1 {r} {r}V{y + bar}z")
        dots = "".join(f'<circle cx="{x + 18 + i * 15}" cy="{y + bar / 2}" r="4.2" fill="none" '
                       f'stroke="{t["border"]}" stroke-width="1.6"/>' for i in range(3))
        return (self.card(x, y, w, h)
                + f'<path d="{path}" fill="{t["bar"]}" stroke="{t["border"]}" stroke-width="2"/>'
                + dots
                + self.text(x + 70, y + bar / 2 + 4.5, title, size=12.5, weight=500, fill="muted"))

    def paper(self, x, y, w, h, grid=40):
        """The site's floor: warm paper, a soft glow from the top and a faint grid."""
        t = self.t
        gid = f"g{len(self.defs)}"
        self.defs.append(
            f'<pattern id="{gid}p" width="{grid}" height="{grid}" patternUnits="userSpaceOnUse" '
            f'x="{x}" y="{y}"><path d="M{grid} 0V{grid}H0" fill="none" stroke="{t["grid"]}"/></pattern>'
            f'<radialGradient id="{gid}r" cx="0.5" cy="0" r="0.8"><stop offset="0" stop-color="{t["glow"]}"/>'
            f'<stop offset="1" stop-color="{t["glow"]}" stop-opacity="0"/></radialGradient>'
            f'<clipPath id="{gid}c"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14"/></clipPath>')
        return (self.card(x, y, w, h, fill="paper")
                + f'<g clip-path="url(#{gid}c)"><rect x="{x}" y="{y}" width="{w}" height="{h}" fill="url(#{gid}p)"/>'
                + f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="url(#{gid}r)"/></g>'
                + f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="none" stroke="{self.t["border"]}" stroke-width="2"/>')

    def render(self):
        faces = "\n".join(font_face(f, chars) for f, chars in sorted(self.used.items()) if chars)
        return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" viewBox="0 0 {self.w} {self.h}" role="img" aria-labelledby="t">
<title id="t">{esc(self.title)}</title>
<defs>{''.join(self.defs)}</defs>
<style>
{faces}
{chr(10).join(self.rules)}
@media (prefers-reduced-motion: reduce){{*{{animation:none!important}}.fin{{opacity:1!important}}}}
</style>
{chr(10).join(self.parts)}
</svg>
"""


# ------------------------------------------------------------------ hero

# The classic cat, sitting on now.txt with its paws over the edge.
HERO_HEAD = "  /\\_/\\"
HERO_EYES = {"open": " ( o.o )", "blink": " ( -.- )", "happy": " ( ^.^ )"}
HERO_BODY = ["  > ^ <", ' (")_(")']


NOW = [
    ("building", "scalable web"),
    ("", "platforms"),
    ("building", "offline-first"),
    ("", "apps"),
    ("web", "& mobile"),
    ("", "developer"),
]


def hero(theme):
    W, H = 840, 404
    c = Svg(W, H, theme, "Bikila Belay, Addis Ababa, Ethiopia. Computer Science Graduate (Jimma University) | "
            "Full-Stack Web & Mobile Developer building scalable software solutions.", still=6)
    t = c.t
    c.add(c.paper(2, 2, W - 10, H - 10))

    x0 = 40
    c.add(c.text(x0, 58, "ADDIS ABABA, ETHIOPIA", size=11, weight=500, fill="muted", spacing=0.16))
    lx = x0 + advance(("G", 500), "ADDIS ABABA, ETHIOPIA", 11, 0.16) + 14
    c.add(f'<line x1="{lx:.1f}" y1="54" x2="460" y2="54" stroke="{t["subtle"]}" stroke-width="1"/>')

    # The name rises into place, like the site's hero.
    c.rule("@keyframes rise{from{opacity:0;transform:translateY(18px)}to{opacity:1;transform:none}}")
    for i, (word, y) in enumerate([("BIKILA", 150), ("BELAY", 236)]):
        c.add(f'<g style="animation:rise .7s cubic-bezier(.16,1,.3,1) {0.1 + i * 0.12}s both">'
              + c.text(x0 - 4, y, word, size=100, weight=700, spacing=-0.03) + "</g>")

    for i, line in enumerate([
        "Computer Science Graduate",
        "(Jimma University) | Full-Stack",
        "Web & Mobile Developer building",
        "scalable software solutions.",
    ]):
        c.add(c.text(x0, 294 + i * 30, line, size=22))

    # now.txt
    wx0, wy0, ww, wh = 496, 128, 272, 214
    c.add(c.window(wx0, wy0, ww, wh, "now.txt"))
    fs, lh = 12, 19.5
    label_colour = t["ink"] if theme == "light" else t["accent"]
    for i, (label, value) in enumerate(NOW):
        c.add(c.rich(wx0 + 20, wy0 + 58 + i * lh, [(f"{label:<11}", label_colour), (value, "ink" if label else "muted")],
                     size=fs, attrs=c.win([(1.0 + i * 0.09, None)], 3)))

    # The cat: a slow blink now and then, a contented squint, and a tail
    # resting on the ledge that sways a little.
    cs, clh = 15, 16
    cw = MONO * cs
    cx = wx0 + ww - 11 * cw
    base = wy0 - 4
    rows = [HERO_HEAD, None] + HERO_BODY
    period = 8.0
    eyes = {
        "open": [(0, 2.5), (2.9, 5.2), (6.6, None)],
        "blink": [(2.5, 2.9)],
        "happy": [(5.2, 6.6)],
    }
    for i, row in enumerate(rows):
        y = base - (len(rows) - 1 - i) * clh
        if row is None:
            for k, v in HERO_EYES.items():
                c.add(c.text(cx, y, v, size=cs, mono=True, attrs=c.win(eyes[k], period, True)))
        else:
            c.add(c.text(cx, y, row, size=cs, mono=True))
    tx, ty = cx + 8 * cw, base
    c.rule("@keyframes sway{from{transform:rotate(-7deg)}to{transform:rotate(7deg)}}")
    c.add(f'<g style="transform-origin:{tx:.1f}px {ty - 3}px;animation:sway 2.4s ease-in-out infinite alternate">'
          + c.text(tx, ty, "_/", size=cs, mono=True) + "</g>")
    return c.render()


# ----------------------------------------------------------------- buttons

def button(theme, kind, label):
    """One of the site's buttons, as its own image so each can be a link."""
    t = THEMES[theme]
    size = 15
    tw = advance(("G", 500), label, size)
    pad = 22
    if kind == "primary":
        w = pad + tw + 12 + 30 + 8
    else:
        w = pad + tw + pad
    W, H = int(w + 10), 56
    c = Svg(W, H, theme, label, still=2)
    h = 44
    c.add(f'<rect x="6" y="8" width="{w - 4:.1f}" height="{h}" rx="22" fill="{t["border"]}"/>'
          f'<rect x="2" y="4" width="{w - 4:.1f}" height="{h}" rx="22" fill="{t["surface"]}" '
          f'stroke="{t["border"]}" stroke-width="2"/>')
    c.add(c.text(pad, 4 + h / 2 + 5, label, size=size, weight=500))
    if kind == "primary":
        ax = pad + tw + 12 + 15
        c.rule("@keyframes go{0%,70%,100%{transform:translateX(0)}82%{transform:translateX(3px)}}")
        c.add(f'<circle cx="{ax:.1f}" cy="{4 + h / 2}" r="15" fill="{t["accent"]}" stroke="{t["border"]}" stroke-width="1.5"/>'
              f'<g style="animation:go 2.4s ease-in-out infinite">'
              + c.text(ax, 4 + h / 2 + 5.5, "→", size=16, weight=700, fill="accent_ink", anchor="middle") + "</g>")
    return c.render()


BUTTONS = {
    "site": ("primary", "Portfolio"),
    "resume": ("plain", "Résumé PDF ↓"),
    "github": ("plain", "GitHub ↗"),
    "email": ("plain", "Email ↗"),
}


# ------------------------------------------------------------------ views

# The README loads this counter as an invisible image, so every visit counts.
# It only counts requests from GitHub's image proxy, so reading it here is free.
COUNTER = "https://komarev.com/ghpvc/?username=biko-2024"


def views_button(theme, views):
    """A pill like the plain buttons, with a live dot instead of an arrow."""
    t = THEMES[theme]
    label = f"{views:,} profile views"
    size = 15
    tw = advance(("G", 500), label, size)
    pad = 22
    dot = 10 + 10
    w = pad + dot + tw + pad
    W, H = int(w + 10), 56
    c = Svg(W, H, theme, label, still=0)
    h = 44
    cy = 4 + h / 2
    c.add(f'<rect x="6" y="8" width="{w - 4:.1f}" height="{h}" rx="22" fill="{t["border"]}"/>'
          f'<rect x="2" y="4" width="{w - 4:.1f}" height="{h}" rx="22" fill="{t["surface"]}" '
          f'stroke="{t["border"]}" stroke-width="2"/>')
    c.rule("@keyframes ping{from{transform:scale(1);opacity:.7}to{transform:scale(2.4);opacity:0}}")
    c.add(f'<circle cx="{pad + 5}" cy="{cy}" r="5" fill="{t["accent"]}" '
          f'style="transform-box:fill-box;transform-origin:center;animation:ping 2.4s ease-out infinite"/>'
          f'<circle cx="{pad + 5}" cy="{cy}" r="5" fill="{t["accent"]}" stroke="{t["border"]}" stroke-width="1.5"/>')
    c.add(c.text(pad + dot, cy + 5, label, size=size, weight=500))
    return c.render()


def render_views():
    views = json.loads(VIEWS.read_text())["views"]
    for theme in THEMES:
        (OUT / f"btn-views-{theme}.svg").write_text(views_button(theme, views))


def update_views():
    """Read the counter, then redraw only the views pill."""
    state = json.loads(VIEWS.read_text())
    req = urllib.request.Request(COUNTER, headers={"User-Agent": "biko-2024-readme"})
    svg = urllib.request.urlopen(req, timeout=20).read().decode()
    total = int(re.findall(r">([\d,]+)</text>", svg)[-1].replace(",", ""))
    if total > state["views"]:
        state["views"] = total
        VIEWS.write_text(json.dumps(state, indent=2) + "\n")
        render_views()
    print(f"views {state['views']}")


# ------------------------------------------------------------------- work

def work_head(theme):
    c = Svg(840, 96, theme, "Selected work: six projects worth opening", still=1)
    c.add(c.text(4, 30, "SELECTED WORK", size=11, weight=500, fill="muted", spacing=0.16))
    c.add(c.text(4, 70, "Six things worth opening", size=30, weight=700, spacing=-0.015))
    c.add(f'<line x1="4" y1="94" x2="836" y2="94" stroke="{c.t["border"]}" stroke-width="2"/>')
    return c.render()


def work_row(c, num, name, description, stack):
    """Render a selected project with its summary and technologies."""
    t = c.t
    c.add(c.text(4, 76, num, size=54, weight=700, fill="none", attrs=f'stroke="{t["ink"]}" stroke-width="1.3"'))
    c.add(c.text(104, 48, name, size=27, weight=700, spacing=-0.01))
    c.add(c.text(104, 76, description[0], size=14, fill="muted"))
    c.add(c.text(104, 98, description[1], size=14, fill="muted"))
    c.add(c.text(104, 130, "  ·  ".join(stack), size=10, weight=500, fill="subtle", spacing=0.08))
    c.add(c.text(832, 48, "↗", size=22, weight=500, anchor="end"))
    c.add(f'<line x1="4" y1="{c.h - 1.5}" x2="836" y2="{c.h - 1.5}" stroke="{t["subtle"]}" stroke-width="1" '
          f'stroke-opacity="0.6"/>')


def project(theme, number, name, description, lines, stack):
    c = Svg(840, 154, theme, f"{number} {name}. {description} Technologies: {', '.join(stack)}.", still=1)
    work_row(c, number, name, lines, stack)
    return c.render()


def ataipa(theme):
    return project(
        theme, "01", "ATAIPA Project",
        "Offline-first mobile fitness tracking system with automatic cloud sync, AI performance feedback, "
        "and multilingual support (English, Amharic, Afaan Oromo)",
        ["Offline-first mobile fitness tracking system with automatic cloud sync,",
         "AI performance feedback, and multilingual support (English, Amharic, Afaan Oromo)."],
        ["React Native", "FastAPI", "Python"],
    )


def osta(theme):
    return project(
        theme, "02", "OSTA Internship Management System",
        "Digitized application and approval workflow built at Oromia Science and Technology Authority",
        ["Digitized application and approval workflow built at Oromia Science and",
         "Technology Authority."],
        ["React.js", "Next.js", "Tailwind CSS", "Node.js", "Express", "MongoDB"],
    )


def cbtp(theme):
    return project(
        theme, "03", "CBTP Cooperative E-Commerce Platform",
        "Scalable backend modules for product, order, and payment management built for community "
        "cooperative stores",
        ["Scalable backend modules for product, order, and payment management built",
         "for community cooperative stores."],
        ["PHP", "Laravel", "TiDB Cloud", "React", "Vite", "Telegram Bot API"],
    )



def aaesaa(theme):
    return project(
        theme, "04", "AAESAA Smart Pole Grid Guard",
        "Real-time monitoring across 12 smart poles & 4 Addis Ababa corridors (3s refresh). "
        "Hybrid Welford Z-score anomaly detector (F1 = 1.0000 on benchmark) with SQLite logging.",
        ["Real-time monitoring across 12 smart poles & 4 Addis Ababa corridors (3s refresh).",
         "Hybrid Welford Z-score anomaly detector (F1 = 1.0000 on benchmark) with SQLite logging."],
        ["Python", "Dash", "SQLite", "Anomaly Detection", "Energy / Smart Grid"],
    )


def zebegna(theme):
    return project(
        theme, "05", "Zebegna IDS — Network Intrusion Detection",
        "Live packet capture & port-scan detection on Windows (Npcap) with real-time "
        "trilingual threat dashboard (English, Amharic, Afaan Oromo) on Render.",
        ["Live packet capture & port-scan detection on Windows (Npcap) with real-time",
         "trilingual threat dashboard (English, Amharic, Afaan Oromo) on Render."],
        ["Python", "Scapy", "Npcap", "Dash", "Plotly", "Gunicorn", "Render"],
    )


def quizbot(theme):
    return project(
        theme, "06", "Community Quiz & Content Bot (Telegram)",
        "Python 3 bot deployed on Render featuring automated bulk quiz parsing, interactive Afaan "
        "Oromo quizzes, and continuous uptime monitoring. Private repository",
        ["Python 3 bot deployed on Render featuring automated bulk quiz parsing,",
         "interactive Afaan Oromo quizzes, and continuous uptime monitoring."],
        ["Python 3", "Telegram Bot API", "Render", "Private repo"],
    )


# ------------------------------------------------------------------ stack

STACK = [
    ("Languages", ["Python", "PHP", "JavaScript", "TypeScript", "Java", "C++", "SQL"]),
    ("Frontend & Mobile", ["React.js", "Next.js", "Vue.js", "React Native", "Vite", "Tailwind CSS", "Inertia.js"]),
    ("Backend & APIs", ["FastAPI", "Laravel", "Node.js", "Express.js", "Dash", "Plotly", "REST APIs",
                        "Telegram Bot API"]),
    ("Security & Telemetry", ["Scapy", "Npcap", "Anomaly Detection", "Welford Z-score", "Incident Correlation"]),
    ("Databases & Cloud", ["SQLite", "TiDB Cloud", "MySQL", "PostgreSQL", "MongoDB", "Render", "Vercel",
                           "AWS (EC2, ECS, EKS, S3, Serverless)", "Git", "GitHub"]),
]

# Felix Lee's sleeping cat, a classic of the form.
NAP = [
    "      |\\      _,,,---,,_",
    "      /,`.-'`'    -.  ;-;;,_",
    "     |,4-  ) )-,_. ,\\ (  `'-'",
    "    '---''(_/--'  `-'\\_)",
]


def stack(theme):
    W = 840
    top = 118
    row_heights = [48, 78, 48, 70]
    H = top + sum(row_heights) + 44
    names = ", ".join(name for _, tools in STACK for name in tools)
    c = Svg(W, H, theme, f"What I build with: {names}. A cat is asleep on the last row.", still=5)
    t = c.t
    c.add(c.paper(2, 2, W - 10, H - 10))
    c.add(c.text(40, 54, "TOOLBOX", size=11, weight=500, fill="muted", spacing=0.16))
    c.add(c.text(40, 88, "What I build with", size=28, weight=700, spacing=-0.01))
    c.rule("@keyframes pop{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}")
    n, y = 0, top
    for (label, tools), row_h in zip(STACK, row_heights):
        c.add(c.text(40, y + 19, label.upper(), size=10.5, weight=500, fill="muted", spacing=0.12))
        x = 196
        chip_y = y
        for name in tools:
            tw = advance(("G", 500), name, 12)
            w = tw + 24
            if x + w > 812:
                x, chip_y = 196, chip_y + 38
            parts = [f'<rect x="{x + 3}" y="{chip_y + 3}" width="{w:.1f}" height="30" rx="8" fill="{t["border"]}"/>',
                     f'<rect x="{x}" y="{chip_y}" width="{w:.1f}" height="30" rx="8" fill="{t["surface"]}" '
                     f'stroke="{t["border"]}" stroke-width="1.8"/>']
            parts.append(c.text(x + 12, chip_y + 19.5, name, size=12, weight=500))
            c.add(f'<g style="animation:pop .45s cubic-bezier(.16,1,.3,1) {0.15 + n * 0.035:.3f}s both">'
                  + "".join(parts) + "</g>")
            n += 1
            x += w + 10
        y += row_h
    fs = 13
    nx = W - 52 - MONO * fs * 29
    ny = top + sum(row_heights[:-1]) + 14
    for i, row in enumerate(NAP):
        c.add(c.text(nx, ny + i * 15, row, size=fs, mono=True, fill="muted"))
    c.rule("@keyframes zz{0%{opacity:0;transform:translate(0,0)}25%{opacity:1}100%{opacity:0;transform:translate(10px,-26px)}}")
    for j, size in enumerate([10, 12, 14]):
        c.add(f'<g style="opacity:0;animation:zz 3.6s linear {j * 1.2}s infinite">'
              + c.text(nx + 2 + j * 9, ny + 12, "z", size=size, mono=True, fill="subtle") + "</g>")
    return c.render()


# ----------------------------------------------------------------- footer
def footer(theme):
    W, H = 840, 222
    c = Svg(W, H, theme, "Contact Bikila Belay by email at bikilab04@gmail.com, on GitHub at "
            "https://github.com/biko-2024, or visit https://biko-2024.github.io.", still=1)
    c.add(c.card(2, 2, W - 10, H - 10, fill="band"))
    c.add(c.text(40, 54, "CONTACT", size=11, weight=500, fill="muted", spacing=0.16))
    c.add(c.text(40, 96, "Let’s build something.", size=34, weight=700, spacing=-0.02))
    c.add(c.text(40, 136, "Email: bikilab04@gmail.com", size=14, fill="muted"))
    c.add(c.text(40, 170, "GitHub: https://github.com/biko-2024  ·  Portfolio: https://biko-2024.github.io",
                 size=14, fill="muted"))
    return c.render()


PIECES = {
    "hero": hero, "work-head": work_head, "work-ataipa": ataipa, "work-osta": osta,
    "work-cbtp": cbtp, "work-aaesaa": aaesaa, "work-zebegna": zebegna,
    "work-quizbot": quizbot, "stack": stack, "footer": footer,
}


def main():
    OUT.mkdir(exist_ok=True)
    for old in OUT.glob("*.svg"):
        old.unlink()
    for theme in THEMES:
        for name, fn in PIECES.items():
            (OUT / f"{name}-{theme}.svg").write_text(fn(theme))
        for name, (kind, label) in BUTTONS.items():
            (OUT / f"btn-{name}-{theme}.svg").write_text(button(theme, kind, label))
    render_views()
    sizes = {p.name: p.stat().st_size // 1024 for p in sorted(OUT.glob("*.svg"))}
    print("  ".join(f"{k} {v}K" for k, v in sizes.items()))


if __name__ == "__main__":
    if "--views" in sys.argv:
        update_views()
    else:
        main()
