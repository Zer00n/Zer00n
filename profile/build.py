"""Build the profile's bento tiles (dark + light SVG) from content.json and the GitHub API.

    python profile/build.py --out dist [--readme README.md]

Fonts are subset per tile and embedded, so the SVGs render the same everywhere.
Set GITHUB_TOKEN to raise the API rate limit, CJK_FONT to point at Noto Sans SC [wght].
"""
import argparse
import base64
import datetime as dt
import html
import io
import json
import math
import os
import random
import re
import urllib.request
from collections import defaultdict
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

ROOT = Path(__file__).resolve().parent
CJK_FONT = os.environ.get("CJK_FONT", "C:/Windows/Fonts/NotoSansSC-VF.ttf")
RAW = "https://raw.githubusercontent.com/{user}/{user}/output/{name}"

W = 1260          # full bento row in design units
G = 6             # half gap: every tile carries its own transparent margin
PAD = 40          # inner padding from the panel edge

THEMES = {
    "dark": dict(panel="#0B0E0D", line="#1C2321", grid="#1B2220", ink="#D9DED6",
                 dim="#7D8882", sig="#7CFFB2"),
    "light": dict(panel="#F6F8F7", line="#DCE3DF", grid="#D5DDD9", ink="#101514",
                  dim="#5C6863", sig="#0A9157"),
}


def mix(a, b, t):
    a, b = [int(a[i:i + 2], 16) for i in (1, 3, 5)], [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02X}" for x, y in zip(a, b))


# ── fonts ─────────────────────────────────────────────────────────────────
class Font:
    def __init__(self, face, path, wght=None, keep=None):
        tt = TTFont(path)
        if keep is not None:                     # shrink a huge CJK font before instancing
            tt = self._subset(tt, keep)
        if "fvar" in tt:
            tt = instancer.instantiateVariableFont(tt, {"wght": wght or 400})
        buf = io.BytesIO()
        tt.save(buf)
        self.face, self.data = face, buf.getvalue()
        self.upem = tt["head"].unitsPerEm
        self.cmap = tt.getBestCmap()
        self.adv = {cp: tt["hmtx"][g][0] for cp, g in self.cmap.items()}
        self.cap = getattr(tt["OS/2"], "sCapHeight", 0) or self.upem * 0.7

    @staticmethod
    def _subset(tt, chars):
        opts = subset.Options()
        opts.layout_features = ["kern", "liga", "calt", "locl", "vert"]
        opts.name_IDs = ["*"]
        s = subset.Subsetter(opts)
        s.populate(text="".join(chars))
        s.subset(tt)
        return tt

    def has(self, ch):
        return ord(ch) in self.cmap

    def css(self, chars):
        chars = [c for c in chars if self.has(c)]
        if not chars:
            return ""
        tt = self._subset(TTFont(io.BytesIO(self.data)), chars + [" "])
        buf = io.BytesIO()
        tt.save(buf)
        b64 = base64.b64encode(buf.getvalue()).decode()
        return f"@font-face{{font-family:'{self.face}';src:url(data:font/ttf;base64,{b64}) format('truetype')}}"


FONTS = {}
STACKS = {  # css class -> font chain
    "mono": ["mono", "cjk"],
    "bold": ["bold", "cjk"],
    "disp": ["disp", "cjk"],
    "cjk": ["cjk"],
}


def load_fonts(all_text):
    FONTS["mono"] = Font("f-mono", ROOT / "fonts/JetBrainsMono-Regular.ttf")
    FONTS["bold"] = Font("f-bold", ROOT / "fonts/JetBrainsMono-Bold.ttf")
    FONTS["disp"] = Font("f-disp", ROOT / "fonts/Jura-Light.ttf")
    cjk = sorted({c for c in all_text if ord(c) > 0x2E7F})
    FONTS["cjk"] = Font("f-cjk", CJK_FONT, wght=350, keep=cjk + list("·—→↗★"))


def measure(text, size, cls="mono", ls=0.0):
    w = 0.0
    for ch in text:
        for name in STACKS[cls]:
            f = FONTS[name]
            if f.has(ch):
                w += f.adv[ord(ch)] * size / f.upem
                break
        else:
            w += size * 0.5
        w += ls
    return w


NO_BREAK_BEFORE = set("，。、；：！？）」』…,.;:!?)")


