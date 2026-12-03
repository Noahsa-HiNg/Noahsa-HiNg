#!/usr/bin/env python3
"""Cyberdeck: render the cyberpunk profile panels in ../assets from live GitHub data.

    GITHUB_TOKEN=<token> python scripts/build.py                    fetch, render, write README.md
    GITHUB_TOKEN=<token> python scripts/build.py --save snap.json   ...and keep the data snapshot
    python scripts/build.py --data snap.json                        re-render a snapshot offline

Copy, projects and the tech list live in scripts/profile.json. README.md is generated
from it, so edit that file rather than the README. Only public repositories are read.
Needs fonttools + brotli (pip install fonttools brotli). Fonts are SIL OFL, see scripts/fonts.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import io
import json
import math
import os
import random
import urllib.request
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from fontTools import subset
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = ROOT / "assets"
CFG = json.loads((HERE / "profile.json").read_text(encoding="utf-8"))

# ── palette ─────────────────────────────────────────────────────────────────
BG0, BG1 = "#05060A", "#0A0B12"
LINE, DIM, MID, TXT = "#262B3D", "#6B7290", "#A9B0C8", "#ECEDF5"
YEL, CYN, RED, MAG = "#FCEE0A", "#00F0FF", "#FF003C", "#FF2BD6"
INK = BG0  # text printed on yellow
NAMED = {"yellow": YEL, "cyan": CYN, "red": RED, "magenta": MAG, "dim": DIM}

# ── fonts ───────────────────────────────────────────────────────────────────
SANS = "'Segoe UI','Helvetica Neue',Arial,sans-serif"
FONTS = {
    "D": ("SairaExtraCondensed-Black.ttf", "Impact,'Arial Narrow',sans-serif"),
    "U": ("ChakraPetch-Regular.ttf", SANS),
    "S": ("ChakraPetch-SemiBold.ttf", SANS),
    "B": ("ChakraPetch-Bold.ttf", SANS),
    "M": ("JetBrainsMono-Medium.ttf", "ui-monospace,SFMono-Regular,Menlo,Consolas,monospace"),
}
_loaded: dict = {}


def _font(key):
    if key not in _loaded:
        tt = TTFont(HERE / "fonts" / FONTS[key][0])
        _loaded[key] = (tt, tt.getBestCmap(), tt["hmtx"].metrics, tt["head"].unitsPerEm)
    return _loaded[key]


def num(v) -> str:
    return f"{float(v):.1f}".rstrip("0").rstrip(".")


def esc(s) -> str:
    return escape(str(s), {'"': "&quot;"})


def tw(key, s, size, ls=0.0) -> float:
    """Advance width of s in px (kerning ignored), letter-spacing between glyphs."""
    _, cmap, hmtx, upm = _font(key)
    adv = sum(hmtx[cmap[ord(c)]][0] if ord(c) in cmap else upm * 0.55 for c in s)
    return adv * size / upm + ls * max(len(s) - 1, 0)


def fit(key, s, size, width, ls=0.0) -> float:
    w = tw(key, s, size, ls)
    return size if w <= width else size * width / w


def clip(key, s, size, width) -> str:
    if tw(key, s, size) <= width:
        return s
    while s and tw(key, s + "…", size) > width:
        s = s[:-1]
    return s.rstrip() + "…"


def wrap(key, s, size, width) -> list[str]:
    lines, cur = [], ""
    for word in s.split():
        t = f"{cur} {word}".strip()
        if cur and tw(key, t, size) > width:
            lines.append(cur)
            cur = word
        else:
            cur = t
    return lines + ([cur] if cur else [])


def glyphs(key, s, size, ls=0.0):
    """Outline a string as one SVG path, baseline at y=0. Returns (d, width)."""
    tt, cmap, hmtx, upm = _font(key)
    gs = tt.getGlyphSet()
    k, x, parts = size / upm, 0.0, []
    for c in s:
        g = cmap.get(ord(c))
        if g is None:
            x += size * 0.3 + ls
            continue
        pen = SVGPathPen(gs, ntos=num)
        gs[g].draw(TransformPen(pen, (k, 0, 0, -k, x, 0)))
        parts.append(pen.getCommands())
        x += hmtx[g][0] * k + ls
    return "".join(parts), max(x - ls, 0.0)


def font_face(key, chars) -> str:
    """Subset the font to the glyphs this SVG uses and inline it as WOFF2."""
    tt = TTFont(HERE / "fonts" / FONTS[key][0], recalcTimestamp=False)  # same input, same bytes
    opts = subset.Options()
    opts.layout_features = ["kern", "liga", "ccmp", "mark", "mkmk", "locl"]
    sub = subset.Subsetter(opts)
    sub.populate(text="".join(sorted(chars)))
    sub.subset(tt)
    tt.flavor = "woff2"
    buf = io.BytesIO()
    tt.save(buf)
    b64 = base64.b64encode(buf.getvalue()).decode()
    return f"@font-face{{font-family:'cp{key}';src:url(data:font/woff2;base64,{b64}) format('woff2')}}"


class Svg:
    def __init__(self, w, h, label):
        self.w, self.h, self.label = w, h, label
        self.defs: list[str] = []
        self.body: list[str] = []
        self.css: list[str] = []
        self.chars = defaultdict(set)
        self._n = 0

    def uid(self, p="i"):
        self._n += 1
        return f"{p}{self._n}"

    def __iadd__(self, el):
        self.body.append(el)
        return self

    def text(self, x, y, s, f="U", size=18, fill=TXT, anchor=None, ls=0, op=None, cls=None, style=None):
        self.chars[f].update(s)
        a = [f'x="{num(x)}"', f'y="{num(y)}"', f'class="f{f}{" " + cls if cls else ""}"',
             f'font-size="{num(size)}"', f'fill="{fill}"']
        if anchor:
            a.append(f'text-anchor="{anchor}"')
        if ls:
            a.append(f'letter-spacing="{num(ls)}"')
        if op is not None:
            a.append(f'opacity="{op}"')
        if style:
            a.append(f'style="{style}"')
        return f'<text {" ".join(a)}>{esc(s)}</text>'

    def save(self, name) -> int:
        faces = "".join(font_face(k, v) for k, v in sorted(self.chars.items()) if v)
        fams = "".join(f".f{k}{{font-family:'cp{k}',{FONTS[k][1]}}}" for k in sorted(self.chars))
        reduce = "@media (prefers-reduced-motion:reduce){*{animation:none!important}}"
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
               f'viewBox="0 0 {self.w} {self.h}" role="img" aria-label="{esc(self.label)}">'
               f"<title>{esc(self.label)}</title>"
               f"<style>{faces}{fams}{''.join(self.css)}{reduce}</style>"
               f"<defs>{''.join(self.defs)}</defs>{''.join(self.body)}</svg>\n")
        (OUT / name).write_text(svg, encoding="utf-8")
        return len(svg.encode())


# ── shared parts ────────────────────────────────────────────────────────────
def cut(x, y, w, h, c=16, tl=True, tr=False, br=True, bl=False) -> str:
    """Rectangle with chamfered corners, the signature panel shape."""
    p = [(x + c, y)] if tl else [(x, y)]
    p += [(x + w - c, y), (x + w, y + c)] if tr else [(x + w, y)]
    p += [(x + w, y + h - c), (x + w - c, y + h)] if br else [(x + w, y + h)]
    p += [(x + c, y + h), (x, y + h - c)] if bl else [(x, y + h)]
    if tl:
        p.append((x, y + c))
    return "M" + "L".join(f"{num(a)},{num(b)}" for a, b in p) + "Z"


def base_defs(s, scan=0.04):
    W, H = s.w, s.h
    s.defs.append(f'<pattern id="scan" width="4" height="4" patternUnits="userSpaceOnUse">'
                  f'<rect width="4" height="1.2" fill="#FFF" opacity="{scan}"/></pattern>')
    for fid, sd in (("glow", 2.2), ("glow2", 6)):
        # region in user space, generous enough to survive a translate() on the filtered element
        s.defs.append(f'<filter id="{fid}" filterUnits="userSpaceOnUse" x="-{W}" y="-{H}" width="{3 * W}" height="{3 * H}">'
                      f'<feGaussianBlur stdDeviation="{sd}" result="b"/>'
                      f'<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>')
    s.css.append(".bk1{animation:bk 1.1s steps(1) infinite}.bk2{animation:bk 1.9s steps(1) infinite .6s}"
                 "@keyframes bk{50%{opacity:.12}}")


def panel(s, x, y, w, h, c=18, edge=CYN, fill=BG1):
    d = cut(x, y, w, h, c)
    s += f'<path d="{d}" fill="{fill}"/><path d="{d}" fill="url(#scan)"/>'
    s += f'<path d="{d}" fill="none" stroke="{edge}" stroke-opacity=".38" stroke-width="1.5"/>'
    t = 30
    s += (f'<path d="M{num(x)},{num(y + c + t)}V{num(y + c)}L{num(x + c)},{num(y)}H{num(x + c + t)}'
          f'M{num(x + w)},{num(y + h - c - t)}V{num(y + h - c)}L{num(x + w - c)},{num(y + h)}H{num(x + w - c - t)}" '
          f'fill="none" stroke="{YEL}" stroke-width="3"/>')
    return d


def barcode(x, y, w, h, seed, color, op=1.0) -> str:
    r, cx, bars = random.Random(seed), float(x), []
    while True:
        bw = r.choice((1, 1, 1.5, 2, 3, 4))
        if cx + bw > x + w:
            break
        if r.random() < 0.62:
            bars.append(f'<rect x="{num(cx)}" y="{num(y)}" width="{bw}" height="{num(h)}"/>')
        cx += bw + r.choice((1, 1.5, 2))
    return f'<g fill="{color}" opacity="{op}">{"".join(bars)}</g>'


def stripes(x, y, w, h, color, step=24, bar=11) -> str:
    d, sx = [], x - h
    while sx < x + w:
        d.append(f"M{num(sx)},{num(y + h)}L{num(sx + h)},{num(y)}h{bar}L{num(sx + bar)},{num(y + h)}Z")
        sx += step
    return f'<path d="{"".join(d)}" fill="{color}"/>'


def star(cx, cy, r, color) -> str:
    pts = []
    for i in range(10):
        a = -math.pi / 2 + i * math.pi / 5
        rr = r if i % 2 == 0 else r * 0.45
        pts.append(f"{num(cx + rr * math.cos(a))},{num(cy + rr * math.sin(a))}")
    return f'<polygon points="{" ".join(pts)}" fill="{color}"/>'


def glitch(s, d, width, x, y, fill, *, cls, skew=0.0, split=3.0, slices=()) -> str:
    """Path text with an RGB split and a periodic horizontal tear (see glitch_css)."""
    pid = s.uid("t")
    s.defs.append(f'<path id="{pid}" d="{d}"/>')
    sk = f" skewX({skew})" if skew else ""
    out = [f'<g transform="translate({num(x)},{num(y)}){sk}">',
           f'<g transform="translate({num(split)},{num(split / 4)})"><use href="#{pid}" fill="{RED}" opacity=".8" class="{cls}r"/></g>',
           f'<g transform="translate({num(-split)},{num(-split / 4)})"><use href="#{pid}" fill="{CYN}" opacity=".8" class="{cls}c"/></g>',
           f'<use href="#{pid}" fill="{fill}" class="{cls}m"/>']
    for i, (y0, h0, col) in enumerate(slices):
        cid = s.uid("c")
        s.defs.append(f'<clipPath id="{cid}"><rect x="-40" y="{num(y0)}" width="{num(width + 80)}" height="{num(h0)}"/></clipPath>')
        out.append(f'<g clip-path="url(#{cid})"><use href="#{pid}" fill="{col}" class="{cls}s{i}"/></g>')
    out.append("</g>")
    return "".join(out)


def glitch_css(c, dur, delay=0.0) -> str:
    k = f"{dur}s steps(1,end) {delay}s infinite"
    return (
        f".{c}m{{animation:{c}m {k}}}.{c}c{{animation:{c}c {k}}}.{c}r{{animation:{c}r {k}}}"
        f".{c}s0,.{c}s1,.{c}s2{{opacity:0}}.{c}s0{{animation:{c}s0 {k}}}.{c}s1{{animation:{c}s1 {k}}}.{c}s2{{animation:{c}s2 {k}}}"
        f"@keyframes {c}m{{0%,82%,88%,100%{{transform:none}}83%{{transform:translate(-3px,0)}}85%{{transform:translate(4px,0)}}86.5%{{transform:translate(-1px,0)}}}}"
        f"@keyframes {c}c{{0%,82%,88%,100%{{transform:none}}83%{{transform:translate(-9px,1px)}}85%{{transform:translate(7px,-1px)}}86.5%{{transform:translate(-3px,0)}}}}"
        f"@keyframes {c}r{{0%,82%,88%,100%{{transform:none}}83%{{transform:translate(8px,-1px)}}85%{{transform:translate(-6px,1px)}}86.5%{{transform:translate(3px,0)}}}}"
        f"@keyframes {c}s0{{0%,82.5%,87.5%,100%{{opacity:0;transform:none}}83%{{opacity:1;transform:translate(-24px,0)}}84.5%{{opacity:1;transform:translate(18px,0)}}86%{{opacity:1;transform:translate(-6px,0)}}}}"
        f"@keyframes {c}s1{{0%,83.5%,88%,100%{{opacity:0;transform:none}}84%{{opacity:1;transform:translate(30px,0)}}86%{{opacity:1;transform:translate(-14px,0)}}}}"
        f"@keyframes {c}s2{{0%,40%,41.2%,82%,86%,100%{{opacity:0;transform:none}}40.4%{{opacity:1;transform:translate(14px,0)}}83%{{opacity:1;transform:translate(-12px,0)}}}}"
    )


def typing(s, x, y, phrases, size, color) -> str:
    """Type, hold and erase each phrase in turn (SMIL, so it also runs inside <img>)."""
    cw = tw("M", "M", size)
    ev, t = [], 0.0
    for i, p in enumerate(phrases):
        n = len(p)
        ev += [(t + k * 0.06, i, k) for k in range(n + 1)]
        t += n * 0.06 + 2.8
        ev += [(t + j * 0.022, i, n - j) for j in range(1, n + 1)]
        t += n * 0.022 + 0.6
    total = t

    def anim(attr, pts, start):
        seq = []
        for tt, v in [(0.0, start)] + pts + [(total, pts[-1][1] if pts else start)]:
            if seq and abs(seq[-1][0] - tt) < 1e-9:
                seq[-1] = (tt, v)
            else:
                seq.append((tt, v))
        kt = ";".join(f"{tt / total:.4f}" for tt, _ in seq)
        vals = ";".join(num(v) for _, v in seq)
        return (f'<animate attributeName="{attr}" dur="{total:.2f}s" repeatCount="indefinite" '
                f'calcMode="discrete" keyTimes="{kt}" values="{vals}"/>')

    out = []
    for i, p in enumerate(phrases):
        cid = s.uid("ty")
        pts = [(tt, k * cw) for tt, j, k in ev if j == i]
        s.defs.append(f'<clipPath id="{cid}"><rect x="{num(x)}" y="{num(y - size)}" width="0" '
                      f'height="{num(size * 1.5)}">{anim("width", pts, 0.0)}</rect></clipPath>')
        out.append(f'<g clip-path="url(#{cid})">{s.text(x, y, p, "M", size, color)}</g>')
    caret = [(tt, x + k * cw) for tt, _, k in ev]
    out.append(f'<rect x="{num(x)}" y="{num(y - size * 0.8)}" width="{num(cw * 0.6)}" height="{num(size * 0.95)}" '
               f'fill="{YEL}">{anim("x", caret, x)}<animate attributeName="opacity" values="1;0" dur="1s" '
               f'repeatCount="indefinite" calcMode="discrete"/></rect>')
    return "".join(out)


def marquee(s, x0, x1, y, text, size, color, speed=42.0) -> str:
    seg = f"{text} //"
    period = tw("B", seg, size, 2) + 34
    cid = s.uid("mq")
    s.defs.append(f'<clipPath id="{cid}"><rect x="{x0}" y="{y - size - 10}" width="{x1 - x0}" height="{size + 24}"/></clipPath>')
    items = "".join(s.text(x0 + i * period, y, seg, "B", size, color, ls=2) for i in range(int((x1 - x0) / period) + 2))
    s.css.append(f".mq{{animation:mq {period / speed:.2f}s linear infinite}}"
                 f"@keyframes mq{{to{{transform:translateX(-{num(period)}px)}}}}")
    return f'<g clip-path="url(#{cid})"><g class="mq">{items}</g></g>'


def sigil(seed, x, y, cell, color, accent) -> str:
    """Mirrored 7x7 identicon, one per project."""
    bits = "".join(f"{b:08b}" for b in hashlib.sha256(seed.encode()).digest())
    out = []
    for r in range(7):
        for c in range(4):
            i = r * 4 + c
            if bits[i] == "1" or (r == 3 and c == 3):
                col = accent if bits[100 + i] == bits[160 + i] == "1" else color
                for cc in {c, 6 - c}:
                    out.append(f'<rect x="{num(x + cc * cell)}" y="{num(y + r * cell)}" '
                               f'width="{num(cell - 1.5)}" height="{num(cell - 1.5)}" fill="{col}"/>')
    return "".join(out)


# ── data ────────────────────────────────────────────────────────────────────
QUERY = """
query($login: String!) {
  user(login: $login) {
    login databaseId createdAt avatarUrl(size: 320)
    followers { totalCount }
    pullRequests { totalCount }
    starredRepositories { totalCount }
    contributionsCollection {
      totalCommitContributions totalPullRequestContributions totalIssueContributions
      contributionCalendar { totalContributions weeks { contributionDays { date contributionCount weekday } } }
    }
    repositories(first: 100, ownerAffiliations: OWNER, privacy: PUBLIC, isFork: false,
                 orderBy: {field: PUSHED_AT, direction: DESC}) {
      totalCount
      nodes {
        name description url stargazerCount pushedAt
        primaryLanguage { name color }
        languages(first: 12, orderBy: {field: SIZE, direction: DESC}) { edges { size node { name color } } }
        defaultBranchRef { target { ... on Commit {
          history(first: 6) { nodes { abbreviatedOid messageHeadline committedDate author { user { login } } } }
        } } }
      }
    }
  }
}"""


def http(url, payload=None, token=None):
    headers = {"User-Agent": "cyberdeck-profile-renderer"}
    if token:
        headers["Authorization"] = f"bearer {token}"
    req = urllib.request.Request(url, data=payload, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read(), r.headers.get_content_type()


def fetch(login, token) -> dict:
    raw, _ = http("https://api.github.com/graphql",
                  json.dumps({"query": QUERY, "variables": {"login": login}}).encode(), token)
    res = json.loads(raw)
    if res.get("errors"):
        raise SystemExit(f"GraphQL error: {res['errors']}")
    u = res["data"]["user"]
    cc = u["contributionsCollection"]
    weeks = [[[x["date"], x["contributionCount"], x["weekday"]] for x in w["contributionDays"]]
             for w in cc["contributionCalendar"]["weeks"]]
    repos, commits = [], []
    authors = {a.lower() for a in CFG.get("commit_authors", [login])}
    for r in u["repositories"]["nodes"]:
        repos.append({
            "name": r["name"], "description": r["description"] or "", "url": r["url"],
            "stars": r["stargazerCount"], "pushed": r["pushedAt"],
            "lang": (r["primaryLanguage"] or {}).get("name") or "",
            "color": (r["primaryLanguage"] or {}).get("color") or DIM,
            "languages": [{"name": e["node"]["name"], "color": e["node"]["color"] or DIM, "size": e["size"]}
                          for e in r["languages"]["edges"]],
        })
        if r["name"].lower() == login.lower():
            continue  # the profile repo itself is not news
        target = (r.get("defaultBranchRef") or {}).get("target") or {}
        for c in (target.get("history") or {}).get("nodes") or []:
            who = ((c.get("author") or {}).get("user") or {}).get("login") or ""
            if who.lower() in authors:
                commits.append({"sha": c["abbreviatedOid"][:7], "repo": r["name"],
                                "msg": c["messageHeadline"], "date": c["committedDate"]})
    commits.sort(key=lambda c: c["date"], reverse=True)
    img, ctype = http(u["avatarUrl"])
    return {
        "login": u["login"], "id": u["databaseId"], "created": u["createdAt"],
        "followers": u["followers"]["totalCount"], "prs": u["pullRequests"]["totalCount"],
        "starred": u["starredRepositories"]["totalCount"],
        "total": cc["contributionCalendar"]["totalContributions"],
        "commits_1y": cc["totalCommitContributions"],
        "weeks": weeks, "repos": repos, "commits": commits[:6],
        "public_repos": u["repositories"]["totalCount"],
        "avatar": f"data:{ctype};base64,{base64.b64encode(img).decode()}",
        "synced": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),
    }


def days_of(d):
    return [x for w in d["weeks"] for x in w]


def streaks(days):
    best = run = 0
    for _, n, _ in days:
        run = run + 1 if n else 0
        best = max(best, run)
    seq = [n for _, n, _ in days]
    if seq and seq[-1] == 0:
        seq = seq[:-1]  # today may simply not have started yet
    cur = 0
    for n in reversed(seq):
        if not n:
            break
        cur += 1
    return cur, best


def lang_mix(d, top=7):
    """Language share with every public repo weighted equally, since raw bytes are dominated
    by a few huge files. Notebooks count as Python. Returns (rows, languages seen, repos scanned)."""
    share, color, scanned = defaultdict(float), {"Python": "#3572A5"}, 0
    for r in d["repos"]:
        size = sum(x["size"] for x in r["languages"])
        if not size or r["name"].lower() == d["login"].lower():
            continue
        scanned += 1
        for x in r["languages"]:
            name = "Python" if x["name"] == "Jupyter Notebook" else x["name"]
            share[name] += x["size"] / size
            color.setdefault(name, x["color"])
    total = sum(share.values()) or 1
    rows = sorted(share.items(), key=lambda kv: -kv[1])[:top]
    return [(n, v / total * 100, color[n]) for n, v in rows], len(share), scanned


# ── panels ──────────────────────────────────────────────────────────────────
def hero(d) -> Svg:
    W, H, G = 1200, 500, 460  # G: street level, the hazard band sits under it
    s = Svg(W, H, f"{CFG['alias']} — {CFG['name'].title()} · {CFG['tagline']}")
    base_defs(s, 0.05)
    rnd = random.Random(f"{d['login']}-skyline")
    frame = cut(1, 1, W - 2, H - 2, 30, tl=False, tr=True, br=False, bl=True)
    s.defs += [
        f'<clipPath id="fr"><path d="{frame}"/></clipPath>',
        '<linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#04030A"/>'
        '<stop offset=".5" stop-color="#120A24"/><stop offset=".82" stop-color="#2C0C30"/><stop offset="1" stop-color="#46102E"/></linearGradient>',
        f'<radialGradient id="hz" cx="820" cy="{G}" r="560" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="{MAG}" stop-opacity=".42"/>'
        f'<stop offset=".5" stop-color="{RED}" stop-opacity=".12"/><stop offset="1" stop-color="{RED}" stop-opacity="0"/></radialGradient>',
        f'<radialGradient id="hc" cx="1030" cy="125" r="250" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="{CYN}" stop-opacity=".25"/>'
        f'<stop offset="1" stop-color="{CYN}" stop-opacity="0"/></radialGradient>',
        '<linearGradient id="shade" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#04030A" stop-opacity=".96"/>'
        '<stop offset=".45" stop-color="#04030A" stop-opacity=".8"/><stop offset=".68" stop-color="#04030A" stop-opacity="0"/></linearGradient>',
        f'<linearGradient id="fog" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{MAG}" stop-opacity="0"/>'
        f'<stop offset="1" stop-color="{MAG}" stop-opacity=".26"/></linearGradient>',
        '<radialGradient id="vig" cx=".5" cy=".45" r=".75"><stop offset=".62" stop-color="#000" stop-opacity="0"/>'
        '<stop offset="1" stop-color="#000" stop-opacity=".5"/></radialGradient>',
    ]
    s.css.append(
        ".fl1{animation:fl 3.1s steps(1) infinite}.fl2{animation:fl 4.7s steps(1) infinite 1.3s}"
        ".fl3{animation:fl 6.3s steps(1) infinite 2.1s}"
        "@keyframes fl{0%,100%{opacity:.9}40%{opacity:.12}43%{opacity:.85}70%{opacity:.22}72%{opacity:.9}}"
        ".nf1{animation:nf 5s steps(1) infinite}.nf2{animation:nf 7s steps(1) infinite 2s}.nf3{animation:nf 9s steps(1) infinite 4s}"
        "@keyframes nf{0%,100%{opacity:1}8%{opacity:.3}9%{opacity:1}11%{opacity:.4}12%{opacity:1}63%{opacity:.55}64%{opacity:1}}"
        ".holo{animation:holo 4s steps(1) infinite}"
        "@keyframes holo{0%,100%{opacity:.95}20%{opacity:.7}21%{opacity:.95}55%{opacity:.55;transform:translateX(3px)}56%{opacity:.95;transform:none}}"
        ".r1{animation:rain .55s linear infinite}.r2{animation:rain .95s linear infinite}"
        "@keyframes rain{to{transform:translate(-104px,520px)}}"
        ".gb{opacity:0;animation:gb 6s steps(1) infinite}"
        "@keyframes gb{0%,83%,87%,100%{opacity:0;transform:none}83.5%{opacity:.75;transform:translateX(-40px)}85%{opacity:.45;transform:translateX(60px)}}"
    )

    def lit(x, y, w, h, dens, cols, weights, op=(0.3, 0.95), size=(3, 5), step=(9, 12), flick=0.05):
        out = []
        nc, nr = int((w - 10) // step[0]), int((h - 16) // step[1])
        if nc <= 0 or nr <= 0:
            return out
        ox = x + (w - (nc - 1) * step[0] - size[0]) / 2
        for r_ in range(nr):
            for c_ in range(nc):
                if rnd.random() < dens:
                    col = rnd.choices(cols, weights)[0]
                    fl = f' class="fl{rnd.randint(1, 3)}"' if rnd.random() < flick else ""
                    out.append(f'<rect x="{num(ox + c_ * step[0])}" y="{y + 12 + r_ * step[1]}" width="{size[0]}" '
                               f'height="{size[1]}" fill="{col}" opacity="{rnd.uniform(*op):.2f}"{fl}/>')
        return out

    city = [f'<rect width="{W}" height="{H}" fill="url(#sky)"/><rect width="{W}" height="{H}" fill="url(#hz)"/>'
            f'<rect width="{W}" height="{H}" fill="url(#hc)"/>']
    x = -6  # far skyline
    while x < W:
        w, h = rnd.randint(26, 66), rnd.randint(170, 345)
        city.append(f'<rect x="{x}" y="{G - h}" width="{w}" height="{h}" fill="#1A1132"/>')
        city += lit(x, G - h, w, h, 0.10, ["#4D3B80", "#2F6E8F"], [3, 1], (0.35, 0.75), (2, 3), (7, 10), 0)
        if rnd.random() < 0.35:
            ax, ah = x + w // 2, rnd.randint(16, 44)
            city.append(f'<path d="M{ax},{G - h}v-{ah}" stroke="#2B1E4A" stroke-width="2"/>'
                        f'<circle cx="{ax}" cy="{G - h - ah}" r="2.4" fill="{RED}" class="bk{rnd.randint(1, 2)}"/>')
        x += w + rnd.randint(-10, 3)
    x = -10  # mid skyline
    while x < W:
        w, h = rnd.randint(50, 112), rnd.randint(80, 225)
        city.append(f'<rect x="{x}" y="{G - h}" width="{w}" height="{h}" fill="#0E0A1C"/>'
                    f'<path d="M{x},{G - h}h{w}" stroke="#2D1F50" stroke-width="1.5"/>')
        city += lit(x, G - h, w, h, 0.26, [CYN, YEL, MAG, "#FFFFFF"], [4, 4, 2, 1])
        x += w + rnd.randint(4, 24)

    def block(x, w, h):
        city.append(f'<rect x="{x}" y="{G - h}" width="{w}" height="{h}" fill="#0B0816"/>'
                    f'<path d="M{x},{G - h}h{w}" stroke="#2D1F50" stroke-width="1.5"/>')
        city.extend(lit(x, G - h, w, h, 0.22, [CYN, YEL, MAG], [3, 3, 1]))

    neon = CFG["neon"]
    block(782, 84, 212)
    city.append(f'<g class="nf2" filter="url(#glow)"><rect x="788" y="{G - 186}" width="72" height="28" rx="2" '
                f'fill="#1A1600" stroke="{YEL}" stroke-width="2"/>{s.text(824, G - 166, neon["small"], "B", 16, YEL, anchor="middle")}</g>')
    block(872, 82, 296)
    vx, vy, letters = 896, G - 272, neon["vertical"]
    glyph_col = "".join(s.text(vx + 17, vy + 30 + i * 25, ch, "B", 21, MAG, anchor="middle") for i, ch in enumerate(letters))
    city.append(f'<g class="nf1" filter="url(#glow)"><rect x="{vx}" y="{vy}" width="34" height="{len(letters) * 25 + 14}" '
                f'rx="3" fill="#16041A" stroke="{MAG}" stroke-width="2"/>{glyph_col}</g>')
    block(1000, 130, 218)
    city.append(f'<g class="nf3" filter="url(#glow)"><rect x="1015" y="{G - 200}" width="100" height="40" rx="3" '
                f'fill="#03151A" stroke="{CYN}" stroke-width="2"/>{s.text(1065, G - 172, neon["box"], "B", 23, CYN, anchor="middle")}</g>')
    city.append(f'<rect x="1134" y="{G - 410}" width="80" height="410" fill="#08060F"/>')
    city += lit(1134, G - 410, 66, 410, 0.16, [CYN, YEL], [1, 1], (0.2, 0.6), (3, 4), (10, 14), 0.03)
    hx, hy, hw, hh = 936, 70, 184, 112
    city.append(f'<path d="M1120,{hy + 30}H1134M1120,{hy + 82}H1134" stroke="#3A3058" stroke-width="3"/>')
    ad, aw = glyphs("D", "AI", 80)
    city.append(f'<g class="holo" filter="url(#glow)"><rect x="{hx}" y="{hy}" width="{hw}" height="{hh}" fill="{CYN}" '
                f'fill-opacity=".07" stroke="{CYN}" stroke-opacity=".75" stroke-width="1.5"/>'
                f'<rect x="{hx}" y="{hy}" width="{hw}" height="{hh}" fill="url(#scan)"/>'
                f'<path d="{ad}" transform="translate({num(hx + hw / 2 - aw / 2)},{hy + 76})" fill="{CYN}" fill-opacity=".9"/>'
                f'{s.text(hx + hw / 2, hy + hh - 12, neon["holo"], "B", 15, CYN, anchor="middle", ls=2)}</g>')
    city.append(f'<path d="M548,{G}V{G - 64}h64v-26h50V{G}Z" fill="#06050B"/>'
                f'<path d="M612,{G - 84}Q760,{G - 30} 872,{G - 214}" stroke="#06050B" stroke-width="2" fill="none"/>')
    city.append(f'<rect y="{G - 160}" width="{W}" height="160" fill="url(#fog)"/>')

    def rain(n, length, op, cls):
        P, lines = 520, []
        for _ in range(n):
            x0, y0, L = rnd.uniform(-60, W + 160), rnd.uniform(0, P), rnd.uniform(*length)
            lines.append(f"M{num(x0)},{num(y0)}l{num(-0.2 * L)},{num(L)}")
        dd = "".join(lines)
        return (f'<g class="{cls}" stroke="#BFF6FF" stroke-opacity="{op}" stroke-width="1"><path d="{dd}"/>'
                f'<path d="{dd}" transform="translate({num(0.2 * P)},-{P})"/></g>')

    s += '<g clip-path="url(#fr)">' + "".join(city) + rain(110, (10, 16), 0.13, "r2") + rain(70, (18, 30), 0.26, "r1")
    s += f'<rect width="{W}" height="{H}" fill="url(#shade)"/><rect width="{W}" height="{H}" fill="url(#vig)"/>'

    # identity block
    s += f'<rect x="52" y="54" width="9" height="9" fill="{YEL}"/>'
    s += s.text(70, 63, f"SYS://{d['login'].upper()}.PROFILE · NET.ID {d['id']} · EST.{d['created'][:4]}", "M", 15, DIM, ls=1)
    chip = "NEURAL LINK ESTABLISHED"
    s += (f'<path d="{cut(52, 80, 40 + tw("M", chip, 14, 1.5), 26, 7, tl=False, tr=True, br=False, bl=True)}" '
          f'fill="{CYN}" fill-opacity=".08" stroke="{CYN}" stroke-opacity=".6"/>')
    s += f'<circle cx="67" cy="93" r="4" fill="{CYN}" class="bk1"/>' + s.text(80, 98, chip, "M", 14, CYN, ls=1.5)
    size = 160
    _, w0 = glyphs("D", CFG["alias"], size, ls=1)
    size = min(size, size * 680 / w0)
    td, tw_ = glyphs("D", CFG["alias"], size, ls=1)
    s += glitch(s, td, tw_, 46, 264, YEL, cls="ht", skew=-9, split=4,
                slices=[(-0.68 * size, 0.15 * size, YEL), (-0.42 * size, 0.09 * size, CYN), (-0.2 * size, 0.11 * size, YEL)])
    s.css.append(glitch_css("ht", 6))
    sy, sh, sw = 288, 50, 724
    s += f'<path d="M50,{sy}H{50 + sw}l-12,{sh}H38Z" fill="{YEL}"/>'
    nx = 70
    s += s.text(nx, sy + 34, CFG["name"], "B", 26, INK, ls=1)
    nx += tw("B", CFG["name"], 26, 1) + 18
    s += f'<rect x="{num(nx)}" y="{sy + 12}" width="3" height="26" fill="{INK}"/>'
    nx += 19
    s += s.text(nx, sy + 32, CFG["tagline"], "S", 19, INK, ls=1)
    nx += tw("S", CFG["tagline"], 19, 1) + 24
    s += barcode(nx, sy + 11, 50 + sw - 30 - nx, 28, "slab", INK)
    s += s.text(54, 392, ">", "M", 20, YEL) + typing(s, 80, 392, CFG["typing"], 20, CYN)
    s += s.text(54, 434, "▼ SCROLL TO DECRYPT DOSSIER", "M", 13, DIM, ls=2, cls="bk2")

    # HUD
    s += s.text(1000, 42, f"SYNC {d['synced']}", "M", 13, DIM, ls=1, anchor="end")
    for i in range(5):
        hgt = 5 + i * 3
        s += f'<rect x="{1012 + i * 8}" y="{38 - hgt}" width="5" height="{hgt}" fill="{CYN if i < 4 else LINE}"/>'
    s += s.text(1058, 42, "LINK", "M", 13, CYN, ls=1)
    ticks = "".join(f"M1186,{y}h{-11 if (y - 80) % 50 == 0 else -5}" for y in range(80, 431, 10))
    s += f'<path d="M1186,80V430{ticks}" stroke="{CYN}" stroke-opacity=".45" stroke-width="1.2" fill="none"/>'
    s += (f'<rect x="0" y="176" width="{W}" height="3" fill="{CYN}" class="gb"/>'
          f'<rect x="0" y="238" width="{W}" height="2" fill="{RED}" class="gb" style="animation-delay:.1s"/>'
          f'<rect x="280" y="128" width="560" height="6" fill="{YEL}" class="gb" style="animation-delay:.05s"/>')

    # hazard band
    by = G + 2
    s += f'<rect x="0" y="{by - 3}" width="{W}" height="2" fill="{RED}"/><rect x="0" y="{by}" width="{W}" height="{H - by}" fill="{YEL}"/>'
    for cx0 in (0, 1030):
        cid = s.uid("bd")
        s.defs.append(f'<clipPath id="{cid}"><rect x="{cx0}" y="{by}" width="170" height="{H - by}"/></clipPath>')
        s += f'<g clip-path="url(#{cid})">{stripes(cx0, by, 170, H - by, INK)}</g>'
    s += marquee(s, 186, 1014, by + 26, CFG["marquee"], 17, INK)
    s += f'<rect width="{W}" height="{H}" fill="url(#scan)"/></g>'
    s += f'<path d="{frame}" fill="none" stroke="{CYN}" stroke-opacity=".55" stroke-width="2"/>'
    s += f'<path d="M2,66V2H66M1198,434V498H1134" fill="none" stroke="{YEL}" stroke-width="4"/>'
    return s


def dossier(d) -> Svg:
    W, H = 1200, 444
    s = Svg(W, H, f"Dossier — {CFG['alias']} ({CFG['name'].title()}). {CFG['mission']}")
    base_defs(s)
    panel(s, 1, 1, W - 2, H - 2)
    s += f'<path d="M19,1H300l-16,40H1V19Z" fill="{YEL}"/>' + s.text(34, 28, "01 // DOSSIER", "B", 19, INK, ls=3)
    s += f'<path d="M300,41H1199" stroke="{LINE}"/>'
    s += s.text(1170, 28, f"FILE {d['login'].upper()}.DAT · CLEARANCE PUBLIC", "M", 13, DIM, anchor="end", ls=1)

    # portrait with a scan sweep and an occasional chromatic split
    ax, ay, A = 36, 70, 228
    ad = cut(ax, ay, A, A, 16)
    s.defs += [
        f'<clipPath id="av"><path d="{ad}"/></clipPath>',
        f'<image id="avi" href="{d["avatar"]}" x="{ax}" y="{ay}" width="{A}" height="{A}" preserveAspectRatio="xMidYMid slice"/>',
        '<filter id="onlyR"><feColorMatrix values="1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 1 0"/></filter>',
        '<filter id="onlyGB"><feColorMatrix values="0 0 0 0 0 0 1 0 0 0 0 0 1 0 0 0 0 0 1 0"/></filter>',
        f'<linearGradient id="tint" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{CYN}" stop-opacity="0"/>'
        f'<stop offset="1" stop-color="{CYN}" stop-opacity=".3"/></linearGradient>',
        f'<linearGradient id="sweep" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{CYN}" stop-opacity="0"/>'
        f'<stop offset=".85" stop-color="{CYN}" stop-opacity=".35"/><stop offset="1" stop-color="#FFF" stop-opacity=".85"/></linearGradient>',
    ]
    s.css.append(".ag{opacity:0;animation:ag 5s steps(1) infinite}@keyframes ag{0%,88%,92%,100%{opacity:0}88.5%{opacity:.9}90%{opacity:.55}}"
                 f".sw{{animation:sw 3.4s linear infinite}}@keyframes sw{{to{{transform:translateY({A + 40}px)}}}}"
                 ".tl{opacity:0;animation:tl .01s steps(1) forwards}@keyframes tl{to{opacity:1}}")
    s += (f'<g clip-path="url(#av)"><rect x="{ax}" y="{ay}" width="{A}" height="{A}" fill="#0E1220"/><use href="#avi"/>'
          f'<g class="ag" style="mix-blend-mode:screen"><use href="#avi" filter="url(#onlyR)" transform="translate(7,0)"/>'
          f'<use href="#avi" filter="url(#onlyGB)" transform="translate(-7,0)"/></g>'
          f'<rect x="{ax}" y="{ay}" width="{A}" height="{A}" fill="url(#tint)"/><rect x="{ax}" y="{ay}" width="{A}" height="{A}" fill="url(#scan)"/>'
          f'<rect x="{ax}" y="{ay - 40}" width="{A}" height="40" fill="url(#sweep)" class="sw"/></g>')
    s += f'<path d="{ad}" fill="none" stroke="{CYN}" stroke-opacity=".7" stroke-width="1.5"/>'
    s += (f'<path d="M{ax - 6},{ay + 40}V{ay - 6}H{ax + 40}M{ax + A + 6},{ay + A - 40}V{ay + A + 6}H{ax + A - 40}" '
          f'fill="none" stroke="{YEL}" stroke-width="2.5"/>')
    lab = f"ID VERIFIED // {d['login'].upper()}"
    s += (f'<path d="{cut(ax, 314, A, 30, 8, tl=False, tr=True, br=False, bl=True)}" fill="{CYN}" fill-opacity=".08" '
          f'stroke="{CYN}" stroke-opacity=".6"/>' + s.text(ax + A / 2, 334, lab, "M", 13, CYN, anchor="middle", ls=1))
    s += barcode(ax, 356, A, 34, d["login"], TXT, 0.55)
    s += s.text(ax, 412, f"UID 0x{d['id']:08X}", "M", 13, DIM, ls=1)
    s += s.text(ax + A, 412, "SEC.01", "M", 13, DIM, anchor="end", ls=1)

    # fields
    since = d["created"][:10].replace("-", ".")
    rows = [("ALIAS", CFG["alias"]), ("NAME", CFG["name"]), ("CLASS", CFG["class"]),
            ("FOCUS", CFG["focus"]), ("ONLINE SINCE", since), ("STATUS", CFG["status"])]
    y = 100
    for key, val in rows:
        s += s.text(296, y, key, "M", 13, DIM, ls=1.5)
        if key == "STATUS":
            s += f'<circle cx="455" cy="{y - 6}" r="5" fill="{CYN}" class="bk1"/>'
            s += s.text(468, y, val, "B", fit("B", val, 19, 272, 1), CYN, ls=1)
        else:
            s += s.text(448, y, val, "B", fit("B", val, 19, 292, 1), TXT, ls=1)
        s += f'<path d="M296,{y + 13}H742" stroke="{LINE}" stroke-dasharray="2 4"/>'
        y += 39
    s += s.text(296, y + 6, "MISSION", "M", 13, YEL, ls=1.5)
    for i, ln in enumerate(wrap("U", CFG["mission"], 17, 444)[:3]):
        s += s.text(296, y + 32 + i * 24, ln, "U", 17, MID)

    # terminal: latest public commits
    tx, ty, tW, tH = 772, 70, 392, 342
    s += f'<path d="{cut(tx, ty, tW, tH, 12)}" fill="{BG0}" stroke="{CYN}" stroke-opacity=".35"/>'
    s += f'<path d="M{tx + 12},{ty}H{tx + tW}V{ty + 30}H{tx}V{ty + 12}Z" fill="#141726"/>'
    for i, col in enumerate((RED, YEL, CYN)):
        s += f'<rect x="{tx + 18 + i * 14}" y="{ty + 11}" width="8" height="8" fill="{col}"/>'
    s += s.text(tx + 70, ty + 20, "TERM-01 — git log --oneline", "M", 13, MID)
    ly = ty + 64
    for i, c in enumerate(d["commits"][:4]):
        date = c["date"][5:10].replace("-", ".")
        l1 = (s.text(tx + 18, ly, c["sha"], "M", 15, YEL)
              + s.text(tx + 18 + tw("M", c["sha"] + " ", 15), ly, clip("M", c["repo"], 15, tW - 140), "M", 15, CYN)
              + s.text(tx + tW - 18, ly, date, "M", 13, DIM, anchor="end"))
        l2 = s.text(tx + 18, ly + 22, clip("M", c["msg"], 15, tW - 36), "M", 15, TXT)
        s += f'<g class="tl" style="animation-delay:{0.5 + i * 0.4:.1f}s">{l1}{l2}</g>'
        ly += 60
    if not d["commits"]:
        s += s.text(tx + 18, ly, "no public commits in range", "M", 15, DIM)
        ly += 60
    s += s.text(tx + 18, ly, "$", "M", 15, YEL)
    s += f'<rect x="{tx + 34}" y="{ly - 13}" width="9" height="16" fill="{CYN}" class="bk1"/>'
    return s


def stats(d) -> Svg:
    W, H = 1200, 150
    days = days_of(d)
    _, best = streaks(days)
    cells = [("CONTRIBUTIONS", "LAST 365 DAYS", d["total"]), ("COMMITS", "LAST 365 DAYS", d["commits_1y"]),
             ("PULL REQUESTS", "ALL TIME", d["prs"]), ("PUBLIC REPOS", "OPEN SOURCE", d["public_repos"]),
             ("BEST STREAK", "DAYS IN A ROW", best)]
    s = Svg(W, H, "Stats: " + ", ".join(f"{v} {lab.lower()} ({sub.lower()})" for lab, sub, v in cells))
    base_defs(s)
    panel(s, 1, 1, W - 2, H - 2)
    cw = (W - 2) / 5
    weekly = [sum(n for _, n, _ in w) for w in d["weeks"]][-16:]
    for i, (lab, sub, val) in enumerate(cells):
        x = 1 + i * cw
        if i:
            s += (f'<path d="M{num(x)},26V124" stroke="{LINE}"/>'
                  f'<rect x="{num(x - 2)}" y="22" width="4" height="4" fill="{CYN}" opacity=".6"/>')
        s += s.text(x + 28, 38, f"0{i + 1}", "M", 13, YEL)
        s += s.text(x + cw - 22, 38, sub, "M", 12, DIM, anchor="end", ls=1)
        nd, nw = glyphs("D", f"{val:,}", 64)
        s += f'<path d="{nd}" transform="translate({num(x + 26)},104)" fill="{YEL}" filter="url(#glow)"/>'
        s += s.text(x + 28, 130, lab, "B", 15, TXT, ls=2.5)
        if i == 0 and any(weekly):
            x0, x1, y0, y1 = x + 26 + nw + 18, x + cw - 22, 64, 102
            top = max(weekly) or 1
            pts = [(x0 + k * (x1 - x0) / (len(weekly) - 1), y1 - n / top * (y1 - y0)) for k, n in enumerate(weekly)]
            line = " ".join(f"{num(a)},{num(b)}" for a, b in pts)
            s += (f'<polygon points="{num(x0)},{y1} {line} {num(x1)},{y1}" fill="{CYN}" fill-opacity=".12"/>'
                  f'<polyline points="{line}" fill="none" stroke="{CYN}" stroke-width="1.8" filter="url(#glow)"/>'
                  f'<path d="M{num(x0)},{y1}H{num(x1)}" stroke="{LINE}"/>')
    return s


def section(idx, title, sub, tag) -> Svg:
    W, H = 1200, 84
    s = Svg(W, H, f"{idx} // {title} {sub}")
    base_defs(s)
    bg = cut(1, 6, W - 2, H - 12, 14, tl=False, tr=True, br=False, bl=True)  # own backdrop: readable on light pages too
    s += f'<path d="{bg}" fill="{BG1}"/><path d="{bg}" fill="url(#scan)"/>'
    s += f'<path d="{bg}" fill="none" stroke="{CYN}" stroke-opacity=".32" stroke-width="1.5"/>'
    s += f'<path d="M1,6H114L100,78H15L1,64Z" fill="{YEL}"/>'
    nd, nw = glyphs("D", idx, 46)
    s += f'<path d="{nd}" transform="translate({num(52 - nw / 2)},58)" fill="{INK}"/>'
    td, tw_ = glyphs("B", title, 34, ls=5)
    s += glitch(s, td, tw_, 134, 55, TXT, cls="sh", split=2.5, slices=[(-25, 9, CYN)])
    s.css.append(glitch_css("sh", 7, delay=-float(int(idx)) * 1.7))
    sx = 134 + tw_ + 24
    s += s.text(sx, 54, sub, "M", 15, DIM)
    lx = sx + tw("M", sub, 15) + 24
    if lx < 1030:
        ticks = "".join(f"M{num(t)},42v5" for t in range(int(lx) + 12, 1040, 12))
        s += f'<path d="M{num(lx)},42H1046{ticks}" stroke="{CYN}" stroke-opacity=".45" fill="none"/>'
        s += f'<rect x="1040" y="38" width="8" height="8" fill="{YEL}"/>'
    s += barcode(1064, 18, 110, 30, title, TXT, 0.55)
    s += s.text(1174, 66, tag, "M", 12, DIM, anchor="end", ls=1)
    return s


def loadout(d) -> Svg:
    W = 1200
    langs, n_langs, scanned = lang_mix(d)
    gx0, gx1, y = 630, 1166, 104
    groups = []
    for grp in CFG["stack"]:
        col, pend, chips = NAMED[grp["color"]], grp.get("pending", False), []
        gy, x = y, gx0
        y += 14
        for item in grp["items"]:
            w = tw("S", item, 16, 0.5) + 36
            if x + w > gx1:
                x, y = gx0, y + 40
            chips.append((x, y, w, item))
            x += w + 10
        groups.append((gy, grp["id"], col, pend, chips))
        y += 62
    H = int(max(y - 22, 104 + len(langs) * 54 + 96) + 24)
    s = Svg(W, H, "Loadout: languages " + ", ".join(f"{n} {p:.0f}%" for n, p, _ in langs)
            + ". Tools: " + ", ".join(i for g in CFG["stack"] for i in g["items"]))
    base_defs(s)
    panel(s, 1, 1, W - 2, H - 2)
    s += f'<path d="M604,40V{H - 28}" stroke="{LINE}"/>'

    s += s.text(36, 62, "LANGUAGE MATRIX", "B", 18, YEL, ls=3)
    s += s.text(578, 62, "PUBLIC REPOS · EQUAL WEIGHT", "M", 12, DIM, anchor="end", ls=1)
    top = langs[0][1] if langs else 1
    y = 108
    for name, pct, color in langs:
        s += f'<rect x="36" y="{y - 12}" width="11" height="11" fill="{color}"/>'
        s += s.text(58, y, name, "S", 18, TXT, ls=0.5) + s.text(578, y, f"{pct:.1f}%", "M", 15, YEL, anchor="end")
        segs, x0, span = 42, 36, 542
        sw = span / segs
        on = max(1, round(pct / top * segs))
        bar = "".join(f'<rect x="{num(x0 + k * sw)}" y="{y + 10}" width="{num(sw - 2.5)}" height="10" '
                      f'fill="{(YEL if k == on - 1 else CYN) if k < on else LINE}"/>' for k in range(segs))
        s += f"<g>{bar}</g>"
        y += 54

    # diagnostics strip pinned to the bottom of the left column
    tools = sum(len(g["items"]) for g in CFG["stack"] if not g.get("pending"))
    queued = sum(len(g["items"]) for g in CFG["stack"] if g.get("pending"))
    dy = H - 92
    s += f'<path d="M36,{dy}H578" stroke="{LINE}" stroke-dasharray="2 4"/>'
    for k, (lab, val) in enumerate((("REPOS SCANNED", scanned), ("LANGUAGES", n_langs),
                                    ("IMPLANTS ONLINE", tools), ("PENDING", queued))):
        x = 36 + k * 138
        s += s.text(x, dy + 26, lab, "M", 11, DIM, ls=1.5)
        vd, _ = glyphs("D", f"{val:02d}", 38)
        s += f'<path d="{vd}" transform="translate({x},{dy + 64})" fill="{YEL if k < 3 else DIM}"/>'

    s += s.text(gx0, 62, "INSTALLED CYBERWARE", "B", 18, YEL, ls=3)
    s += s.text(gx1, 62, "STATUS: ONLINE", "M", 12, DIM, anchor="end", ls=1)
    for gy, gid, col, pend, chips in groups:
        s += s.text(gx0, gy, gid, "M", 12, col if not pend else DIM, ls=2)
        for x, cy, w, item in chips:
            d_ = cut(x, cy, w, 30, 8, tl=False, tr=True, br=False, bl=False)
            if pend:
                s += f'<path d="{d_}" fill="none" stroke="{DIM}" stroke-dasharray="4 3"/>'
                s += f'<rect x="{num(x + 11)}" y="{cy + 12}" width="6" height="6" fill="none" stroke="{DIM}"/>'
                s += s.text(x + 25, cy + 20, item, "S", 16, DIM, ls=0.5)
            else:
                s += f'<path d="{d_}" fill="{col}" fill-opacity=".07" stroke="{col}" stroke-opacity=".75" stroke-width="1.3"/>'
                s += f'<rect x="{num(x + 11)}" y="{cy + 12}" width="6" height="6" fill="{col}"/>'
                s += s.text(x + 25, cy + 20, item, "S", 16, TXT, ls=0.5)
    return s


def card(d, i, p) -> Svg:
    W, H = 600, 290
    repo = next((r for r in d["repos"] if r["name"] == p["repo"]), {})
    accent = (CYN, YEL, MAG, RED)[i % 4]
    s = Svg(W, H, f"{p['title']} — {p['blurb']}")
    base_defs(s)
    panel(s, 1, 1, W - 2, H - 2, edge=accent)
    s += f'<path d="M19,1H124l-12,28H1V19Z" fill="{YEL}"/>' + s.text(24, 21, f"GIG/0{i + 1}", "B", 15, INK, ls=2)
    if repo.get("pushed"):
        s += s.text(134, 21, f"UPD {repo['pushed'][:10]}", "M", 13, DIM, ls=1)
    stars = str(repo.get("stars", 0))
    s += s.text(574, 22, stars, "M", 15, YEL, anchor="end")
    s += star(574 - tw("M", stars, 15) - 12, 17, 7, YEL)

    s += f'<path d="{cut(24, 50, 86, 86, 10)}" fill="{accent}" fill-opacity=".05" stroke="{accent}" stroke-opacity=".6"/>'
    s += f'<g filter="url(#glow)">{sigil(p["repo"], 33, 59, 10, accent, YEL if accent != YEL else CYN)}</g>'
    s += s.text(128, 84, p["title"], "B", fit("B", p["title"], 26, 446, 1.5), TXT, ls=1.5)
    s += s.text(128, 110, clip("M", f"{d['login']}/{p['repo']}", 13, 446), "M", 13, DIM)
    s += f'<path d="M128,124H576" stroke="{LINE}"/><path d="M128,124h64" stroke="{accent}" stroke-width="2"/>'
    for k, ln in enumerate(wrap("U", p["blurb"], 17, 526)[:4]):
        s += s.text(26, 166 + k * 24, ln, "U", 17, MID)

    fy, x = 268, 26
    lang = repo.get("lang", "").replace("Jupyter Notebook", "Jupyter")
    if lang:
        s += f'<circle cx="{x + 5}" cy="{fy - 5}" r="5" fill="{repo["color"]}"/>'
        s += s.text(x + 16, fy, lang, "M", 13, TXT)
        x += 16 + tw("M", lang, 13) + 18
    for tag in p.get("tags", []):
        w = tw("M", tag, 11, 1) + 16
        s += f'<rect x="{num(x)}" y="{fy - 15}" width="{num(w)}" height="21" fill="none" stroke="{accent}" stroke-opacity=".5"/>'
        s += s.text(x + 8, fy - 1, tag, "M", 11, MID, ls=1)
        x += w + 8
    s += s.text(574, fy, "ACCESS ›", "M", 13, accent, anchor="end", ls=1)
    return s


def activity(d) -> Svg:
    W, H = 1200, 360
    days = days_of(d)
    cur, best = streaks(days)
    active = sum(1 for _, n, _ in days if n)
    s = Svg(W, H, f"Contribution activity: {d['total']} contributions in the last year, {active} active days, "
                  f"current streak {cur} days, best streak {best} days.")
    base_defs(s)
    panel(s, 1, 1, W - 2, H - 2)
    s += s.text(36, 52, "NET ACTIVITY", "B", 18, YEL, ls=3)
    s += s.text(36 + tw("B", "NET ACTIVITY", 18, 3) + 18, 52, f"// LAST 365 DAYS · {d['total']} CONTRIBUTIONS",
                "M", 13, DIM, ls=1)
    shades = ["#151826", "#0B4F5C", "#00A3B5", CYN, YEL]
    lx = 900
    s += s.text(lx - 78, 52, "LESS", "M", 12, DIM, ls=1)
    for k, c in enumerate(shades):
        s += f'<rect x="{lx - 38 + k * 16}" y="41" width="12" height="12" fill="{c}"/>'
    s += s.text(lx + 46, 52, "MORE", "M", 12, DIM, ls=1)

    nz = sorted(n for _, n, _ in days if n)
    q = [nz[min(len(nz) - 1, int(len(nz) * f))] for f in (0.25, 0.5, 0.75)] if nz else [1, 2, 3]
    x0, y0, step, cs = 72, 96, 16, 13
    cells, glow_cells = [], []
    s.css.append(".scan{animation:scan 6s linear infinite}"
                 f"@keyframes scan{{from{{transform:translateX(0)}}to{{transform:translateX({53 * step + 90}px)}}}}")
    marks = []  # month labels: first column whose week starts in a new month, kept 3+ columns apart
    for c, week in enumerate(d["weeks"]):
        if not marks or week[0][0][5:7] != d["weeks"][marks[-1]][0][0][5:7]:
            if marks and c - marks[-1] < 3:
                marks.pop()
            marks.append(c)
    for c in marks:
        if c < len(d["weeks"]) - 2:
            s += s.text(x0 + c * step, y0 - 10, dt.date.fromisoformat(d["weeks"][c][0][0]).strftime("%b").upper(), "M", 12, DIM)
    for c, week in enumerate(d["weeks"]):
        for _, n, wd in week:
            lvl = 0 if not n else 1 + sum(n > t for t in q)
            rect = f'<rect x="{x0 + c * step}" y="{y0 + wd * step}" width="{cs}" height="{cs}" rx="1.5" fill="{shades[lvl]}"/>'
            (glow_cells if lvl else cells).append(rect)
    s += "".join(cells) + f'<g filter="url(#glow)">{"".join(glow_cells)}</g>'
    for wd, name in ((1, "MON"), (3, "WED"), (5, "FRI")):
        s += s.text(x0 - 12, y0 + wd * step + 11, name, "M", 11, DIM, anchor="end")
    lastc, (_, _, lwd) = len(d["weeks"]) - 1, d["weeks"][-1][-1]
    s += (f'<rect x="{x0 + lastc * step - 1.5}" y="{y0 + lwd * step - 1.5}" width="{cs + 3}" height="{cs + 3}" '
          f'fill="none" stroke="{YEL}" stroke-width="1.5" class="bk1"/>')
    gw = len(d["weeks"]) * step
    cid = s.uid("hm")
    s.defs.append(f'<clipPath id="{cid}"><rect x="{x0}" y="{y0}" width="{gw}" height="{7 * step}"/></clipPath>'
                  f'<linearGradient id="sg" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="{CYN}" stop-opacity="0"/>'
                  f'<stop offset=".8" stop-color="{CYN}" stop-opacity=".28"/><stop offset="1" stop-color="#FFF" stop-opacity=".7"/></linearGradient>')
    s += (f'<g clip-path="url(#{cid})"><rect x="{x0 - 90}" y="{y0}" width="90" height="{7 * step}" '
          f'fill="url(#sg)" class="scan"/></g>')

    # weekly signal trace
    weekly = [sum(n for _, n, _ in w) for w in d["weeks"]]
    top = max(weekly) or 1
    sy0, sy1 = 236, 306
    pts = [(x0 + c * step + cs / 2, sy1 - n / top * (sy1 - sy0)) for c, n in enumerate(weekly)]
    line = " ".join(f"{num(a)},{num(b)}" for a, b in pts)
    s += s.text(x0, sy0 - 12, "SIGNAL // WEEKLY", "M", 12, DIM, ls=1.5)
    s += s.text(x0 + gw - 3, sy0 - 12, f"PEAK {top}/WK", "M", 12, DIM, anchor="end", ls=1)
    s += (f'<path d="M{x0},{sy1}H{x0 + gw - 3}" stroke="{LINE}"/>'
          f'<polygon points="{num(pts[0][0])},{sy1} {line} {num(pts[-1][0])},{sy1}" fill="{CYN}" fill-opacity=".1"/>'
          f'<polyline points="{line}" fill="none" stroke="{CYN}" stroke-width="1.8" stroke-linejoin="round" filter="url(#glow)"/>')

    s += f'<path d="M934,80V318" stroke="{LINE}"/>'
    for k, (lab, val, unit) in enumerate((("TOTAL · 1Y", d["total"], ""), ("ACTIVE DAYS", active, ""),
                                          ("CURRENT STREAK", cur, "DAY" if cur == 1 else "DAYS"),
                                          ("BEST STREAK", best, "DAY" if best == 1 else "DAYS"))):
        yy = 92 + k * 62
        s += s.text(958, yy, lab, "M", 12, DIM, ls=1.5)
        vd, vw = glyphs("D", str(val), 44)
        s += f'<path d="{vd}" transform="translate(958,{yy + 44})" fill="{YEL}"/>'
        if unit:
            s += s.text(958 + vw + 8, yy + 44, unit, "M", 12, MID, ls=1)
    return s


def footer(d) -> Svg:
    W, H = 1200, 160
    s = Svg(W, H, "End of transmission.")
    base_defs(s)
    frame = cut(1, 1, W - 2, H - 2, 18, tl=False, tr=True, br=False, bl=True)
    s.defs.append(f'<clipPath id="ff"><path d="{frame}"/></clipPath>')
    s += f'<g clip-path="url(#ff)"><path d="{frame}" fill="{BG1}"/><path d="{frame}" fill="url(#scan)"/>'
    s += f'<rect width="{W}" height="16" fill="{BG0}"/>{stripes(0, 0, W, 16, YEL, 22, 10)}<rect y="16" width="{W}" height="2" fill="{RED}"/></g>'
    s += f'<path d="{frame}" fill="none" stroke="{CYN}" stroke-opacity=".38" stroke-width="1.5"/>'
    td, tw_ = glyphs("D", "END OF TRANSMISSION", 58, ls=2)
    s += glitch(s, td, tw_, (W - tw_) / 2, 96, TXT, cls="ft", split=3, slices=[(-38, 10, YEL), (-20, 6, CYN)])
    s.css.append(glitch_css("ft", 6, 2.0))
    s += s.text(W / 2, 128, "connection closed · panels re-render once a day from GitHub data · xin chào & thanks for jacking in",
                "M", 13, DIM, anchor="middle")
    s += barcode(40, 52, 130, 40, "eof-l", TXT, 0.45) + s.text(40, 112, d["login"].upper(), "M", 12, DIM, ls=2)
    s += barcode(1030, 52, 130, 40, "eof-r", TXT, 0.45) + s.text(1160, 112, "EOF // 0x00", "M", 12, DIM, anchor="end", ls=2)
    return s


ICONS = {  # drawn in ink on the yellow tab, centred near (31, 38)
    "repos": f'<g fill="{INK}"><path d="M19,25h28l-4,7H15Z"/><path d="M19,35h28l-4,7H15Z" opacity=".72"/>'
             f'<path d="M19,45h28l-4,7H15Z" opacity=".45"/></g>',
    "stars": star(31, 39, 15, INK),
    "build": f'<path d="M22,29l-9,9.5l9,9.5M40,29l9,9.5l-9,9.5M34,25l-6,27" fill="none" stroke="{INK}" '
             f'stroke-width="3.5" stroke-linecap="square"/>',
}


def button(label, sub, accent, icon, delay=0.0) -> Svg:
    """A link button for the README nav row: each one is its own <img> inside an <a>."""
    W, H = 380, 76
    s = Svg(W, H, f"{label} — {sub}")
    base_defs(s)
    shape = cut(1, 1, W - 2, H - 2, 14, tl=False, tr=True, br=False, bl=True)
    s.defs.append(f'<clipPath id="bt"><path d="{shape}"/></clipPath>'
                  '<linearGradient id="shine" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#FFF" stop-opacity="0"/>'
                  '<stop offset=".5" stop-color="#FFF" stop-opacity=".2"/><stop offset="1" stop-color="#FFF" stop-opacity="0"/></linearGradient>')
    s.css.append(f".shn{{animation:shn 5s ease-in-out {delay}s infinite}}"
                 "@keyframes shn{0%,72%{transform:translateX(0)}100%{transform:translateX(620px)}}"
                 ".cv{animation:cv 1.2s steps(1) infinite}@keyframes cv{0%{opacity:1}34%{opacity:.22}}")
    s += (f'<g clip-path="url(#bt)"><path d="{shape}" fill="{BG1}"/><path d="{shape}" fill="{accent}" fill-opacity=".07"/>'
          f'<path d="{shape}" fill="url(#scan)"/><path d="M1,1H72L60,75H15L1,61Z" fill="{YEL}"/>{ICONS[icon]}'
          f'<g transform="skewX(-20)"><rect x="-150" y="0" width="90" height="{H}" fill="url(#shine)" class="shn"/></g></g>')
    s += f'<path d="{shape}" fill="none" stroke="{accent}" stroke-opacity=".85" stroke-width="1.5"/>'
    s += s.text(88, 38, label, "B", fit("B", label, 22, 220, 3), TXT, ls=3)
    s += f'<rect x="88" y="49" width="6" height="6" fill="{accent}" class="bk1"/>'
    s += s.text(100, 56, sub, "M", fit("M", sub, 12, 206, 1.5), MID, ls=1.5)
    for k in range(3):
        s += (f'<path d="M{322 + k * 14},29l8,9.5l-8,9.5" fill="none" stroke="{accent}" stroke-width="2.5" '
              f'class="cv" style="animation-delay:{k * 0.2:.1f}s"/>')
    s += f'<rect x="{W - 42}" y="{H - 6}" width="26" height="3" fill="{YEL}"/>'
    return s


def readme(d) -> str:
    login = CFG["login"]
    gh = f"https://github.com/{login}"
    cards = [f'<a href="{gh}/{p["repo"]}"><img src="assets/gig-{i + 1}.svg" width="49%" '
             f'alt="{esc(p["title"])}: {esc(p["blurb"])}"/></a>' for i, p in enumerate(CFG["projects"])]
    rows = "\n".join(f'<p align="center">\n  {chr(10).join("  " + c for c in cards[k:k + 2]).strip()}\n</p>\n'
                     for k in range(0, len(cards), 2))
    tools = ", ".join(i for g in CFG["stack"] if not g.get("pending") for i in g["items"])
    return f"""<!--
  CYBERDECK PROFILE — generated by scripts/build.py. Edit scripts/profile.json, not this file.
  The panels in /assets are re-rendered once a day from public GitHub data (.github/workflows/refresh.yml).
