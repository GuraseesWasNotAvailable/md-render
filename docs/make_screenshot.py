#!/usr/bin/env python3
"""Make docs/screenshot.svg, a picture of md-render showing docs/demo.md in a terminal.

    python3 -I docs/make_screenshot.py
    python3 -I docs/make_screenshot.py --png shot.png
    python3 -I docs/make_screenshot.py docs/demo.md -s Rollback --columns 80 --out /tmp/shot.svg

It runs md_render.py with colors on at a fixed width, reads the ANSI output and draws it as a
dark terminal window. Every character sits in its own cell at x = column * cell width, so box
drawing and tables line up in whatever monospace font the viewer has. Standard library only.

--png also draws the window on a backdrop at twice the SVG's size, for sharing. It needs macOS,
because it renders with Quick Look (qlmanage) and crops with sips. Then it rewrites the PNG as
plain RGB, which keeps every pixel and drops the metadata the two tools add. It leaves its work
folder, md-render-shot-*, in the system temp folder.
"""
from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RENDERER = os.path.join(ROOT, "md_render.py")
DEMO = os.path.join(ROOT, "docs", "demo.md")
OUT = os.path.join(ROOT, "docs", "screenshot.svg")

# Geometry in SVG units. The SVG is shown at SCALE times this size, so the text is 14 px.
FONT = 10
CW = 6  # cell width, 0.6 of the font size like most monospace fonts
LH = 12  # line height
BASE = 9.5  # baseline offset inside a line
SCALE = 1.4
PAD = 12  # left and right padding
BAR = 26  # title bar with the three window dots
GAP = 4  # between the title bar and the first line
BOTTOM = 14
FONT_FAMILY = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"

BG = "#1b1e24"
FG = "#d5d9e0"
BORDER = "#2e323b"
DOTS = ("#ff5f57", "#febc2e", "#28c840")
PALETTE = [
    "#282c34", "#ef7b7b", "#98c379", "#e5c07b", "#6cb0f0", "#c88ce8", "#56c2cc", "#c8ccd4",
    "#5c6370", "#ff9696", "#b4e08f", "#f2d58e", "#8cc4ff", "#dba6f5", "#78dbe2", "#eef0f4",
]
DIM = 0.58  # dim text keeps this share of its color, the rest is background
BACKDROP = ("#3b3366", "#1f5260")  # gradient behind the window in the PNG
MARGIN = 36  # backdrop on each side of the window in the PNG, in SVG units

# A style is (fg, bg, bold, dim, italic, underline, reverse, strike).
PLAIN = (None, None, False, False, False, False, False, False)

ESC_RE = re.compile(
    r"\x1b(?:\[([\x30-\x3f]*)[\x20-\x2f]*([\x40-\x7e])"  # CSI, which is SGR when the final byte is m
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC, such as OSC 8 links, dropped
    r"|[\x40-\x5f])")  # any other two byte escape