def wrap(text, size, maxw, lines_max, cls="mono"):
    tokens = re.findall(r"[\u2E80-\u9FFF\uFF00-\uFFEF「」]|[^\s\u2E80-\u9FFF\uFF00-\uFFEF「」]+\s*|\s+", text)
    lines, cur = [], ""
    for t in tokens:
        if cur.strip() and t[0] not in NO_BREAK_BEFORE and measure(cur + t.rstrip(), size, cls) > maxw:
            lines.append(cur.rstrip())
            cur = t.lstrip()
        else:
            cur += t
    if cur.strip():
        lines.append(cur.rstrip())
    if len(lines) > lines_max:
        last = lines[lines_max - 1]
        while last and measure(last + "…", size, cls) > maxw:
            last = last[:-1]
        lines = lines[:lines_max - 1] + [last.rstrip() + "…"]
    return lines


# ── svg ───────────────────────────────────────────────────────────────────
class Svg:
    def __init__(self, w, h, theme, label=None, label_zh=None):
        self.w, self.h, self.t = w, h, THEMES[theme]
        self.body, self.css, self.chars = [], [], defaultdict(set)
        self.x0, self.y0, self.x1, self.y1 = G + PAD, G + PAD, w - G - PAD, h - G - PAD
        t = self.t
        self.add(f'<rect x="{G + .5}" y="{G + .5}" width="{w - 2 * G - 1}" height="{h - 2 * G - 1}" '
                 f'rx="14" fill="{t["panel"]}" stroke="{t["line"]}"/>')
        if label:
            self.text(self.x0, self.y0 + 2, label, 13, t["dim"], ls=1.2)
        if label_zh:
            self.text(self.x1, self.y0 + 2, label_zh, 13, t["dim"], anchor="end")

    def add(self, s):
        self.body.append(s)

    def text(self, x, y, s, size, fill, cls="mono", anchor="start", ls=0.0, extra="", klass=""):
        for name in STACKS[cls]:
            self.chars[name].update(s)
        a = "" if anchor == "start" else f' text-anchor="{anchor}"'
        l = f' letter-spacing="{ls}"' if ls else ""
        k = f"{cls} {klass}".strip()
        self.add(f'<text x="{x:.1f}" y="{y:.1f}" class="{k}" font-size="{size}" fill="{fill}"{a}{l}{extra}>'
                 f'{html.escape(s)}</text>')

    def render(self):
        faces = []
        for name, chars in self.chars.items():
            f = FONTS[name]
            if name == "cjk":   # Latin always resolves to the first font in the chain
                chars = {c for c in chars if ord(c) > 0x2E7F or not FONTS["mono"].has(c)}
            faces.append(f.css(sorted(chars)))
        style = "".join(faces) + (
            ".mono{font-family:'f-mono','f-cjk',monospace}.bold{font-family:'f-bold','f-cjk',monospace;font-weight:700}"
            ".disp{font-family:'f-disp','f-cjk',sans-serif}.cjk{font-family:'f-cjk',sans-serif}"
        ) + "".join(self.css)
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
                f'viewBox="0 0 {self.w} {self.h}"><style>{style}</style>' + "".join(self.body) + "</svg>")


REDUCED = ("@media (prefers-reduced-motion:reduce){*{animation:none!important}"
           ".trace{stroke-dashoffset:0!important}.node{opacity:1!important}}")