-->

<p align="center">
  <img src="assets/hero.svg" width="100%" alt="{esc(CFG['alias'])} — {esc(CFG['name'].title())} · {esc(CFG['tagline'])}"/>
</p>

<p align="center">
  <a href="{gh}?tab=repositories"><img src="assets/btn-repos.svg" width="32%" alt="Repositories"/></a>
  <a href="{gh}?tab=stars"><img src="assets/btn-stars.svg" width="32%" alt="Stars"/></a>
  <a href="{gh}/{login}/blob/main/scripts/build.py"><img src="assets/btn-build.svg" width="32%" alt="Schematics: how this page is built"/></a>
</p>

<p align="center">
  <img src="assets/dossier.svg" width="100%" alt="Dossier: {esc(CFG['name'].title())} ({esc(CFG['alias'])}), {esc(CFG['class'])}. {esc(CFG['mission'])}"/>
</p>

<p align="center">
  <img src="assets/stats.svg" width="100%" alt="GitHub stats: contributions, commits, pull requests, public repos and best streak"/>
</p>

<p align="center">
  <img src="assets/sec-loadout.svg" width="100%" alt="02 // Loadout"/>
</p>

<p align="center">
  <img src="assets/loadout.svg" width="100%" alt="Languages and tools: {esc(tools)}"/>