def xterm_color(n):
    if n < 16:
        return PALETTE[n]
    if n < 232:
        n -= 16
        steps = [0, 95, 135, 175, 215, 255]
        return "#%02x%02x%02x" % (steps[n // 36], steps[n // 6 % 6], steps[n % 6])
    v = 8 + 10 * (n - 232)
    return "#%02x%02x%02x" % (v, v, v)


def extended_color(nums):
    """The arguments after 38 or 48, either 5;N or 2;R;G;B. Returns (color, how many were used)."""
    if len(nums) >= 2 and nums[0] == 5:
        return xterm_color(max(0, min(255, nums[1]))), 2
    if len(nums) >= 4 and nums[0] == 2:
        return "#%02x%02x%02x" % tuple(max(0, min(255, v)) for v in nums[1:4]), 4
    return None, len(nums)


def apply_sgr(style, params):
    fg, bg, bold, dim, italic, under, rev, strike = style
    fields = params.split(";") if params else ["0"]
    i = 0
    while i < len(fields):
        sub = [int(x) if x.isdigit() else 0 for x in fields[i].split(":")]
        c = sub[0]
        if c == 0:
            fg, bg, bold, dim, italic, under, rev, strike = PLAIN
        elif c == 1:
            bold = True
        elif c == 2:
            dim = True
        elif c == 3:
            italic = True
        elif c == 4:
            under = not (len(sub) > 1 and sub[1] == 0)
        elif c == 7:
            rev = True
        elif c == 9:
            strike = True
        elif c == 22:
            bold = dim = False
        elif c == 23:
            italic = False
        elif c == 24:
            under = False
        elif c == 27:
            rev = False
        elif c == 29:
            strike = False
        elif 30 <= c <= 37:
            fg = PALETTE[c - 30]
        elif c == 39:
            fg = None
        elif 40 <= c <= 47:
            bg = PALETTE[c - 40]
        elif c == 49:
            bg = None
        elif 90 <= c <= 97:
            fg = PALETTE[c - 90 + 8]
        elif 100 <= c <= 107:
            bg = PALETTE[c - 100 + 8]
        elif c in (38, 48):
            if len(sub) > 1:  # the colon form, 38:5:N or 38:2::R:G:B
                rest = sub[1:]
                if rest[0] == 2 and len(rest) == 5:
                    rest = [2] + rest[2:]
                color, _ = extended_color(rest)
            else:
                nums = [int(x) if x.isdigit() else 0 for x in fields[i + 1:i + 5]]
                color, used = extended_color(nums)
                i += used
            if c == 38:
                fg = color
            else:
                bg = color
        i += 1
    return (fg, bg, bold, dim, italic, under, rev, strike)


def char_cells(ch):
    """Terminal cells for one character, with the same rules as md_render.py."""
    o = ord(ch)
    if o < 32 or 0x7F <= o < 0xA0:
        return 0
    if unicodedata.combining(ch) or o in (0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF) or 0xFE00 <= o <= 0xFE0F:
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F") or 0x1F300 <= o <= 0x1FAFF:
        return 2
    return 1


def parse(text):
    """ANSI text to rows of cells. A cell is [column, text, width, style]."""
    rows = []
    style = PLAIN
    for line in text.split("\n"):
        cells = []
        col = 0
        join = False

        def put(ch):
            nonlocal col, join
            o = ord(ch)
            if ch == "\t":
                for _ in range(8 - col % 8):
                    cells.append([col, " ", 1, style])
                    col += 1
                return
            if join or o == 0x200D or 0x1F3FB <= o <= 0x1F3FF or (o >= 0xA0 and char_cells(ch) == 0):
                join = o == 0x200D
                if cells:  # joiners, skin tones and combining marks stay with the character before them
                    if o == 0xFE0F and cells[-1][2] == 1:
                        cells[-1][2] = 2  # emoji presentation makes the character before it wide
                        col += 1
                    cells[-1][1] += ch
                return
            w = char_cells(ch)
            if w:  # other control characters take no room and are dropped
                cells.append([col, ch, w, style])
                col += w

        pos = 0
        for m in ESC_RE.finditer(line):
            for ch in line[pos:m.start()]:
                put(ch)
            pos = m.end()
            if m.group(2) == "m":
                style = apply_sgr(style, m.group(1))
        for ch in line[pos:]:
            put(ch)
        rows.append(cells)
    while rows and not rows[-1]:
        rows.pop()
    return rows


def fold(rows, cols):
    """Wrap rows wider than the terminal onto the next line, as a terminal does."""
    out = []
    for cells in rows:
        line = []
        base = 0
        for col, text, w, st in cells:
            if line and col - base + w > cols:
                out.append(line)
                line = []
                base = col
            line.append([col - base, text, w, st])
        out.append(line)
    return out


def mix(color, other, share):
    a = [int(color[k:k + 2], 16) for k in (1, 3, 5)]
    b = [int(other[k:k + 2], 16) for k in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x * share + y * (1 - share)) for x, y in zip(a, b))


def colors(style):
    """(text color, background color or None) as a terminal would show them."""
    fg, bg, bold, dim, italic, under, rev, strike = style
    fg = fg or FG
    if rev:
        fg, bg = (bg or BG), fg
    if dim:
        fg = mix(fg, bg or BG, DIM)
    return fg, bg


def num(v):
    s = ("%.2f" % v).rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def xml(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def spans(cells, key):
    """[value, first column, end column] for touching cells whose key(cell) is the same and not None."""
    out = []
    for c in cells:
        k = key(c)
        if k is None:
            continue
        if out and out[-1][0] == k and out[-1][2] == c[0]:
            out[-1][2] = c[0] + c[2]
        else:
            out.append([k, c[0], c[0] + c[2]])
    return out


def text_runs(cells):
    """Runs of glyphs that share a text style. Single spaces stay inside a run, so the text still
    reads right in a viewer that ignores per-character positions. A wider gap starts a new run,
    because some viewers collapse repeated spaces and would shift the positions after them."""
    runs = []
    cur = None
    gap = []
    for col, text, w, st in cells:
        if text == " ":
            gap.append(col)
            continue
        fg, _ = colors(st)
        simple = len(text) == 1 and ord(text) < 0x10000
        # Terminals draw box and block characters the same at any weight. Bold fonts often draw
        # them shorter, which leaves gaps in a bar that runs down several lines.
        bold = st[2] and not (simple and 0x2500 <= ord(text) <= 0x259F)
        key = (fg, bold, st[4])
        if cur and simple and cur["simple"] and cur["key"] == key and len(gap) <= 1:
            cur["chars"] += [(g, " ") for g in gap]
        else:  # emoji and combined characters get an element of their own so they shape normally
            cur = {"key": key, "simple": simple, "chars": []}
            runs.append(cur)
        cur["chars"].append((col, text))
        gap = []
    return runs


def draw_row(r, cells, top):
    y = top + r * LH
    out = []
    for bg, a, b in spans(cells, lambda c: colors(c[3])[1]):
        out.append('<rect x="%s" y="%s" width="%s" height="%s" fill="%s"/>' % (
            num(PAD + a * CW), num(y), num((b - a) * CW), num(LH), bg))
    base = num(y + BASE)
    for run in text_runs(cells):
        fg, bold, italic = run["key"]
        attrs = ""
        if fg != FG:
            attrs += ' fill="%s"' % fg
        if bold:
            attrs += ' font-weight="bold"'
        if italic:
            attrs += ' font-style="italic"'
        xs = " ".join(num(PAD + col * CW) for col, _ in run["chars"]) if run["simple"] else num(
            PAD + run["chars"][0][0] * CW)
        out.append('<text x="%s" y="%s"%s>%s</text>' % (xs, base, attrs, xml("".join(t for _, t in run["chars"]))))
    for flag, offset in ((5, 10.9), (7, 6.3)):  # underline, then strike through
        for fg, a, b in spans(cells, lambda c, f=flag: colors(c[3])[0] if c[3][f] else None):
            out.append('<rect x="%s" y="%s" width="%s" height="0.7" fill="%s"/>' % (
                num(PAD + a * CW), num(y + offset), num((b - a) * CW), fg))
    return out


def window(rows, cols):
    """The terminal window as SVG elements, with its width and height in SVG units."""
    width = 2 * PAD + cols * CW
    height = BAR + GAP + len(rows) * LH + BOTTOM
    out = ['<rect x="0.5" y="0.5" width="%d" height="%d" rx="8" fill="%s" stroke="%s"/>' % (
        width - 1, height - 1, BG, BORDER)]
    for k, color in enumerate(DOTS):
        out.append('<circle cx="%s" cy="%s" r="4.3" fill="%s"/>' % (num(PAD + 4.3 + k * 14), num(BAR / 2), color))
    out.append('<g font-family="%s" font-size="%d" fill="%s">' % (FONT_FAMILY, FONT, FG))
    for r, cells in enumerate(rows):
        out.extend(draw_row(r, cells, BAR + GAP))
    out.append("</g>")
    return width, height, out


def svg_doc(view_w, view_h, show_w, show_h, label, body):
    head = ('<svg xmlns="http://www.w3.org/2000/svg" width="%s" height="%s" viewBox="0 0 %s %s" '
            'role="img" aria-label="%s">' % (
                num(show_w), num(show_h), num(view_w), num(view_h), xml(label)))
    return "\n".join([head, "<title>%s</title>" % xml(label)] + body + ["</svg>"]) + "\n"


def build_svg(rows, cols, label):
    w, h, body = window(rows, cols)
    return svg_doc(w, h, w * SCALE, h * SCALE, label, body)


def build_backdrop_svg(rows, cols, label):
    """The window centred on a square gradient backdrop. Quick Look draws square SVGs whole."""
    w, h, body = window(rows, cols)
    side = max(w, h) + 2 * MARGIN
    x, y = (side - w) / 2, (side - h) / 2
    out = [
        '<defs><linearGradient id="bd" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="%s"/><stop offset="1" stop-color="%s"/></linearGradient>'
        '<filter id="sh" x="-20%%" y="-20%%" width="140%%" height="140%%"><feGaussianBlur stdDeviation="9"/>'
        '</filter></defs>' % BACKDROP,
        '<rect width="%s" height="%s" fill="url(#bd)"/>' % (num(side), num(side)),
        '<rect x="%s" y="%s" width="%d" height="%d" rx="8" fill="#000" opacity="0.45" filter="url(#sh)"/>' % (
            num(x), num(y + 7), w, h),
        '<g transform="translate(%s %s)">' % (num(x), num(y)),
    ] + body + ["</g>"]
    return svg_doc(side, side, side, side, label, out), w, h, side


def make_png(rows, cols, label, path):
    """Render the backdrop SVG with Quick Look at twice the SVG's scale, then crop the sides."""
    if not (shutil.which("qlmanage") and shutil.which("sips")):
        sys.exit("make_screenshot: --png needs macOS (qlmanage and sips)")
    doc, w, h, side = build_backdrop_svg(rows, cols, label)
    px = 2 * SCALE  # pixels per SVG unit
    size = round(side * px)
    crop_w, crop_h = round((w + 2 * MARGIN) * px), round((h + 2 * MARGIN) * px)
    work = tempfile.mkdtemp(prefix="md-render-shot-")  # left for the system to clear
    src = os.path.join(work, "backdrop.svg")
    with open(src, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(doc)
    subprocess.run(["qlmanage", "-t", "-s", str(size), "-o", work, src],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    thumb = src + ".png"
    if not os.path.exists(thumb):
        sys.exit("make_screenshot: Quick Look made no image from %s" % src)
    p = subprocess.run(["sips", "-c", str(crop_h), str(crop_w), thumb, "--out", os.path.abspath(path)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if p.returncode != 0:
        sys.exit("make_screenshot: sips could not crop %s: %s" % (thumb, p.stderr.decode("utf-8", "replace")))
    shrink_png(path)
    print("wrote %s, %d x %d pixels, %d bytes" % (path, crop_w, crop_h, os.path.getsize(path)))


def png_rows(path):
    """(width, height, bytes per pixel, rows) of an 8-bit RGB or RGBA PNG, with its filters
    undone, or None for any other kind of PNG."""
    with open(path, "rb") as fh:
        data = fh.read()
    pos, ihdr, idat = 8, None, []
    while pos + 8 <= len(data):
        n, = struct.unpack(">I", data[pos:pos + 4])
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            ihdr = body
        elif kind == b"IDAT":
            idat.append(body)
        pos += 12 + n
    if not ihdr:
        return None
    w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", ihdr)
    if depth != 8 or ctype not in (2, 6) or interlace:
        return None
    bpp = 4 if ctype == 6 else 3
    stride = w * bpp
    raw = zlib.decompress(b"".join(idat))
    rows, prev, p = [], bytearray(stride), 0
    for _ in range(h):
        f, line = raw[p], bytearray(raw[p + 1:p + 1 + stride])
        p += 1 + stride
        if f == 1:
            for x in range(bpp, stride):
                line[x] = (line[x] + line[x - bpp]) & 255
        elif f == 2:
            line = bytearray((a + b) & 255 for a, b in zip(line, prev))
        elif f == 3:
            for x in range(stride):
                line[x] = (line[x] + (((line[x - bpp] if x >= bpp else 0) + prev[x]) >> 1)) & 255
        elif f == 4:
            for x in range(stride):
                a = line[x - bpp] if x >= bpp else 0
                b = prev[x]
                c = prev[x - bpp] if x >= bpp else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(bytes(line))
        prev = line
    return w, h, bpp, rows


def shrink_png(path):
    """Rewrite the PNG as RGB (when it is opaque) in one zlib stream at level 9, with only the
    IHDR, sRGB, IDAT and IEND chunks. Quick Look draws in sRGB, so the colors stay the same."""
    got = png_rows(path)
    if not got:
        return
    w, h, bpp, rows = got
    opaque = bpp == 3 or all(r[3::4] == b"\xff" * w for r in rows)
    out = []
    for r in rows:
        if bpp == 4 and opaque:
            rgb = bytearray(3 * w)
            rgb[0::3], rgb[1::3], rgb[2::3] = r[0::4], r[1::4], r[2::4]
            r = bytes(rgb)
        out.append(b"\x00" + r)
    ctype = 2 if opaque else 6

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ctype, 0, 0, 0))
           + chunk(b"sRGB", b"\x00") + chunk(b"IDAT", zlib.compress(b"".join(out), 9)) + chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(png)


def render(path, columns, section):
    env = {k: v for k, v in os.environ.items()
           if k not in ("REX_BLOCK", "TMUX", "TMUX_PANE", "MD_WIDTH", "NO_COLOR", "LINES")}
    env["COLUMNS"] = str(columns)
    cmd = [sys.executable, "-I", "-X", "utf8", RENDERER, path, "--color=always", "-P"]
    if section:
        cmd += ["-s", section]
    p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, env=env, cwd=ROOT)
    if p.returncode != 0:
        sys.exit("make_screenshot: md_render.py failed: %s" % p.stderr.decode("utf-8", "replace").strip())
    return p.stdout.decode("utf-8", "replace")


def main():
    ap = argparse.ArgumentParser(description="Draw md-render's output as a terminal window in SVG.")
    ap.add_argument("file", nargs="?", default=DEMO, help="Markdown file to show (docs/demo.md)")
    ap.add_argument("-s", "--section", help="show only this section")
    ap.add_argument("--columns", type=int, default=90, help="terminal width in columns (90)")
    ap.add_argument("--out", default=OUT, help="where to write the SVG (docs/screenshot.svg)")
    ap.add_argument("--png", metavar="PATH", help="also write a PNG on a backdrop at 2x (macOS)")
    args = ap.parse_args()
    path = os.path.abspath(args.file)
    shown = os.path.relpath(path, ROOT) if path.startswith(ROOT + os.sep) else args.file
    command = "md-render " + shlex.quote(shown) + (" -s " + shlex.quote(args.section) if args.section else "")
    rows = fold(parse("\x1b[32m$\x1b[0m " + command + "\n" + render(path, args.columns, args.section)),
                args.columns)
    label = "md-render showing %s in a terminal" % os.path.basename(path)
    svg = build_svg(rows, args.columns, label)
    with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(svg)
    print("wrote %s, %d lines, %d bytes" % (args.out, len(rows), len(svg.encode("utf-8"))))
    if args.png:
        make_png(rows, args.columns, label, args.png)


if __name__ == "__main__":
    main()