# ── tiles ─────────────────────────────────────────────────────────────────
def tile_hero(theme, c, data):
    s = Svg(W, 420, theme)
    t = s.t
    x0 = s.x0 + 4
    s.text(x0, s.y0 + 6, "FIG.00 — SIGNAL FIELD", 13, t["dim"], ls=1.2)
    s.text(s.x1, s.y0 + 6, f"ID 0x{data['id']:X} · OBS. {data['since']} → {data['now']}", 13, t["dim"],
           anchor="end", ls=1.2)

    # signal field: faint grid as a pattern, hits as dots, a quiet zone around each verified node
    rnd = random.Random(data["id"])
    step, fx0, fx1, fy0, fy1 = 10, 680, s.x1, 100, 318
    cols, rows = int((fx1 - fx0) // step) + 1, int((fy1 - fy0) // step) + 1
    act, a = [], 0.35
    for _ in range(cols):
        a = min(0.85, max(0.12, a + rnd.uniform(-0.08, 0.08)))
        act.append(min(1.0, a + (0.35 if rnd.random() < 0.06 else 0)))
    hits = {}
    for col in range(cols):
        centre = rows * (0.5 + 0.28 * math.sin(col / 9) * math.cos(col / 23))
        for r in range(rows):
            p = act[col] * math.exp(-((abs(r - centre) / rows) ** 2) / 0.06)
            if rnd.random() < p:
                hits[(col, r)] = (p, rnd.random())
    node_cols = [c_ for c_ in range(3, cols - 1, max(1, cols // 8))][:9]
    nodes = []
    for col in node_cols:
        r = max(range(rows), key=lambda r: hits.get((col, r), (0, 0))[0] + rnd.random() * 1e-3)
        nodes.append((fx0 + col * step, fy0 + r * step))

    def label_at(x, y):
        return (x + 8, y - 10) if y > fy0 + 20 else (x + 8, y + 16)

    s.add(f'<defs><pattern id="g" x="{fx0 - 5}" y="{fy0 - 5}" width="{step}" height="{step}" '
          f'patternUnits="userSpaceOnUse"><circle cx="5" cy="5" r="0.8" fill="{t["grid"]}"/></pattern>'
          f'<mask id="q"><rect width="{W}" height="420" fill="#fff"/>'
          + "".join(f'<circle cx="{x}" cy="{y}" r="11" fill="#000"/>'
                    f'<rect x="{label_at(x, y)[0] - 3}" y="{label_at(x, y)[1] - 11}" width="22" height="14" fill="#000"/>'
                    for x, y in nodes)
          + "</mask></defs>")
    dots = [f'<rect x="{fx0 - 5}" y="{fy0 - 5}" width="{fx1 - fx0 + 10}" height="{fy1 - fy0 + 10}" fill="url(#g)"/>']
    for (col, r), (p, v) in hits.items():
        dots.append(f'<circle cx="{fx0 + col * step}" cy="{fy0 + r * step}" r="1.25" '
                    f'fill="{mix(t["grid"], t["ink"], 0.3 + 0.5 * p * v)}"/>')
    s.add(f'<g mask="url(#q)">{"".join(dots)}</g>')

    path = [nodes[0]]
    for (xa, ya), (xb, yb) in zip(nodes, nodes[1:]):
        xm = fx0 + round(((xa + xb) / 2 - fx0) / step) * step
        path += [(xm, ya), (xm, yb), (xb, yb)]
    length = sum(abs(xb - xa) + abs(yb - ya) for (xa, ya), (xb, yb) in zip(path, path[1:]))
    pts = " ".join(f"{x},{y}" for x, y in path)
    s.add(f'<polyline class="trace" points="{pts}" fill="none" stroke="{t["sig"]}" stroke-opacity=".55" '
          f'stroke-width="1" stroke-dasharray="{length}" stroke-dashoffset="{length}"/>')
    s.css.append(f".trace{{animation:draw 3.2s cubic-bezier(.6,0,.2,1) .4s forwards}}"
                 f"@keyframes draw{{to{{stroke-dashoffset:0}}}}"
                 f".node{{opacity:0;animation:on .5s ease-out forwards}}@keyframes on{{to{{opacity:1}}}}")
    run = 0
    for i, (x, y) in enumerate(nodes):
        if i:
            (xa, ya) = nodes[i - 1]
            run += abs(x - xa) + abs(y - ya)
        delay = 0.4 + 3.2 * (run / length) ** 0.8 if length else 0
        lx, ly = label_at(x, y)
        s.add(f'<g class="node" style="animation-delay:{delay:.2f}s">'
              f'<circle cx="{x}" cy="{y}" r="5" fill="none" stroke="{t["sig"]}" stroke-width="1"/>'
              f'<circle cx="{x}" cy="{y}" r="1.7" fill="{t["sig"]}"/></g>')
        s.text(lx, ly, f"{i:02d}", 10, mix(t["panel"], t["sig"], .8), klass="node", extra=f' style="animation-delay:{delay:.2f}s"')
    # scale + axis
    sy = fy1 + 16
    s.add(f'<path d="M{fx0} {sy}H{fx1}M{fx0 - 16} {fy0}V{fy1}" stroke="{t["dim"]}" stroke-width=".6" stroke-opacity=".7"/>')
    ticks = "".join(f"M{fx0 + col * step} {sy}v{6 if col % 16 == 0 else 3}" for col in range(cols))
    ticks += "".join(f"M{fx0 - 19} {fy0 + r * step}h3" for r in range(0, rows, 5))
    s.add(f'<path d="{ticks}" stroke="{t["dim"]}" stroke-width=".6" stroke-opacity=".7"/>')
    for col in range(0, cols, 16):
        s.text(fx0 + col * step, sy + 20, f"0x{col:02X}", 10, t["dim"], anchor="middle")
    s.text(fx1, sy + 20, "t →", 10, t["dim"], anchor="end")

    # monumental name: ZER + two instrument zeros + N
    size, base = 132, 236
    disp = FONTS["disp"]
    cap = disp.cap * size / disp.upem
    s.text(x0 - 4, base, "ZER", size, t["ink"], cls="disp")
    rr, gap, stroke = cap / 2, 10, 4.8
    cx1 = x0 - 4 + measure("ZER", size, "disp") + gap + rr
    cx2 = cx1 + 2 * rr + gap
    cy = base - rr
    for cx in (cx1, cx2):
        s.add(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{rr - stroke / 2:.1f}" fill="none" stroke="{t["ink"]}" stroke-width="{stroke}"/>')
    k = rr - stroke - 6
    s.add(f'<path d="M{cx1 - 5:.1f} {cy:.1f}h10M{cx1:.1f} {cy - 5:.1f}v10" stroke="{t["dim"]}" stroke-width=".8"/>'
          f'<path d="M{cx2 - k:.1f} {cy:.1f}h{2 * k:.1f}M{cx2:.1f} {cy - k:.1f}v{2 * k:.1f}" stroke="{t["sig"]}" stroke-opacity=".6" stroke-width=".8"/>'
          f'<circle class="pulse" cx="{cx2:.1f}" cy="{cy:.1f}" r="7" fill="none" stroke="{t["sig"]}" stroke-width="1"/>'
          f'<circle cx="{cx2:.1f}" cy="{cy:.1f}" r="2.6" fill="{t["sig"]}"/>')
    s.css.append(".pulse{transform-box:fill-box;transform-origin:center;animation:pulse 2.8s ease-out 3.6s infinite;opacity:0}"
                 "@keyframes pulse{0%{transform:scale(.4);opacity:.9}100%{transform:scale(2.6);opacity:0}}")
    nx = cx2 + rr + gap - 2
    s.text(nx, base, "N", size, t["ink"], cls="disp")
    end = nx + measure("N", size, "disp")
    dy = base - cap - 24
    s.add(f'<path d="M{x0 - 4} {dy}H{end:.1f}M{x0 - 4} {dy - 3}v6M{end:.1f} {dy - 3}v6" stroke="{t["dim"]}" stroke-width=".6"/>')
    s.text((x0 - 4 + end) / 2, dy - 7, "ZER·00·N", 10, t["dim"], anchor="middle", ls=1)

    # bilingual line with a blinking cursor
    s.text(x0, base + 46, c["tagline"]["zh"], 22, t["ink"], cls="cjk")
    en_y = base + 80
    s.text(x0, en_y, c["tagline"]["en"], 13, t["dim"], ls=1.6)
    cur_x = x0 + measure(c["tagline"]["en"], 13, ls=1.6) + 4
    s.add(f'<rect class="cursor" x="{cur_x:.1f}" y="{en_y - 11}" width="8" height="14" fill="{t["sig"]}"/>')
    s.css.append(".cursor{animation:blink 1.1s steps(1) infinite}@keyframes blink{50%{opacity:0}}")

    fy = s.y1 + 2
    d = c["discipline"]
    head = f'{d["en"]}  /  '
    s.text(x0, fy, head + d["zh"], 13, t["dim"], ls=1.2)
    s.add(f'<circle cx="{x0 + measure(head + d["zh"], 13, ls=1.2) + 10:.1f}" cy="{fy - 4}" r="2" fill="{t["sig"]}"/>')
    s.text(s.x1, fy, d["right"], 13, t["dim"], anchor="end", ls=1.2)
    s.css.append(REDUCED)
    return s


def tile_whoami(theme, c, data):
    s = Svg(840, 340, theme, "FIG.01 · WHOAMI", "关于")
    t = s.t
    y = s.y0 + 54
    s.text(s.x0, y, "$", 17, t["sig"])
    s.text(s.x0 + 22, y, "whoami", 17, t["ink"])
    y += 44
    kx, vx = s.x0 + 22, s.x0 + 112
    for row in c["whoami"]:
        s.text(kx, y, row["key"], 15, t["dim"])
        s.text(vx, y, row["zh"], 17, t["ink"], cls="mono")
        if row.get("en"):
            y += 25
            s.text(vx, y, row["en"], 14, t["dim"])
        y += 38
    return s


def tile_stats(theme, c, data):
    s = Svg(420, 340, theme, "FIG.02 · TELEMETRY", "数据")
    t = s.t
    cells = [(str(data["own_repos"]), "REPOS", "原创仓库"), (str(data["stars"]), "STARS", "星标"),
             (data["since"][:4], "SINCE", "始于"), (str(len(data["langs"])), "LANGS", "语言")]
    for i, (num, en, zh) in enumerate(cells):
        x = s.x0 + (i % 2) * 170
        y = s.y0 + 76 + (i // 2) * 92
        s.text(x, y, num, 50, t["ink"], cls="disp")
        s.text(x, y + 24, en, 12, t["dim"], ls=1.4)
        s.text(x + measure(en, 12, ls=1.4) + 8, y + 24, zh, 12, t["dim"], cls="cjk")
    s.add(f'<circle cx="{s.x0 + 170 + measure(cells[1][0], 50, "disp") + 10:.1f}" cy="{s.y0 + 40}" r="3" fill="{t["sig"]}"/>')

    # language share bar
    by = s.y1 - 30
    total = sum(v for _, v in data["langs"]) or 1
    top = data["langs"][:4]
    rest = total - sum(v for _, v in top)
    parts = top + ([("Other", rest)] if rest > 0 else [])
    ramp = [t["sig"], mix(t["sig"], t["dim"], .5), t["dim"], mix(t["dim"], t["panel"], .45), t["line"]]
    x, bw = s.x0, s.x1 - s.x0
    for i, (_, v) in enumerate(parts):
        w = bw * v / total
        s.add(f'<rect x="{x:.1f}" y="{by}" width="{max(w - 2, 1):.1f}" height="6" fill="{ramp[i]}"/>')
        x += w
    lx = s.x0
    for i, (name, v) in enumerate(parts[:3]):
        label = f"{name} {round(100 * v / total)}%"
        s.add(f'<rect x="{lx}" y="{by + 18}" width="6" height="6" fill="{ramp[i]}"/>')
        s.text(lx + 11, by + 25, label, 12, t["dim"])
        lx += measure(label, 12) + 26
    return s


def tile_stack(theme, c, data):
    s = Svg(W, 190, theme, "FIG.03 · STACK", "技术栈")
    t = s.t
    items = c["stack"]
    cw = (s.x1 - s.x0) / len(items)
    top = s.y0 + 26
    ticks = "".join(f"M{s.x0 + i * cw:.1f} {top}v{8 if i % 4 == 0 else 4}" for i in range(len(items) + 1))
    s.add(f'<path d="M{s.x0} {top}H{s.x1}{ticks}" stroke="{t["dim"]}" stroke-opacity=".6" stroke-width=".6"/>')
    for i, it in enumerate(items):
        cx = s.x0 + i * cw + cw / 2
        d = icon_path(it["slug"])
        if d:
            sc = 30 / 24
            s.add(f'<path transform="translate({cx - 15:.1f} {top + 28}) scale({sc})" d="{d}" fill="{t["ink"]}"/>')
        s.text(cx, top + 86, it["label"], 13, t["dim"], anchor="middle")
    return s


def tile_project(theme, p, data, w, h, fig, big):
    s = Svg(w, h, theme, fig, "精选" if big else "项目")
    t = s.t
    meta = data["repos"].get(p["repo"], {})
    name_size = 38 if big else 28
    while measure(p["repo"], name_size, "disp") + 10 + name_size * .6 > s.x1 - s.x0:
        name_size -= 1
    y = s.y0 + (70 if big else 58)
    s.text(s.x0 - 2, y, p["repo"], name_size, t["ink"], cls="disp")
    nx = s.x0 + measure(p["repo"], name_size, "disp") + 10
    s.text(nx, y - 2, "↗", round(name_size * .6), t["dim"], cls="mono")
    zs, es = (19, 15) if big else (17, 14)
    y += 40 if big else 34
    for line in wrap(p["zh"], zs, s.x1 - s.x0, 2, "cjk"):
        s.text(s.x0, y, line, zs, t["ink"], cls="cjk")
        y += zs + 9
    y += 2
    for line in wrap(p["en"], es, s.x1 - s.x0, 2 if big else 1):
        s.text(s.x0, y, line, es, t["dim"])
        y += es + 8
    # footer row: tags left, stars + language right
    fy = s.y1 - 2
    x = s.x0
    for tag in p["tags"]:
        tw = measure(tag, 12) + 18
        if x + tw > s.x1 - 110:
            break
        s.add(f'<rect x="{x:.1f}" y="{fy - 17}" width="{tw:.1f}" height="24" rx="12" fill="none" stroke="{t["line"]}"/>')
        s.text(x + 9, fy, tag, 12, t["dim"])
        x += tw + 8
    right = []
    if meta.get("stars"):
        right.append(f'★ {meta["stars"]}')
    if meta.get("language") and meta["language"] not in p["tags"]:
        right.append(meta["language"])
    if right:
        txt = "  ".join(right)
        s.text(s.x1, fy, txt, 13, t["sig"] if meta.get("stars") else t["dim"], anchor="end")
    return s


def tile_index(theme, c, data):
    s = Svg(420, 260, theme, "FIG.05 · INDEX", "全部仓库")
    t = s.t
    s.text(s.x0 - 2, s.y0 + 116, str(data["public_repos"]), 80, t["ink"], cls="disp")
    s.text(s.x0, s.y1 - 2, "PUBLIC REPOSITORIES · 公开仓库", 13, t["dim"], ls=1.2)
    s.text(s.x1, s.y1 - 2, "↗", 16, t["sig"], anchor="end")
    return s


def tile_contact(theme, c, data):
    s = Svg(420, 260, theme, "FIG.06 · CONTACT", "联系")
    t = s.t
    user, domain = c["email"].split("@")
    s.text(s.x0, s.y0 + 88, user, 30, t["ink"], cls="disp")
    s.text(s.x0, s.y0 + 126, "@" + domain, 30, t["ink"], cls="disp")
    s.text(s.x0, s.y1 - 2, "MAIL · 邮件", 13, t["dim"], ls=1.2)
    s.text(s.x1, s.y1 - 2, "↗", 16, t["sig"], anchor="end")
    return s


# ── data ──────────────────────────────────────────────────────────────────
def api(path):
    req = urllib.request.Request("https://api.github.com" + path, headers={"Accept": "application/vnd.github+json",
                                                                       "User-Agent": "profile-build"})
    if os.environ.get("GITHUB_TOKEN"):
        req.add_header("Authorization", "Bearer " + os.environ["GITHUB_TOKEN"])
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def fetch(c):
    user = api(f"/users/{c['user']}")
    repos = api(f"/users/{c['user']}/repos?per_page=100&type=owner")
    own = [r for r in repos if not r["fork"]]
    langs = defaultdict(int)
    for r in own:
        for k, v in api(f"/repos/{c['user']}/{r['name']}/languages").items():
            if k not in c["exclude_languages"]:
                langs[k] += v
    now = dt.datetime.now(dt.timezone.utc)
    return {
        "id": user["id"],
        "since": user["created_at"][:7].replace("-", "."),
        "now": now.strftime("%Y.%m"),
        "public_repos": user["public_repos"],
        "own_repos": len(own),
        "stars": sum(r["stargazers_count"] for r in own),
        "langs": sorted(langs.items(), key=lambda kv: -kv[1]),
        "repos": {r["name"]: {"stars": r["stargazers_count"], "language": r["language"]} for r in repos},
    }


def icon_path(slug):
    cache = ROOT / "icons" / f"{slug}.svg"
    if not cache.exists():
        cache.parent.mkdir(exist_ok=True)
        url = f"https://cdn.jsdelivr.net/npm/simple-icons@latest/icons/{slug}.svg"
        try:
            cache.write_bytes(urllib.request.urlopen(url, timeout=30).read())
        except OSError:
            return None
    m = re.search(r'<path d="([^"]+)"', cache.read_text(encoding="utf-8"))
    return m and m.group(1)


# ── layout ────────────────────────────────────────────────────────────────
def layout(c):
    """Bento rows: (name, design width, builder, link, alt)."""
    u = c["user"]
    repo = lambda r: f"https://github.com/{u}/{r}"
    rows = [
        [("hero", W, tile_hero, None, "ZER00N — 只展示能被验证的 / only what can be verified is shown")],
        [("whoami", 840, tile_whoami, None, "whoami: " + " / ".join(r["zh"] for r in c["whoami"])),
         ("stats", 420, tile_stats, f"https://github.com/{u}?tab=repositories", "GitHub stats: repos, stars, languages")],
        [("stack", W, tile_stack, None, "Stack: " + ", ".join(i["label"] for i in c["stack"]))],
    ]
    feat = []
    for i, p in enumerate(c["featured"]):
        b = (lambda p, f: lambda th, c_, d: tile_project(th, p, d, 630, 300, f, True))(p, f"FIG.04·{'AB'[i]}")
        feat.append((p["repo"], 630, b, repo(p["repo"]), f"{p['repo']}: {p['zh']} {p['en']}"))
    rows.append(feat)
    small = []
    for i, p in enumerate(c["projects"]):
        b = (lambda p, f: lambda th, c_, d: tile_project(th, p, d, 420, 260, f, False))(p, f"FIG.04·{'CDEF'[i]}")
        small.append((p["repo"], 420, b, repo(p["repo"]), f"{p['repo']}: {p['zh']} {p['en']}"))
    rows.append(small[:3])
    rows.append([small[3],
                 ("index", 420, tile_index, f"https://github.com/{u}?tab=repositories", "All public repositories"),
                 ("contact", 420, tile_contact, f"mailto:{c['email']}", f"Email: {c['email']}")])
    return rows


def readme(c, rows):
    u = c["user"]
    out = ["<!-- Generated by profile/build.py — edit profile/content.json, then rebuild. -->", ""]
    for row in rows:
        cells = []
        for name, w, _, link, alt in row:
            pct = f"{w / W * 100:.2f}".rstrip("0").rstrip(".") + "%"
            pic = (f'<picture><source media="(prefers-color-scheme: dark)" srcset="{RAW.format(user=u, name=name + "-dark.svg")}">'
                   f'<img src="{RAW.format(user=u, name=name + "-light.svg")}" width="{pct}" alt="{html.escape(alt)}"></picture>')
            cells.append(f'<a href="{link}">{pic}</a>' if link else pic)
        out += ['<p align="center">' + "".join(cells) + "</p>", ""]
    out += ['<p align="center"><picture>'
            f'<source media="(prefers-color-scheme: dark)" srcset="{RAW.format(user=u, name="snake-dark.svg")}">'
            f'<img alt="contribution snake" src="{RAW.format(user=u, name="snake-light.svg")}" width="100%"></picture></p>', "",
            '<p align="center"><sub><code>EOF · 0x1C58B6D</code></sub></p>', ""]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="dist")
    ap.add_argument("--readme")
    args = ap.parse_args()
    c = json.loads((ROOT / "content.json").read_text(encoding="utf-8"))
    cache = ROOT / ".cache" / "data.json"
    try:
        data = fetch(c)
        cache.parent.mkdir(exist_ok=True)
        cache.write_text(json.dumps(data), encoding="utf-8")
    except OSError as e:          # rate limit or offline: fall back to the last good snapshot
        if not cache.exists():
            raise
        print("GitHub API unavailable, using cached data:", e)
        data = json.loads(cache.read_text(encoding="utf-8"))
    load_fonts(json.dumps(c, ensure_ascii=False) + "关于数据技术栈精选项目原创仓库星标始于语言全部仓库公开仓库联系邮件")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = layout(c)
    for row in rows:
        for name, _, build, _, _ in row:
            for theme in THEMES:
                (out / f"{name}-{theme}.svg").write_text(build(theme, c, data).render(), encoding="utf-8")
    if args.readme:
        Path(args.readme).write_text(readme(c, rows), encoding="utf-8")
    print("built", sum(len(r) for r in rows) * 2, "tiles ->", out)


if __name__ == "__main__":
    main()