</p>

<p align="center">
  <img src="assets/sec-gigs.svg" width="100%" alt="03 // Gigs: featured projects"/>
</p>

{rows}
<p align="center">
  <img src="assets/sec-activity.svg" width="100%" alt="04 // Net activity"/>
</p>

<p align="center">
  <img src="assets/activity.svg" width="100%" alt="Contribution heatmap for the last 365 days with streaks"/>
</p>

<p align="center">
  <img src="assets/footer.svg" width="100%" alt="End of transmission"/>
</p>
"""


def main():
    ap = argparse.ArgumentParser(description="Render the cyberpunk profile panels.")
    ap.add_argument("--data", help="render from a saved snapshot instead of calling the API")
    ap.add_argument("--save", help="write the fetched snapshot to this path")
    a = ap.parse_args()
    if a.data:
        d = json.loads(Path(a.data).read_text(encoding="utf-8"))
    else:
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if not token:
            raise SystemExit("Set GITHUB_TOKEN (in Actions it is provided; locally use `gh auth token`).")
        d = fetch(CFG["login"], token)
        if a.save:
            Path(a.save).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    OUT.mkdir(exist_ok=True)
    starred = d.get("starred")
    panels = {"hero.svg": hero(d),
              "btn-repos.svg": button("REPOSITORIES", f"{d['public_repos']} PUBLIC REPOS", CYN, "repos"),
              "btn-stars.svg": button("STARS", f"{starred} STARRED REPOS" if starred is not None else "REPOS I STARRED",
                                      YEL, "stars", 0.3),
              "btn-build.svg": button("SCHEMATICS", "HOW THIS PAGE IS BUILT", MAG, "build", 0.6),
              "dossier.svg": dossier(d), "stats.svg": stats(d),
              "sec-loadout.svg": section("02", "LOADOUT", "// languages · tools · cyberware", "SEC.02"),
              "loadout.svg": loadout(d),
              "sec-gigs.svg": section("03", "GIGS", "// featured projects", "SEC.03"),
              "sec-activity.svg": section("04", "NET ACTIVITY", "// the last 365 days", "SEC.04"),
              "activity.svg": activity(d), "footer.svg": footer(d)}
    for i, p in enumerate(CFG["projects"]):
        panels[f"gig-{i + 1}.svg"] = card(d, i, p)
    for name, svg in panels.items():
        print(f"  {name:18s} {svg.save(name) / 1024:7.1f} KB")
    (ROOT / "README.md").write_text(readme(d), encoding="utf-8")
    print("  README.md written")


if __name__ == "__main__":
    main()
