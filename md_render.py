#!/usr/bin/env python3
"""md-render: render Markdown in the terminal, the whole file or only the parts you ask for.

Examples:
  md-render notes.md                    the whole file, paged when it is long
  md-render notes.md --toc              outline with section numbers and line ranges
  md-render notes.md -s Results         a section by heading text, or by number: -s 2.1
  md-render notes.md -q "rate limit"    the sections that best match the words
  md-render notes.md -l 120-180         a line range, widened to whole tables and code blocks
  md-render "notes.md#Results" "plan.md:40-90"
                                        a part of each file
  md-render notes.md -s Results --pane  show it in a tmux or Rex pane beside this one (q closes it)
  cat notes.md | md-render -            read standard input
  md-render                             list the Markdown files here

Standard library only, Python 3.9 or newer. Pages with less when it is there.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import html as htmllib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import unicodedata

PROG = "md-render"
SCRIPT = os.path.realpath(__file__)


def cache_dir():
    """$XDG_CACHE_HOME/md-render when XDG_CACHE_HOME is an absolute path, else ~/.cache/md-render."""
    base = os.environ.get("XDG_CACHE_HOME", "")
    if not os.path.isabs(base):
        base = os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "md-render")


CACHE = cache_dir()
try:
    MAX_TEXT_WIDTH = max(40, int(os.environ.get("MD_WIDTH", "100")))
except ValueError:
    MAX_TEXT_WIDTH = 100

# ---------------------------------------------------------------- display width

_CW = {}


def char_width(ch):
    w = _CW.get(ch)
    if w is None:
        o = ord(ch)
        if o < 32 or 0x7F <= o < 0xA0:
            w = 0
        elif (unicodedata.combining(ch) or o in (0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF)
              or 0xFE00 <= o <= 0xFE0F):
            w = 0
        elif unicodedata.east_asian_width(ch) in ("W", "F") or 0x1F300 <= o <= 0x1FAFF:
            w = 2
        else:
            w = 1
        _CW[ch] = w
    return w


def text_width(s):
    if s.isascii():
        return len(s)
    w = 0
    prev = 0
    join = False
    for ch in s:
        o = ord(ch)
        if join:  # the character after a zero width joiner belongs to the same emoji
            join = False
            continue
        if o == 0x200D:
            join = True
            continue
        if o == 0xFE0F:  # emoji presentation turns the previous character wide
            if prev == 1:
                w += 1
                prev = 2
            continue
        if 0x1F3FB <= o <= 0x1F3FF:  # skin tone modifiers attach to the emoji before them
            continue
        prev = char_width(ch)
        w += prev
    return w


# ---------------------------------------------------------------- control characters
# A file can hold escape sequences that set the window title, write the clipboard or clear the
# screen. Wherever text from a file, a file name or another program reaches the terminal, each
# control character but tab and newline shows as a symbol instead. A byte of a file name or an
# argument that is not UTF-8, such as 0x9B, reaches Python as a lone surrogate, which shows as �
# too, the way such a byte in a file does.

CONTROL_RE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]")
SYMBOLS = {c: 0x2400 + c for c in range(0x20) if c not in (0x09, 0x0A)}  # the Unicode control pictures
SYMBOLS[0x7F] = 0x2421
SYMBOLS.update(dict.fromkeys(range(0x80, 0xA0), 0xFFFD))
SYMBOLS.update(dict.fromkeys(range(0xD800, 0xE000), 0xFFFD))


def visible(text):
    """text with each C0 control but tab and newline shown as its control picture (ESC as ␛,
    BEL as ␇), DEL as ␡ and each C1 control or lone surrogate as �. Every symbol is one column
    wide and means nothing in Markdown, unlike caret notation such as ^[, so text can be parsed
    after this."""
    return text.translate(SYMBOLS) if CONTROL_RE.search(text) else text


# A name, such as a file name or a --title, is shown on one line, so in it a tab and a newline show
# as ␉ and ␊ too. A newline in a file name cannot add a line to a folder listing, a pane label or
# the viewer's status bar.
NAME_RE = re.compile("[\x00-\x1f\x7f-\x9f\ud800-\udfff]")
NAME_SYMBOLS = dict(SYMBOLS)
NAME_SYMBOLS.update({0x09: 0x2409, 0x0A: 0x240A})


def visible_name(name):
    """name as visible() shows it, with a tab or a newline in it shown as ␉ or ␊ too."""
    return name.translate(NAME_SYMBOLS) if NAME_RE.search(name) else name


def warn(message):
    """Print a message on stderr. Messages quote file names, arguments and what other programs
    said, so they show control characters as symbols too."""
    sys.stderr.write(visible(message) + "\n")


# ---------------------------------------------------------------- styles
# A run is (text, style). A style is (sgr_codes_tuple, link_url_or_None).
# The style BREAK marks a hard line break.

PLAIN = ((), None)
BREAK = "BR"

THEME = {
    "h1": ("1", "7", "35"),
    "h2": ("1", "35"),
    "h2rule": ("2", "35"),
    "h3": ("1", "34"),
    "h4": ("1",),
    "h5": ("1", "3"),
    "bold": ("1",),
    "italic": ("3",),
    "strike": ("9",),
    "dim": ("2",),
    "code": ("36",),
    "link": ("4", "34"),
    "bullet": ("35",),
    "quote": ("2",),
    "rule": ("2",),
    "border": ("2",),
    "th": ("1",),
    "hl": ("30", "43"),
    "done": ("32",),
    "todo": ("2",),
    "meta": ("2",),
    "codetext": (),
    "kw": ("35",),
    "str": ("32",),
    "com": ("2", "3"),
    "num": ("36",),
    "var": ("36",),
    "key": ("34",),
    "add": ("32",),
    "del": ("31",),
    "hunk": ("36",),
    "NOTE": ("1", "34"),
    "TIP": ("1", "32"),
    "IMPORTANT": ("1", "35"),
    "WARNING": ("1", "33"),
    "CAUTION": ("1", "31"),
}


def S(name):
    return (THEME[name], None)


def add(style, codes=(), link=None):
    return (style[0] + tuple(codes), link if link is not None else style[1])


def under(runs, base):
    """Apply base codes underneath each run's own codes."""
    return [(t, s if s == BREAK else (base[0] + s[0], s[1])) for t, s in runs]


def runs_width(runs):
    return sum(text_width(t) for t, s in runs if s != BREAK)


def runs_text(runs):
    return "".join(" " if s == BREAK else t for t, s in runs)


class Painter:
    def __init__(self, color, links):
        self.color = color
        self.links = links

    def paint(self, runs):
        """The runs as terminal text. Every drawn line comes through here, so control characters
        are shown as symbols once more, after the parts that measure text have done so."""
        if not self.color:
            return visible("".join(t for t, s in runs if s != BREAK))
        out = []
        cur = None
        buf = []
        for t, s in runs:
            if s == BREAK or not t:
                continue
            if buf and s != cur:
                out.append(self._seg("".join(buf), cur))
                buf = []
            cur = s
            buf.append(t)
        if buf:
            out.append(self._seg("".join(buf), cur))
        return "".join(out)

    def _seg(self, text, style):
        text = visible(text)
        codes, link = style
        pre = post = ""
        if link and self.links:
            safe = "".join(c for c in link if 32 <= ord(c) < 0x7F or ord(c) >= 0xA0)  # no C0, DEL or C1
            pre = "\x1b]8;;" + safe + "\x1b\\"
            post = "\x1b]8;;\x1b\\"
        if codes:
            pre = "\x1b[" + ";".join(codes) + "m" + pre
            post = post + "\x1b[0m"
        return pre + text + post


# ---------------------------------------------------------------- wrapping

_WS = re.compile(r"([ \t\n]+)")


def tokenize(runs):
    """Split runs into words, spaces and hard breaks. A word may span several runs."""
    toks = []
    word = []
    ww = 0
    for t, s in runs:
        if s == BREAK:
            if word:
                toks.append(("w", word, ww))
                word, ww = [], 0
            toks.append(("br",))
            continue
        for part in _WS.split(t):
            if not part:
                continue
            if part[0] in " \t\n":
                if word:
                    toks.append(("w", word, ww))
                    word, ww = [], 0
                toks.append(("s", s))
            else:
                word.append((part, s))
                ww += text_width(part)
    if word:
        toks.append(("w", word, ww))
    return toks


def wrap(runs, width):
    """Fill words into lines no wider than width. Returns a list of lines (lists of runs)."""
    width = max(1, width)
    lines = []
    cur = []
    cur_w = 0
    space = None
    for tok in tokenize(runs):
        kind = tok[0]
        if kind == "br":
            lines.append(cur)
            cur, cur_w, space = [], 0, None
            continue
        if kind == "s":
            if cur:
                space = tok[1]
            continue
        pieces, w = tok[1], tok[2]
        if cur and cur_w + 1 + w <= width:
            cur.append((" ", space if space is not None else PLAIN))
            cur.extend(pieces)
            cur_w += 1 + w
            space = None
            continue
        if cur:
            lines.append(cur)
            cur, cur_w = [], 0
        space = None
        if w <= width:
            cur = list(pieces)
            cur_w = w
            continue
        for text, st in pieces:  # a word wider than the line: break it
            acc = []
            for ch in text:
                c = char_width(ch)
                if cur_w + c > width and (cur or acc):
                    if acc:
                        cur.append(("".join(acc), st))
                        acc = []
                    lines.append(cur)
                    cur, cur_w = [], 0
                acc.append(ch)
                cur_w += c
            if acc:
                cur.append(("".join(acc), st))
    if cur or not lines:
        lines.append(cur)
    return lines


def chop(runs, width, left=None):
    """Cut runs into lines of at most width columns, keeping every character (for code). With
    left, each line starts at screen column left, and a tab takes the columns a terminal gives
    it, up to the next multiple of 8."""
    width = max(1, width)
    lines = [[]]
    cur_w = 0
    for t, s in runs:
        if s == BREAK:
            continue
        acc = []
        for ch in t:
            tab = ch == "\t" and left is not None
            c = 8 - (left + cur_w) % 8 if tab else char_width(ch)
            if cur_w + c > width and cur_w > 0:
                if acc:
                    lines[-1].append(("".join(acc), s))
                    acc = []
                lines.append([])
                cur_w = 0
                if tab:
                    c = 8 - left % 8
            acc.append(ch)
            cur_w += c
        if acc:
            lines[-1].append(("".join(acc), s))
    return lines


# ---------------------------------------------------------------- inline Markdown

ASCII_PUNCT = set("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"]+", re.I)
AUTOLINK_RE = re.compile(
    r"<([a-zA-Z][a-zA-Z0-9+.\-]{1,31}:[^\s<>]*|[A-Za-z0-9.!#$%&'*+/=?^_`{|}~\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+)>")
# One \s after the tag name and no \s* before the end, so a long run of spaces after "<a" with no
# ">" cannot make the match backtrack for minutes.
TAG_RE = re.compile(r"</?([A-Za-z][A-Za-z0-9\-]*)((?:\s[^<>]*?)?)/?>")
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
ATTR_RE = re.compile(r"""([A-Za-z\-:]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")
FOOTREF_RE = re.compile(r"\[\^([^\]\s]+)\]")
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:")
KNOWN_TAGS = set("a abbr article aside b big blockquote br button center cite code dd del details dfn div dl dt em "
                 "figcaption figure font footer g h1 h2 h3 h4 h5 h6 header hr i iframe img input ins kbd label li main "
                 "mark nav ol p path picture pre q s samp section small source span strike strong sub summary sup svg "
                 "table tbody td tfoot th thead tr tt u ul var video wbr".split())


def is_punct(ch):
    return bool(ch) and (ch in ASCII_PUNCT or unicodedata.category(ch).startswith("P"))


def is_ws(ch):
    return ch == "" or ch.isspace()


def norm_label(s):
    return " ".join(s.lower().split())


def trim_url(u):
    while u and u[-1] in "?!.,:*_~'\";":
        u = u[:-1]
    while u.endswith(")") and u.count(")") > u.count("("):
        u = u[:-1]
    return u


def find_code_close(s, i, run):
    """Index of a closing run of exactly `run` backticks at or after i, or -1."""
    n = len(s)
    while True:
        k = s.find("`" * run, i)
        if k == -1:
            return -1
        e = k
        while e < n and s[e] == "`":
            e += 1
        if e - k == run:
            return k
        i = e


def match_bracket(s, i):
    depth = 0
    n = len(s)
    j = i
    while j < n:
        ch = s[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "`":
            run = 1
            while j + run < n and s[j + run] == "`":
                run += 1
            k = find_code_close(s, j + run, run)
            j = (k + run) if k != -1 else (j + run)
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return -1


def parse_destination(s, j):
    """s[j] == '('. Returns (url, end) or None."""
    n = len(s)
    k = j + 1
    while k < n and s[k] in " \n\t":
        k += 1
    if k < n and s[k] == "<":
        e = s.find(">", k)
        if e == -1:
            return None
        url = s[k + 1:e]
        k = e + 1
    else:
        depth = 0
        st = k
        while k < n:
            ch = s[k]
            if ch == "\\" and k + 1 < n:
                k += 2
                continue
            if ch.isspace():
                break
            if ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    break
                depth -= 1
            k += 1
        url = s[st:k]
    while k < n and s[k] in " \n\t":
        k += 1
    if k < n and s[k] in "\"'(":
        close = ")" if s[k] == "(" else s[k]
        e = s.find(close, k + 1)
        if e == -1:
            return None
        k = e + 1
        while k < n and s[k] in " \n\t":
            k += 1
    if k < n and s[k] == ")":
        return url, k + 1
    return None


def parse_link(s, i, refs):
    """s[i] == '['. Returns (label, url, end) or None."""
    close = match_bracket(s, i)
    if close == -1:
        return None
    label = s[i + 1:close]
    k = close + 1
    if k < len(s) and s[k] == "(":
        r = parse_destination(s, k)
        if r:
            return label, r[0], r[1]
    if k < len(s) and s[k] == "[":
        c2 = s.find("]", k + 1)
        if c2 != -1:
            key = s[k + 1:c2] or label
            url = refs.get(norm_label(key))
            if url is not None:
                return label, url, c2 + 1
    url = refs.get(norm_label(label))
    if url is not None:
        return label, url, close + 1
    return None


def parse_attrs(s):
    out = {}
    for m in ATTR_RE.finditer(s or ""):
        out[m.group(1).lower()] = m.group(2) if m.group(2) is not None else (
            m.group(3) if m.group(3) is not None else m.group(4))
    return out


def unescape(text):
    """HTML entities decoded. Some decode to control characters (&#13; to CR, &#x9d; to the C1
    control that starts a terminal command), so those are shown as symbols too."""
    return visible(htmllib.unescape(text))


def parse_inline(s, refs):
    nodes = []
    buf = []

    def flush():
        if buf:
            nodes.append(("text", unescape("".join(buf))))
            buf.clear()

    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n:
            nxt = s[i + 1]
            if nxt == "\n":
                flush()
                nodes.append(("br",))
                i += 2
                while i < n and s[i] == " ":
                    i += 1
                continue
            if nxt in ASCII_PUNCT:
                buf.append(nxt)
                i += 2
                continue
        if c == "\n":
            trail = 0
            while buf and buf[-1] == " ":
                buf.pop()
                trail += 1
            if trail >= 2:
                flush()
                nodes.append(("br",))
            else:
                buf.append(" ")
            i += 1
            while i < n and s[i] == " ":
                i += 1
            continue
        if c == "`":
            run = 1
            while i + run < n and s[i + run] == "`":
                run += 1
            k = find_code_close(s, i + run, run)
            if k == -1:
                buf.append("`" * run)
                i += run
                continue
            content = s[i + run:k].replace("\n", " ")
            if len(content) > 2 and content[0] == " " and content[-1] == " " and content.strip():
                content = content[1:-1]
            flush()
            nodes.append(("code", content))
            i = k + run
            continue
        if c == "<":
            m = COMMENT_RE.match(s, i)
            if m:
                i = m.end()
                continue
            m = AUTOLINK_RE.match(s, i)
            if m:
                target = m.group(1)
                url = target if SCHEME_RE.match(target) else "mailto:" + target
                flush()
                nodes.append(("link", [("text", target)], url))
                i = m.end()
                continue
            m = TAG_RE.match(s, i)
            if m and m.group(1).lower() in KNOWN_TAGS:  # unknown ones, like <FILE>, stay as typed
                tag = m.group(1).lower()
                opening = s[i + 1] != "/"
                if tag == "br":
                    flush()
                    nodes.append(("br",))
                elif tag == "img":
                    attrs = parse_attrs(m.group(2))
                    flush()
                    nodes.append(("img", attrs.get("alt", ""), attrs.get("src", "")))
                elif opening and tag in ("a", "code", "kbd", "samp", "tt"):
                    close = re.compile(r"</%s\s*>" % tag, re.I).search(s, m.end())
                    href = parse_attrs(m.group(2)).get("href") if tag == "a" else None
                    if close and (tag != "a" or href):
                        inner = s[m.end():close.start()]
                        flush()
                        if tag == "a":
                            nodes.append(("link", parse_inline(inner, refs), href))
                        else:
                            nodes.append(("code", unescape(inner)))
                        i = close.end()
                        continue
                i = m.end()
                continue
        if c == "!" and i + 1 < n and s[i + 1] == "[":
            r = parse_link(s, i + 1, refs)
            if r:
                flush()
                nodes.append(("img", r[0], r[1]))
                i = r[2]
                continue
        if c == "[":
            m = FOOTREF_RE.match(s, i)
            if m:
                flush()
                nodes.append(("fn", m.group(1)))
                i = m.end()
                continue
            r = parse_link(s, i, refs)
            if r:
                flush()
                nodes.append(("link", parse_inline(r[0], refs), r[1]))
                i = r[2]
                continue
        if c in "*_~":
            run = 1
            while i + run < n and s[i + run] == c:
                run += 1
            if c == "~" and run != 2:  # single tildes mean "about" in notes, not strikethrough
                buf.append(c * run)
                i += run
                continue
            prev_ch = s[i - 1] if i > 0 else ""
            next_ch = s[i + run] if i + run < n else ""
            lf = not is_ws(next_ch) and (not is_punct(next_ch) or is_ws(prev_ch) or is_punct(prev_ch))
            rf = not is_ws(prev_ch) and (not is_punct(prev_ch) or is_ws(next_ch) or is_punct(next_ch))
            if c == "_":
                can_open = lf and (not rf or is_punct(prev_ch))
                can_close = rf and (not lf or is_punct(next_ch))
            else:
                can_open, can_close = lf, rf
            flush()
            nodes.append(["delim", c, run, can_open, can_close])
            i += run
            continue
        if c in "hHwW" and (i == 0 or not (s[i - 1].isalnum() or s[i - 1] in "/@.")):
            m = URL_RE.match(s, i)
            if m:
                u = trim_url(m.group(0))
                if len(u) > 8:
                    href = "https://" + u if u.lower().startswith("www.") else u
                    flush()
                    nodes.append(("link", [("text", u)], href))
                    i += len(u)
                    continue
        buf.append(c)
        i += 1
    flush()
    process_emphasis(nodes)
    return nodes


def process_emphasis(nodes):
    """Match * _ ~~ delimiter runs into em, strong and strike nodes (CommonMark, simplified)."""
    i = 0
    while i < len(nodes):
        cl = nodes[i]
        if not (isinstance(cl, list) and cl[0] == "delim" and cl[4] and cl[2] > 0):
            i += 1
            continue
        ch = cl[1]
        j = i - 1
        while j >= 0:
            op = nodes[j]
            if isinstance(op, list) and op[0] == "delim" and op[1] == ch and op[3] and op[2] > 0:
                if ch != "~" or op[2] == cl[2]:
                    break
            j -= 1
        if j < 0:
            i += 1
            continue
        op = nodes[j]
        if ch == "~":
            use, kind = op[2], "strike"
        else:
            use = 2 if op[2] >= 2 and cl[2] >= 2 else 1
            kind = "strong" if use == 2 else "em"
        inner = nodes[j + 1:i]
        op[2] -= use
        cl[2] -= use
        nodes[j + 1:i] = [(kind, inner)]
        i = j + 2
        if op[2] == 0:
            del nodes[j]
            i -= 1
        if cl[2] == 0:
            del nodes[i]
    return nodes


def flatten(nodes, style, out, show_urls):
    for nd in nodes:
        k = nd[0]
        if k == "text":
            if nd[1]:
                out.append((nd[1], style))
        elif k == "delim":
            if nd[2] > 0:
                out.append((nd[1] * nd[2], style))
        elif k == "code":
            out.append((nd[1], add(style, THEME["code"])))
        elif k == "em":
            flatten(nd[1], add(style, THEME["italic"]), out, show_urls)
        elif k == "strong":
            flatten(nd[1], add(style, THEME["bold"]), out, show_urls)
        elif k == "strike":
            flatten(nd[1], add(style, THEME["strike"]), out, show_urls)
        elif k == "link":
            url = nd[2]
            before = len(out)
            flatten(nd[1], add(style, THEME["link"], link=url), out, show_urls)
            if show_urls and url and not url.startswith("#"):
                label = "".join(t for t, _ in out[before:]).strip()
                bare = re.sub(r"^(?:https?://|mailto:)", "", url).rstrip("/")
                if label.rstrip("/") not in (url.rstrip("/"), bare):
                    out.append((" (" + url + ")", add(style, THEME["dim"])))
        elif k == "img":
            out.append(("[image: " + (nd[1].strip() or "picture") + "]",
                        add(style, THEME["dim"], link=nd[2] or None)))
        elif k == "br":
            out.append(("\n", BREAK))
        elif k == "fn":
            out.append(("[" + nd[1] + "]", add(style, THEME["dim"])))


def highlight(runs, rx):
    out = []
    for t, s in runs:
        if s == BREAK or not t:
            out.append((t, s))
            continue
        pos = 0
        for m in rx.finditer(t):
            if m.start() == m.end():
                continue
            if m.start() > pos:
                out.append((t[pos:m.start()], s))
            out.append((m.group(0), add(s, THEME["hl"])))
            pos = m.end()
        if pos < len(t):
            out.append((t[pos:], s))
    return out


class Ctx:
    def __init__(self, refs=None, hl=None, show_urls=False):
        self.refs = refs or {}
        self.hl = hl
        self.show_urls = show_urls

    def inline(self, text, base=PLAIN):
        runs = []
        flatten(parse_inline(text, self.refs), base, runs, self.show_urls)
        if self.hl is not None:
            runs = highlight(runs, self.hl)
        return runs


def plain_inline(text, refs=None):
    runs = []
    flatten(parse_inline(text, refs or {}), PLAIN, runs, False)
    return " ".join(runs_text(runs).split())


# ---------------------------------------------------------------- block Markdown

FENCE_RE = re.compile(r"^( {0,3})(`{3,}|~{3,})[ \t]*(.*?)[ \t]*$")
SCAN_FENCE_RE = re.compile(r"^(\s*)(`{3,}|~{3,})[ \t]*(.*?)[ \t]*$")
ATX_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
HR_RE = re.compile(r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
LIST_RE = re.compile(r"^( {0,3})([-+*]|\d{1,9}[.)])(?:([ \t]+)(.*))?$")
QUOTE_RE = re.compile(r"^ {0,3}> ?(.*)$")
TABLE_DELIM_RE = re.compile(r"^ {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
SETEXT_RE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
SETEXT_SCAN_RE = re.compile(r"^ {0,3}(=+|-{2,})[ \t]*$")
HTML_BLOCK_RE = re.compile(
    r"^ {0,3}<(?:!--|/?(?:address|article|aside|blockquote|body|center|details|dialog|div|dl|dd|dt|"
    r"figcaption|figure|footer|form|h[1-6]|head|header|hr|html|iframe|img|li|main|nav|ol|p|picture|pre|"
    r"section|source|summary|table|tbody|td|tfoot|th|thead|tr|ul|video)(?=[\s/>]|$))", re.I)
REFDEF_RE = re.compile(
    r"^ {0,3}\[([^\]]+)\]:[ \t]*<?([^\s>]+)>?(?:[ \t]+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?[ \t]*$")
FNDEF_RE = re.compile(r"^ {0,3}\[\^[^\]]+\]:")  # the start of a footnote definition
ALERT_RE = re.compile(r"^\s*\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$", re.I)
OWN_NUM_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,2})*)(?:[.):]\s*|\s+)(?=\S)")


def indent_of(line):
    return len(line) - len(line.lstrip(" "))


def is_fence_open(line):
    m = FENCE_RE.match(line)
    return bool(m) and not (m.group(2)[0] == "`" and "`" in m.group(3))


def is_table_start(lines, i):
    return ("|" in lines[i] and i + 1 < len(lines) and "|" in lines[i + 1]
            and bool(TABLE_DELIM_RE.match(lines[i + 1])))


def interrupts(line):
    """Does this line start a block that ends a paragraph?"""
    if is_fence_open(line) or ATX_RE.match(line) or QUOTE_RE.match(line) or HR_RE.match(line):
        return True
    m = LIST_RE.match(line)
    if m and (m.group(4) or "").strip():
        mk = m.group(2)
        return not (mk[-1] in ".)" and mk[:-1] != "1")
    return bool(HTML_BLOCK_RE.match(line))


def parse_blocks(lines, refs, front_len=0, html=True):
    blocks = []
    n = len(lines)
    i = 0
    if front_len:
        blocks.append({"kind": "front", "lines": lines[1:max(1, front_len - 1)]})
        i = front_len
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        m = FENCE_RE.match(line)
        if m and not (m.group(2)[0] == "`" and "`" in m.group(3)):
            ind = len(m.group(1))
            fence = m.group(2)
            close = re.compile(r"^ {0,3}" + re.escape(fence[0]) + "{%d,}[ \t]*$" % len(fence))
            body = []
            j = i + 1
            while j < n and not close.match(lines[j]):
                ln = lines[j]
                k = 0
                while k < ind and k < len(ln) and ln[k] == " ":
                    k += 1
                body.append(ln[k:])
                j += 1
            info = m.group(3).strip()
            lang = info.split()[0].strip("{}.") if info else ""
            blocks.append({"kind": "code", "lang": lang, "lines": body})
            i = j + 1
            continue
        if indent_of(line) >= 4:
            body = []
            j = i
            while j < n and (indent_of(lines[j]) >= 4 or not lines[j].strip()):
                body.append(lines[j][4:] if lines[j].strip() else "")
                j += 1
            while body and not body[-1].strip():
                body.pop()
            blocks.append({"kind": "code", "lang": "", "lines": body})
            i = j
            continue
        m = ATX_RE.match(line)
        if m:
            blocks.append({"kind": "heading", "level": len(m.group(1)), "text": (m.group(2) or "").strip()})
            i += 1
            continue
        if HR_RE.match(line):
            blocks.append({"kind": "hr"})
            i += 1
            continue
        if QUOTE_RE.match(line):
            q = []
            j = i
            while j < n:
                ln = lines[j]
                mm = QUOTE_RE.match(ln)
                if mm:
                    q.append(mm.group(1))
                elif ln.strip() and q and q[-1].strip() and not interrupts(ln):
                    q.append(ln)
                else:
                    break
                j += 1
            alert = None
            if q and ALERT_RE.match(q[0]):
                alert = ALERT_RE.match(q[0]).group(1).upper()
                q = q[1:]
            blocks.append({"kind": "quote", "alert": alert, "children": parse_blocks(q, refs, html=html)})
            i = j
            continue
        if LIST_RE.match(line):
            blk, i = parse_list(lines, i, refs)
            blocks.append(blk)
            continue
        if is_table_start(lines, i):
            blk, i = parse_table(lines, i)
            blocks.append(blk)
            continue
        if html and HTML_BLOCK_RE.match(line):
            if line.lstrip().startswith("<!--"):
                j = i
                while j < n and "-->" not in lines[j]:
                    j += 1
                rest = lines[j].split("-->", 1)[1] if j < n else ""
                if rest.strip():
                    blocks.append({"kind": "para", "text": rest.strip()})
                i = j + 1
                continue
            j = i
            buf = []
            while j < n and lines[j].strip():
                buf.append(lines[j])
                j += 1
            blocks.append({"kind": "html", "lines": buf})
            i = j
            continue
        rd = REFDEF_RE.match(line)
        if rd and not rd.group(1).startswith("^"):  # a link reference definition shows nothing
            i += 1
            continue
        para = [line.lstrip()]
        # A footnote definition ("[^1]: text") shows as text, on a row of its own. A link reference
        # definition right after one, or after lines indented under one, still shows nothing.
        notes = bool(FNDEF_RE.match(line))
        rows = [0]  # where each row starts in para
        j = i + 1
        heading = None
        while j < n:
            ln = lines[j]
            if not ln.strip():
                break
            sm = SETEXT_RE.match(ln)
            if sm:
                heading = 1 if sm.group(1)[0] == "=" else 2
                j += 1
                break
            if interrupts(ln) or is_table_start(lines, j):
                break
            rd = REFDEF_RE.match(ln)
            if notes and rd and not rd.group(1).startswith("^"):
                break
            fn = FNDEF_RE.match(ln)
            if fn:
                rows.append(len(para))
            notes = bool(fn) or (notes and indent_of(ln) >= 4)
            para.append(ln.lstrip())
            j += 1
        if heading:
            blocks.append({"kind": "heading", "level": heading, "text": " ".join(p.strip() for p in para)})
        else:
            blk = {"kind": "para", "text": "\n".join(para)}
            if len(rows) > 1:
                blk["rows"] = ["\n".join(para[a:b]) for a, b in zip(rows, rows[1:] + [len(para)])]
            blocks.append(blk)
        i = j
    return blocks


def parse_list(lines, i, refs):
    n = len(lines)
    m0 = LIST_RE.match(lines[i])
    ordered = m0.group(2)[-1] in ".)"
    start = int(m0.group(2)[:-1]) if ordered else 1
    items = []
    loose = False
    while i < n:
        line = lines[i]
        m = LIST_RE.match(line)
        if not m or HR_RE.match(line) or (m.group(2)[-1] in ".)") != ordered:
            break
        ind = len(m.group(1))
        mk = m.group(2)
        sp = m.group(3) or ""
        rest = m.group(4) or ""
        if not rest.strip():
            offset = ind + len(mk) + 1
            rest = ""
        elif len(sp) > 4:
            offset = ind + len(mk) + 1
            rest = " " * (len(sp) - 1) + rest
        else:
            offset = ind + len(mk) + len(sp)
        body = [rest]
        i += 1
        fence_open = is_fence_open(rest)
        while i < n:
            ln = lines[i]
            if not ln.strip():
                j = i
                while j < n and not lines[j].strip():
                    j += 1
                if j < n and indent_of(lines[j]) >= offset:
                    body.extend([""] * (j - i))
                    i = j
                    continue
                break
            if indent_of(ln) >= offset:
                sub = ln[offset:]
                if is_fence_open(sub) or (fence_open and FENCE_RE.match(sub)):
                    fence_open = not fence_open
                body.append(sub)
                i += 1
                continue
            if fence_open or LIST_RE.match(ln) or interrupts(ln):
                break
            if body[-1].strip():
                body.append(ln.strip())
                i += 1
                continue
            break
        task = None
        tm = re.match(r"^\[([ xX])\](?:[ \t]+|$)", body[0])
        if tm:
            task = tm.group(1) != " "
            body[0] = body[0][tm.end():]
        if len(body) > 2 and any(not x.strip() for x in body[1:-1]):
            loose = True
        items.append({"children": parse_blocks(body, refs), "task": task})
        j = i
        while j < n and not lines[j].strip():
            j += 1
        if j > i and j < n:
            m2 = LIST_RE.match(lines[j])
            if (m2 and not HR_RE.match(lines[j]) and (m2.group(2)[-1] in ".)") == ordered
                    and len(m2.group(1)) < 4):
                loose = True
                i = j
                continue
            break
    return {"kind": "list", "ordered": ordered, "start": start, "items": items, "tight": not loose}, i


def split_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells = []
    buf = []
    i = 0
    n = len(s)
    code = 0
    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if c == "`":
            run = 1
            while i + run < n and s[i + run] == "`":
                run += 1
            if code == 0:
                if find_code_close(s, i + run, run) != -1:
                    code = run
            elif code == run:
                code = 0
            buf.append("`" * run)
            i += run
            continue
        if c == "|" and not code:
            cells.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(c)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def parse_table(lines, i):
    header = split_row(lines[i])
    delim = split_row(lines[i + 1])
    aligns = []
    for d in delim:
        d = d.strip()
        if d.startswith(":") and d.endswith(":") and len(d) > 1:
            aligns.append("center")
        elif d.endswith(":"):
            aligns.append("right")
        else:
            aligns.append(None)
    ncol = max(len(header), len(delim))
    rows = []
    j = i + 2
    n = len(lines)
    while j < n and lines[j].strip() and not interrupts(lines[j]):
        rows.append(split_row(lines[j]))
        j += 1

    def fit(r):
        return (r + [""] * ncol)[:ncol]

    return {"kind": "table", "header": fit(header), "aligns": (aligns + [None] * ncol)[:ncol],
            "rows": [fit(r) for r in rows]}, j


def html_to_md(lines):
    s = "\n".join(lines)
    s = COMMENT_RE.sub("", s)
    s = re.sub(r"(?is)<summary[^>]*>(.*?)</summary>", lambda m: "\n▸ **" + m.group(1).strip() + "**\n", s)
    s = re.sub(r"(?is)<img\b([^>]*)>", lambda m: "![%s](%s)" % (
        (parse_attrs(m.group(1)).get("alt") or "").replace("]", ""), parse_attrs(m.group(1)).get("src") or ""), s)
    s = re.sub(r'(?is)<a\b[^>]*?href\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)</a>',
               lambda m: "[%s](%s)" % (m.group(2).strip(), m.group(1)), s)
    s = re.sub(r"(?i)<br\s*/?>", "\\\\\n", s)
    s = re.sub(r"(?i)</?(?:p|div|details|tr|li|h[1-6]|ul|ol|table|thead|tbody|section|center|pre|figure)\b[^>]*>",
               "\n", s)
    s = re.sub(r"(?i)</?(?!img\b)[a-z][a-z0-9\-]*(?:\s[^<>]*)?/?>", "", s)
    return "\n".join(x.strip() for x in s.split("\n") if x.strip())


# ---------------------------------------------------------------- code highlighting

LANG = {}
for _fam, _names in {
    "py": "python py python3 py3 ipython pycon gyp bazel starlark",
    "js": "javascript js jsx mjs cjs ts typescript tsx node",
    "json": "json jsonc json5 jsonl geojson",
    "sh": "bash sh zsh shell console shellsession fish ksh terminal",
    "ps": "powershell ps1 pwsh posh",
    "yaml": "yaml yml toml ini cfg conf properties env dotenv",
    "lua": "lua luau",
    "sql": "sql psql mysql sqlite postgres postgresql",
    "c": "c h cpp c++ cc hpp cxx java kotlin kt swift go golang rust rs cs csharp scala dart zig objc m",
    "diff": "diff patch udiff",
    "html": "html xml svg htm vue xhtml plist",
}.items():
    for _n in _names.split():
        LANG[_n] = _fam

KEYWORDS = {
    "py": set("False None True and as assert async await break class continue def del elif else except "
              "finally for from global if import in is lambda nonlocal not or pass raise return try while "
              "with yield match case".split()),
    "js": set("break case catch class const continue debugger default delete do else export extends false "
              "finally for function if import in instanceof let new null return super switch this throw true "
              "try typeof undefined var void while with yield async await of interface type enum implements "
              "private public protected readonly static from as".split()),
    "sh": set("if then else elif fi for while until do done case esac in function return local export source "
              "alias unset readonly shift trap exit set declare eval exec select".split()),
    "ps": set("function param if else elseif foreach for while do switch return begin process end try catch "
              "finally throw".split()),
    "lua": set("and break do else elseif end false for function goto if in local nil not or repeat return then "
               "true until while".split()),
    "sql": set("select from where and or not insert into values update set delete create table drop alter add "
               "join left right inner outer on group by order having limit offset as distinct union all case when "
               "then else end null is in like between exists primary key foreign references index view with".split()),
    "c": set("auto break case char const continue default do double else enum extern float for goto if inline "
             "int long register return short signed sizeof static struct switch typedef union unsigned void "
             "volatile while class public private protected template typename namespace using new delete virtual "
             "override final bool true false nullptr fn let mut impl trait pub use mod crate self Self match loop "
             "move ref where async await dyn func package import type interface map chan go defer select range var "
             "fallthrough guard protocol extension null this throws throw try catch finally extends implements "
             "val fun object when is as in".split()),
}
LITERALS = set("true false null nil none undefined True False None".split())
_TOK = {}


def code_regex(fam):
    rx = _TOK.get(fam)
    if rx is not None:
        return rx
    parts = []
    if fam == "py":
        parts.append(r"(?P<tri>\"\"\"|''')")
    if fam in ("c", "js"):
        parts.append(r"(?P<com>//.*$|/\*.*?(?:\*/|$))")
    elif fam in ("py", "sh", "yaml", "ps"):
        parts.append(r"(?P<com>(?:^|(?<=\s))#.*$)")
    elif fam in ("lua", "sql"):
        parts.append(r"(?P<com>--.*$)")
    elif fam == "html":
        parts.append(r"(?P<com><!--.*?(?:-->|$))")
    strs = r"\"(?:\\.|[^\"\\])*\"?"
    if fam not in ("html",):
        strs += r"|'(?:\\.|[^'\\])*'?"
    if fam in ("js", "sh", "c"):
        strs += r"|`(?:\\.|[^`\\])*`?"
    parts.append("(?P<str>" + strs + ")")
    if fam in ("sh", "ps"):
        parts.append(r"(?P<var>\$\{[^}]*\}|\$[A-Za-z_][A-Za-z0-9_]*|\$[0-9@#?*!$\-])")
    if fam == "html":
        parts.append(r"(?P<tag></?[A-Za-z][\w:\-]*|/?>)")
    parts.append(r"(?P<num>\b(?:0[xX][0-9a-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?)\b)")
    parts.append(r"(?P<word>[A-Za-z_][A-Za-z0-9_]*)")
    rx = re.compile("|".join(parts))
    _TOK[fam] = rx
    return rx


def highlight_code(lang, line, state):
    fam = LANG.get(lang.lower()) if lang else None
    plain = S("codetext")
    if fam is None:
        return [(line, plain)] if line else []
    if fam == "diff":
        if line.startswith("+"):
            return [(line, S("add"))]
        if line.startswith("-"):
            return [(line, S("del"))]
        if line.startswith("@@"):
            return [(line, S("hunk"))]
        return [(line, plain)]
    runs = []
    pos = 0
    opened = state.get("open")
    if opened:
        closer, style = opened
        e = line.find(closer)
        if e == -1:
            return [(line, S(style))] if line else []
        runs.append((line[:e + len(closer)], S(style)))
        pos = e + len(closer)
        state["open"] = None
    if fam == "yaml" and pos == 0:
        km = re.match(r"^(\s*(?:-\s+)?)([^\s:#\"'][^:#]*?|\"[^\"]*\"|'[^']*')(\s*[:=])(?=\s|$)", line)
        if not km:
            km = re.match(r"^(\s*)(\[[^\]]+\])()", line)
        if km:
            runs.append((km.group(1), plain))
            runs.append((km.group(2), S("key")))
            runs.append((km.group(3), plain))
            pos = km.end()
    rx = code_regex(fam)
    kws = KEYWORDS.get(fam, set())
    fold = fam in ("sql", "ps")
    n = len(line)
    while pos < n:
        m = rx.search(line, pos)
        if not m:
            runs.append((line[pos:], plain))
            break
        if m.start() > pos:
            runs.append((line[pos:m.start()], plain))
        g = m.lastgroup
        tok = m.group(0)
        end = m.end()
        if g == "tri":
            close = line.find(tok, end)
            if close == -1:
                runs.append((line[m.start():], S("str")))
                state["open"] = (tok, "str")
                break
            runs.append((line[m.start():close + 3], S("str")))
            pos = close + 3
            continue
        if g == "com":
            runs.append((tok, S("com")))
            if tok.startswith("/*") and not tok.endswith("*/"):
                state["open"] = ("*/", "com")
            elif tok.startswith("<!--") and not tok.endswith("-->"):
                state["open"] = ("-->", "com")
        elif g == "str":
            if fam == "json" and re.match(r"\s*:", line[end:]):
                runs.append((tok, S("key")))
            else:
                runs.append((tok, S("str")))
        elif g == "var":
            runs.append((tok, S("var")))
        elif g == "tag":
            runs.append((tok, S("key")))
        elif g == "num":
            runs.append((tok, S("num")))
        else:
            w = tok.lower() if fold else tok
            if w in kws:
                runs.append((tok, S("kw")))
            elif tok in LITERALS:
                runs.append((tok, S("num")))
            else:
                runs.append((tok, plain))
        pos = end if end > pos else pos + 1
    return runs


# ---------------------------------------------------------------- rendering

BULLETS = ["•", "◦", "▪"]
ALERT_LABEL = {"NOTE": "Note", "TIP": "Tip", "IMPORTANT": "Important", "WARNING": "Warning", "CAUTION": "Caution"}


def render_blocks(blocks, ctx, w, wide, depth=0, tight=False):
    out = []
    for b in blocks:
        lines = render_block(b, ctx, w, wide, depth)
        if not lines:
            continue
        if out and not tight:
            out.append([])
        out.extend(lines)
    return out


def render_block(b, ctx, w, wide, depth):
    k = b["kind"]
    if k == "para":
        runs = []
        for row in b.get("rows") or [b["text"]]:
            if runs:
                runs.append(("\n", BREAK))  # each footnote definition starts a new row
            runs += ctx.inline(row)
        return wrap(runs, w)
    if k == "heading":
        return render_heading(b, ctx, w)
    if k == "code":
        return render_code(b, ctx, wide)
    if k == "hr":
        return [[("─" * w, S("rule"))]]
    if k == "quote":
        return render_quote(b, ctx, w, wide, depth)
    if k == "list":
        return render_list(b, ctx, w, wide, depth)
    if k == "table":
        return render_table(b, ctx, wide)
    if k == "html":
        text = html_to_md(b["lines"])
        if not text.strip():
            return []
        return render_blocks(parse_blocks(text.split("\n"), ctx.refs, html=False), ctx, w, wide, depth)
    if k == "front":
        out = []
        for ln in b["lines"]:
            out.extend(chop([(ln, S("meta"))], w))
        return out
    return []


def render_heading(b, ctx, w):
    lvl = b["level"]
    base = S("h%d" % min(lvl, 5))
    runs = under(ctx.inline(b["text"]), base) if b["text"] else []
    if lvl == 1:
        return [[(" ", base)] + ln + [(" ", base)] for ln in wrap(runs, max(w - 2, 1))]
    lines = wrap(runs, w)
    if lvl == 2:
        lines.append([("─" * w, S("h2rule"))])
    return lines


def render_code(b, ctx, wide):
    lang = b["lang"]
    border = S("border")
    out = [[("╭─" + (" " + lang if lang else ""), border)]]
    avail = max(wide - 2, 8)
    state = {}
    for raw in b["lines"]:
        runs = highlight_code(lang, raw, state)
        if ctx.hl is not None:
            runs = highlight(runs, ctx.hl)
        for idx, chunk in enumerate(chop(runs, avail)):
            out.append([("│ " if idx == 0 else "┆ ", border)] + chunk)
    out.append([("╰─", border)])
    return out


def render_quote(b, ctx, w, wide, depth):
    alert = b.get("alert")
    bar = S(alert) if alert else S("quote")
    inner = render_blocks(b["children"], ctx, max(w - 2, 8), max(wide - 2, 8), depth)
    out = []
    if alert:
        out.append([("│ ", bar), (ALERT_LABEL[alert], bar)])
    for ln in inner:
        out.append([("│ ", bar)] + ln if ln else [("│", bar)])
    return out


def render_list(b, ctx, w, wide, depth):
    items = b["items"]
    ordered = b["ordered"]
    mw = len(str(b["start"] + len(items) - 1)) + 2 if ordered else 2
    out = []
    num = b["start"]
    for idx, it in enumerate(items):
        task = it.get("task")
        mstyle = S("bullet")
        if ordered:
            marker = (str(num) + ".").rjust(mw - 1) + " "
            if task is not None:
                marker += ("✓ " if task else "☐ ")
                mstyle = S("done") if task else S("bullet")
        elif task is not None:
            marker = "✓ " if task else "☐ "
            mstyle = S("done") if task else S("todo")
        else:
            marker = BULLETS[depth % len(BULLETS)] + " "
        mwid = text_width(marker)
        child = render_blocks(it["children"], ctx, max(w - mwid, 8), max(wide - mwid, 8), depth + 1,
                              tight=b["tight"])
        if not child:
            child = [[]]
        if task:
            child = [under(ln, S("dim")) for ln in child]
        out.append([(marker, mstyle)] + child[0])
        pad = [(" " * mwid, PLAIN)]
        for ln in child[1:]:
            out.append(pad + ln if ln else [])
        if not b["tight"] and idx < len(items) - 1:
            out.append([])
        num += 1
    return out


def word_stats(runs):
    """(longest word width, width of the text on one line)."""
    longest = 0
    total = 0
    first = True
    for tok in tokenize(runs):
        if tok[0] == "w":
            longest = max(longest, tok[2])
            total += tok[2] + (0 if first else 1)
            first = False
    return longest, total


def render_table(b, ctx, wide):
    th = S("th")
    hdr = [ctx.inline(c, th) if c else [] for c in b["header"]]
    body = [[ctx.inline(c) if c else [] for c in r] for r in b["rows"]]
    ncol = len(hdr)
    if ncol == 0:
        return []
    allrows = [hdr] + body
    nat = [1] * ncol
    mn = [1] * ncol
    for r in allrows:
        for k in range(ncol):
            lw, tw = word_stats(r[k])
            nat[k] = max(nat[k], tw)
            mn[k] = max(mn[k], min(lw, 18))
    avail = wide - (3 * ncol + 1)
    if sum(min(x, 8) for x in mn) > avail:
        return render_cards(hdr, body, wide)
    widths = allocate(nat, mn, avail)
    wrapped = [[wrap(r[k], widths[k]) for k in range(ncol)] for r in allrows]
    heights = [max(len(c) for c in wr) for wr in wrapped[1:]] or [1]
    # Cards read better than a grid that splits ordinary words or makes very tall rows.
    if body and (any(widths[k] < mn[k] for k in range(ncol)) or sum(heights) > 8 * len(heights)):
        return render_cards(hdr, body, wide)
    bd = S("border")

    def rule(left, mid, right, fill="─"):
        return [(left + mid.join(fill * (x + 2) for x in widths) + right, bd)]

    multi = any(h > 1 for h in heights)
    out = [rule("┌", "┬", "┐")]
    for ri, wr in enumerate(wrapped):
        height = max(len(c) for c in wr)
        for li in range(height):
            line = [("│", bd)]
            for k in range(ncol):
                seg = wr[k][li] if li < len(wr[k]) else []
                pad = max(0, widths[k] - runs_width(seg))
                al = b["aligns"][k]
                if al == "right":
                    lp, rp = pad, 0
                elif al == "center":
                    lp = pad // 2
                    rp = pad - lp
                else:
                    lp, rp = 0, pad
                line.append((" " * (lp + 1), PLAIN))
                line.extend(seg)
                line.append((" " * (rp + 1), PLAIN))
                line.append(("│", bd))
            out.append(line)
        if ri == 0:
            out.append(rule("╞", "╪", "╡", "═"))
        elif multi and ri < len(wrapped) - 1:
            out.append(rule("├", "┼", "┤"))
    out.append(rule("└", "┴", "┘"))
    return out


def allocate(nat, mn, avail):
    """Column widths. Columns narrower than an equal share keep their full width,
    the wide ones split what is left by how much text they hold."""
    n = len(nat)
    if sum(nat) <= avail:
        return nat[:]
    widths = [0] * n
    open_cols = list(range(n))
    space = avail
    while open_cols:
        share = space // len(open_cols)
        small = [k for k in open_cols if nat[k] <= share]
        if not small:
            break
        for k in small:
            widths[k] = nat[k]
            space -= nat[k]
            open_cols.remove(k)
    if not open_cols:
        return widths
    floor = {k: min(mn[k], nat[k]) for k in open_cols}
    base = sum(floor.values())
    if base > space:
        for k in open_cols:
            widths[k] = max(3, floor[k] * space // max(base, 1))
        return widths
    extra = space - base
    want = {k: nat[k] - floor[k] for k in open_cols}
    total = sum(want.values()) or 1
    for k in open_cols:
        widths[k] = floor[k] + min(want[k], extra * want[k] // total)
    left = avail - sum(widths)
    while left > 0:
        grow = [k for k in open_cols if widths[k] < nat[k]]
        if not grow:
            break
        for k in grow:
            if left == 0:
                break
            widths[k] += 1
            left -= 1
    return widths


def render_cards(hdr, body, wide):
    """A table too wide for the screen, one card per row: the first cell as the card's title
    when it is short, then one 'Header  value' entry per column."""
    if not body:
        joined = []
        for k, h in enumerate(hdr):
            if k:
                joined.append(("  │  ", S("border")))
            joined.extend(h)
        return wrap(joined, wide)
    ncol = len(hdr)
    first_short = all(runs_width(r[0]) <= 40 for r in body) and runs_width(hdr[0]) <= 24
    fields = list(range(1, ncol)) if first_short else list(range(ncol))
    hw = max((runs_width(hdr[k]) for k in fields), default=0)
    aligned = 0 < hw <= 18 and wide - hw - 4 >= 24
    h0 = runs_text(hdr[0]).strip()
    out = []
    for ri, row in enumerate(body):
        if ri:
            out.append([])
        if first_short:
            title = under(row[0], S("bold")) if row[0] else [("row %d" % (ri + 1), S("dim"))]
            if row[0] and 0 < len(h0) <= 4:
                title = [(h0 + " ", S("bullet"))] + title
            for li, ln in enumerate(wrap(title, max(wide - 2, 10))):
                out.append([("▍ " if li == 0 else "  ", S("bullet"))] + ln)
        elif ri:
            out[-1] = [("┄" * min(wide, 40), S("border"))]
        for k in fields:
            cell = row[k]
            if not cell:
                continue
            if aligned:
                lab = wrap(hdr[k], hw)
                val = wrap(cell, wide - hw - 4)
                for li in range(max(len(lab), len(val))):
                    left = lab[li] if li < len(lab) else []
                    right = val[li] if li < len(val) else []
                    out.append([("  ", PLAIN)] + left + [(" " * (hw - runs_width(left) + 2), PLAIN)] + right)
            else:
                lines = wrap(hdr[k] + [(":", S("th")), (" ", PLAIN)] + cell, max(wide - 4, 10))
                out.append([("  ", PLAIN)] + lines[0])
                out.extend([("    ", PLAIN)] + ln for ln in lines[1:])
    return out


# ---------------------------------------------------------------- documents and parts

STOPWORDS = set("a an the of to in on for and or is are was were be it this that with about what how why when "
                "where which who show me my part parts section sections from into than then do does did can "
                "could should would please give tell find pull up".split())


class Doc:
    def __init__(self, path, text, label):
        self.path = path  # for opening the file, exactly as it is
        self.label = visible_name(label)  # for showing it on one line; a file name can hold control characters too
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if text.startswith("\ufeff"):
            text = text[1:]
        self.source = text.split("\n")  # the lines as written, tabs and all, for --raw
        if self.source and self.source[-1] == "":
            self.source.pop()
        # What everything else reads. Control characters are symbols here, so they are parsed,
        # measured and drawn as the one column each takes on screen.
        self.lines = [visible(ln.expandtabs(4)) for ln in self.source]
        self._scan()

    def _scan(self):
        L = self.lines
        n = len(L)
        self.front_end = 0
        if n and L[0].strip() == "---":
            for j in range(1, min(n, 300)):
                if L[j].strip() in ("---", "..."):
                    if any(re.match(r"^\s*[\w\"'\-]+\s*:", x) for x in L[1:j]):
                        self.front_end = j + 1
                    break
        self.blocks = []  # (start, end) of fenced code and tables, which must not be cut
        if self.front_end:
            self.blocks.append((0, self.front_end))
        self.refs = {}
        heads = []
        i = self.front_end
        while i < n:
            ln = L[i]
            m = SCAN_FENCE_RE.match(ln)
            if m and not (m.group(2)[0] == "`" and "`" in m.group(3)):
                ch, size = m.group(2)[0], len(m.group(2))
                close = re.compile(r"^\s*" + re.escape(ch) + "{%d,}\\s*$" % size)
                j = i + 1
                while j < n and not close.match(L[j]):
                    j += 1
                self.blocks.append((i, min(j + 1, n)))
                i = j + 1
                continue
            if is_table_start(L, i):
                j = i + 2
                while j < n and L[j].strip() and "|" in L[j]:
                    j += 1
                self.blocks.append((i, j))
                i = j
                continue
            m = ATX_RE.match(ln)
            if m:
                heads.append((i, len(m.group(1)), (m.group(2) or "").strip(), 1))
                i += 1
                continue
            if (i + 1 < n and ln.strip() and SETEXT_SCAN_RE.match(L[i + 1]) and indent_of(ln) < 4
                    and not LIST_RE.match(ln) and not QUOTE_RE.match(ln) and not HR_RE.match(ln)
                    and not HTML_BLOCK_RE.match(ln) and (i == self.front_end or not L[i - 1].strip())):
                heads.append((i, 1 if L[i + 1].strip()[0] == "=" else 2, ln.strip(), 2))
                i += 2
                continue
            m = REFDEF_RE.match(ln)
            if m and not m.group(1).startswith("^"):
                self.refs.setdefault(norm_label(m.group(1)), m.group(2))
            i += 1
        secs = []
        for k, (line, level, raw, span) in enumerate(heads):
            end = n
            for (l2, lv2, _, _) in heads[k + 1:]:
                if lv2 <= level:
                    end = l2
                    break
            unit_end = heads[k + 1][0] if k + 1 < len(heads) else n
            secs.append({"start": line, "level": level, "raw": raw, "span": span,
                         "title": plain_inline(raw, self.refs) or "(untitled)",
                         "end": end, "unit_end": unit_end})
        self.sections = secs
        self.title_sec = None
        if len(secs) > 1:
            top = min(s["level"] for s in secs)
            tops = [s for s in secs if s["level"] == top]
            if len(tops) == 1 and tops[0] is secs[0]:
                self.title_sec = secs[0]
        stack = []
        counters = []
        for s in secs:
            s["end_trim"] = self.trim_end(s["start"], s["end"])
            if s is self.title_sec:
                s["num"] = ""
                s["path"] = []
                continue
            while stack and stack[-1]["level"] >= s["level"]:
                stack.pop()
            depth = len(stack)
            del counters[depth + 1:]
            if len(counters) == depth:
                counters.append(1)
            else:
                counters[depth] += 1
            s["num"] = ".".join(str(c) for c in counters[:depth + 1])
            s["path"] = [x["title"] for x in stack] + [s["title"]]
            stack.append(s)
        # Documents that number their own headings ("## 2. Results") are addressed by those numbers.
        for s in secs:
            m = OWN_NUM_RE.match(s["title"])
            s["own"] = m.group(1) if m and s is not self.title_sec else None
        self.self_numbered = sum(1 for s in secs if s["own"]) >= 2
        for s in secs:
            s["key"] = (s["own"] or "") if self.self_numbered else s["num"]

    def trim_end(self, a, b):
        while b > a + 1 and not self.lines[b - 1].strip():
            b -= 1
        return b

    def snap(self, a, b):
        changed = True
        while changed:
            changed = False
            for s, e in self.blocks:
                if s < b and e > a and (s < a or e > b):
                    a, b = min(a, s), max(b, e)
                    changed = True
        return a, b

    def inside_block(self, i):
        return any(s <= i < e for s, e in self.blocks)

    def crumbs_at(self, line):
        best = None
        for s in self.sections:
            if s["start"] <= line < s["end"]:
                if best is None or s["start"] >= best["start"]:
                    best = s
        return best["path"] if best else []

    def find_sections(self, query):
        q = visible(query).strip()  # titles show control characters as symbols, so a copied heading still matches
        secs = self.sections
        m = re.match(r"^(?:§\s*)?(\d+(?:\.\d+)*)[.)]?$", q)
        if m:
            hits = [s for s in secs if s["key"] == m.group(1)]
            if hits:
                return hits
        if re.search(r"\s[>›]\s|›", q):
            comps = [c.strip().lower() for c in re.split(r"\s+>\s+|\s*›\s*", q) if c.strip()]
            hits = [s for s in secs if comps and comps[-1] in s["title"].lower()
                    and all(any(c in p.lower() for p in s["path"][:-1]) for c in comps[:-1])]
            if hits:
                return hits
        ql = q.lower()
        for test in (lambda t: t == ql,
                     lambda t: t.rstrip(":.") == ql.rstrip(":."),
                     lambda t: ql in t):
            hits = [s for s in secs if test(s["title"].lower())]
            if hits:
                return hits
        words = re.findall(r"\w+", ql)
        if words:
            hits = [s for s in secs if all(wd in s["title"].lower() for wd in words)]
            if hits:
                return hits
        return []

    def suggestions(self, query):
        titles = [s["title"] for s in self.sections]
        return difflib.get_close_matches(visible(query), titles, n=5, cutoff=0.35)

    def units(self):
        """(start, end, crumbs, title, container): each heading with its own text, and any text
        before the first heading. A heading with no text of its own stands for its whole section
        and is matched on its title only."""
        L = self.lines
        out = []
        if self.sections:
            first = self.sections[0]["start"]
            if first > self.front_end and any(x.strip() for x in L[self.front_end:first]):
                out.append((self.front_end, first, [], "", False))
            for s in self.sections:
                a, b = s["start"], s["unit_end"]
                container = not any(x.strip() for x in L[a + s["span"]:b])
                if container:
                    b = s["end"]
                out.append((a, b, s["path"], s["title"], container))
            return out
        a = self.front_end
        for i in range(self.front_end, len(L) + 1):
            if i == len(L) or (not L[i].strip() and not self.inside_block(i)):
                if i > a and any(x.strip() for x in L[a:i]):
                    out.append((a, i, [], "", False))
                a = i + 1
        return out

    def query_parts(self, terms, top):
        units = self.units()
        rxs = [re.compile(r"(?<!\w)" + re.escape(t), re.I) for t in terms]
        df = [0] * len(terms)
        stats = []
        for a, b, crumbs, title, container in units:
            body = "" if container else "\n".join(self.lines[a:b])
            row = []
            for k, rx in enumerate(rxs):
                c = len(rx.findall(body))
                h = len(rx.findall(title))
                row.append((c, h))
                if c or h:
                    df[k] += 1
            stats.append(row)
        n = len(units)
        idf = [math.log(1.0 + n / (1.0 + d)) for d in df]
        scored = []
        for idx, row in enumerate(stats):
            score = 0.0
            covered = 0
            for k, (c, h) in enumerate(row):
                if c or h:
                    covered += 1
                    score += idf[k] * (min(c, 4) + 4 * min(h, 1))
            if score:
                scored.append((score * covered * covered, idx))
        if not scored:
            return []
        scored.sort(key=lambda x: (-x[0], x[1]))
        best = scored[0][0]
        keep = [i for sc, i in scored[:max(1, top)] if sc >= best * 0.2]
        return [units[i][:3] for i in sorted(keep)]

    def paragraph_at(self, i):
        """The blank-line-bounded block around line i, widened to whole tables and code."""
        L = self.lines
        a, b = self.snap(i, i + 1)
        while a > 0 and L[a - 1].strip() and not ATX_RE.match(L[a]):
            a -= 1
        while b < len(L) and L[b].strip() and not ATX_RE.match(L[b]):
            b += 1
        return self.snap(a, b)


def query_terms(q):
    q = visible(q)  # the lines hold symbols for control characters, so the words to find do too
    phrases = [p.lower() for p in re.findall(r'"([^"]+)"', q)]
    rest = re.sub(r'"[^"]+"', " ", q).lower()
    words = [w for w in re.findall(r"[\w][\w'\-./]*", rest) if w not in STOPWORDS and len(w) > 1]
    seen = []
    for t in phrases + words:
        if t not in seen:
            seen.append(t)
    return seen


def dedupe(parts):
    """Sort parts by position and drop any part that sits inside another one."""
    parts = sorted(parts, key=lambda p: (p[0], -(p[1] - p[0])))
    kept = []
    for p in parts:
        if any(k[0] <= p[0] and p[1] <= k[1] for k in kept):
            continue
        kept.append(p)
    return kept


def parse_range(spec, n):
    m = re.match(r"^\s*L?(\d*)\s*(?:[-:,]|\.\.)?\s*L?(\d*)\s*$", spec)
    if not m or not (m.group(1) or m.group(2)):
        raise ValueError("line range must look like 120-180, 120- or -40, not %r" % spec)
    single = bool(m.group(1)) and not m.group(2) and not re.search(r"[-:,.]", spec)
    a = int(m.group(1)) if m.group(1) else 1
    b = a if single else (int(m.group(2)) if m.group(2) else n)
    if b < a:  # 180-120 means 120-180
        a, b = b, a
    a = max(1, min(a, n))
    b = max(a, min(b, n))
    return a - 1, b, single


def split_target(arg):
    """'file.md#Heading' or 'file.md:120-180' -> (path, section, range)."""
    if arg == "-" or os.path.exists(arg):
        return arg, None, None
    m = re.match(r"^(.*?):(L?\d*\s*(?:-|\.\.)?\s*L?\d*)$", arg)
    if m and m.group(2).strip() and os.path.exists(m.group(1)):
        return m.group(1), None, m.group(2)
    for k, ch in enumerate(arg):
        if ch == "#" and os.path.exists(arg[:k]) and arg[k + 1:].strip():
            return arg[:k], arg[k + 1:], None
    return arg, None, None


def pretty_path(path):
    """path for showing, from this folder or from ~ when it is in one of them. Never for opening."""
    try:
        cwd = os.getcwd()
    except OSError:  # the working folder has been removed, so a relative path stays as given
        cwd = None
    ap = os.path.abspath(path) if cwd or os.path.isabs(path) else path
    if cwd and ap.startswith(cwd + os.sep):
        return visible_name(os.path.relpath(ap, cwd))
    home = os.path.expanduser("~")
    if ap.startswith(home + os.sep):
        return visible_name("~" + ap[len(home):])
    return visible_name(ap)


def clip(text, width):
    if text_width(text) <= width:
        return text
    out = []
    used = 0
    for ch in text:
        c = char_width(ch)
        if used + c > width - 1:
            break
        out.append(ch)
        used += c
    return "".join(out) + "…"


def header_line(label, crumbs, rng, w):
    """One dim line naming the file, the section path and the line range."""
    tail = ("  ·  lines %d–%d" % rng) if rng else ""
    budget = max(10, w - 5)

    def width_of(lbl, cr):
        return text_width(lbl + ("  ›  " + " › ".join(cr) if cr else "") + tail)

    lbl, cr = label, list(crumbs or [])
    if width_of(lbl, cr) > budget and len(cr) > 1:
        cr = ["…", cr[-1]]
    if width_of(lbl, cr) > budget:
        lbl = os.path.basename(label)
    if width_of(lbl, cr) > budget and cr:
        fixed = width_of(lbl, cr[:-1] + [""])
        cr = cr[:-1] + [clip(cr[-1], max(6, budget - fixed))]
    if width_of(lbl, cr) > budget:
        lbl = clip(lbl, max(6, budget - width_of("", cr)))
    dim = S("dim")
    runs = [("── ", dim), (lbl, dim)]
    if cr:
        runs.append(("  ›  ", dim))
        for i, c in enumerate(cr):
            if i:
                runs.append((" › ", dim))
            runs.append((c, PLAIN))
    if tail:
        runs.append((tail, dim))
    runs.append((" ", dim))
    rest = w - runs_width(runs)
    if rest > 0:
        runs.append(("─" * rest, dim))
    return [runs]


# ---------------------------------------------------------------- output

def terminal_size():
    for fd in (1, 2, 0):
        try:
            sz = os.get_terminal_size(fd)
            if sz.columns > 0:
                return max(20, sz.columns), max(5, sz.lines)
        except OSError:
            continue
    try:
        cols = int(os.environ.get("COLUMNS", "0"))
    except ValueError:
        cols = 0
    return (max(20, cols) if cols else 100), 40


def layout(cols, width_arg):
    """(margin, text width, table and code width)."""
    if width_arg:
        w = max(20, width_arg)
        return (2 if w + 4 <= cols else 0), w, w
    margin = 2 if cols >= 60 else (1 if cols >= 40 else 0)
    usable = cols - 2 * margin
    w = min(usable, MAX_TEXT_WIDTH)
    return margin, w, max(w, usable)


def less_prompt(title):
    esc = "".join("\\" + c if c in "\\%?:." else c for c in title)
    return "-Ps" + esc + "   ?e(end):?pb%pb\\%..   q closes, / searches"


def page(text, title, stay):
    """Show text in less. stay=True keeps less open even when the text fits (the pane case)."""
    opts = ["-R", "-i", "-K", less_prompt(title)]
    opts += ["-+F", "-+E", "-+e"] if stay else ["-F"]
    env = dict(os.environ)
    env["LESSCHARSET"] = "utf-8"
    try:
        p = subprocess.Popen(["less"] + opts, stdin=subprocess.PIPE, env=env)
    except OSError:
        write_out(text)
        if stay:
            try:
                input("(press Return to close)")
            except (EOFError, KeyboardInterrupt):
                pass
        return
    try:
        p.stdin.write(text.encode("utf-8", "replace"))
        p.stdin.close()
    except (BrokenPipeError, OSError):
        pass
    while True:
        try:
            p.wait()
            break
        except KeyboardInterrupt:
            continue


def write_out(text):
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except BrokenPipeError:
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except OSError:
            pass


def list_markdown(folder, painter):
    """List the Markdown files in folder, or in the working folder when folder is None."""
    if folder is None or os.path.normpath(folder) == os.curdir:
        try:
            here = os.getcwd()
        except OSError as e:  # the working folder has been removed
            warn("%s: cannot read the folder you are in (%s); name a Markdown file" % (PROG, e.strerror or e))
            return 1
        folder = here if folder is None else folder
    try:
        names = [f for f in os.listdir(folder) if f.lower().endswith((".md", ".markdown", ".mdx"))]
    except OSError as e:
        warn("%s: %s" % (PROG, e))
        return 1
    paths = sorted((os.path.join(folder, f) for f in names), key=lambda p: -os.path.getmtime(p))
    if not paths:
        print("No Markdown files in %s. Try: %s FILE.md" % (pretty_path(folder), PROG))
        return 0
    for p in paths[:60]:
        title = ""
        try:
            with open(p, encoding="utf-8-sig", errors="replace") as fh:  # -sig drops a byte order mark
                for _ in range(80):
                    ln = fh.readline()
                    if not ln:
                        break
                    m = ATX_RE.match(visible(ln.rstrip("\n")))  # read as Doc reads its lines
                    if m and m.group(2):
                        title = plain_inline(m.group(2))
                        break
        except OSError:
            pass
        print(painter.paint([(visible_name(os.path.basename(p)), S("bold")), ("  " + title, S("dim"))]))
    if len(paths) > 60:
        print("... and %d more" % (len(paths) - 60))
    return 0


def lclip(text, width):
    """Keep the end of text (the useful part of a path) within width."""
    if text_width(text) <= width:
        return text
    out = []
    used = 1
    for ch in reversed(text):
        c = char_width(ch)
        if used + c > width:
            break
        out.append(ch)
        used += c
    return "…" + "".join(reversed(out))


def toc_runs(doc, width=None):
    """The outline as lines of runs. With a width, titles are cut so each line fits."""
    secs = doc.sections
    head = "  %d lines" % len(doc.lines)
    label = lclip(doc.label, width - text_width(head)) if width else doc.label
    out = [[(label, S("bold")), (head, S("dim"))]]
    if not secs:
        out.append([("  (no headings)", S("dim"))])
        return out

    def entry(lead, num, title, style, s):
        rng = "  L%d-%d" % (s["start"] + 1, s["end_trim"])
        if width:
            room = width - text_width(lead) - (text_width(num) + 2 if num else 0) - text_width(rng)
            title = clip(title, max(8, room))
        runs = [(lead, PLAIN)]
        if num:
            runs += [(num, S("bullet")), ("  ", PLAIN)]
        return runs + [(title, style), (rng, S("dim"))]

    if doc.title_sec:
        out.append(entry("  ", "", doc.title_sec["title"], S("h2"), doc.title_sec))
    for s in secs:
        if s is doc.title_sec:
            continue
        depth = s["num"].count(".")
        num = "" if doc.self_numbered else s["num"]
        out.append(entry("  " + "  " * depth, num, s["title"], S("bold") if depth == 0 else PLAIN, s))
    return out


def toc_output(doc, painter, as_json):
    if as_json:
        text = json.dumps({
            "file": doc.path, "lines": len(doc.lines),
            "title": doc.title_sec["title"] if doc.title_sec else None,
            "numbered_by": "document" if doc.self_numbered else "md-render",
            "sections": [{"num": s["key"], "level": s["level"], "title": s["title"],
                          "path": " › ".join(s["path"]),
                          "start": s["start"] + 1, "end": s["end_trim"]} for s in doc.sections],
        }, ensure_ascii=False)
        # JSON escapes C0 controls itself but leaves DEL, C1 controls and lone surrogates (bytes
        # that are not UTF-8), which a file name can hold, as they are. Escaped too, "file" still
        # names the file exactly.
        return re.sub("[\x7f-\x9f\ud800-\udfff]", lambda m: "\\u%04x" % ord(m.group()), text)
    width = terminal_size()[0] - 1 if sys.stdout.isatty() else None
    return "\n".join(painter.paint(r) for r in toc_runs(doc, width))


# ---------------------------------------------------------------- pane viewer

class Viewer:
    """A small full-screen pager for the Markdown pane. Unlike less it re-renders the Markdown
    whenever the pane is resized, keeping the same place in the text."""

    HELP = ["j k  ↑ ↓   one line        space  b   one page",
            "d u        half a page     g  G       top, end",
            "/          search          n  N       next, previous match",
            "Esc        clear search    q          close this pane"]

    def __init__(self, build, title):
        self.build = build  # build(cols, search) -> [(painted, plain, anchor)]
        self.title = title
        self.search = None
        self.match = -1
        self.top = 0
        self.lines = []
        self.cols, self.rows = 80, 24
        self.resized = True
        self.msg = ""
        self.overlay = []
        self.queue = []
        self.fd = sys.stdin.fileno()
        self.out = sys.stdout.fileno()

    # -- layout
    def measure(self):
        try:
            sz = os.get_terminal_size(self.out)
            return max(20, sz.columns), max(3, sz.lines)
        except OSError:
            return 80, 24

    def relayout(self):
        keep = None
        if self.lines:
            i = min(self.top, len(self.lines) - 1)
            anchor = self.lines[i][2]
            first = i
            while first > 0 and self.lines[first - 1][2] == anchor:
                first -= 1
            keep = (anchor, i - first)
        self.cols, self.rows = self.measure()
        self.lines = self.build(self.cols, self.search)
        if keep:
            idx = [k for k, ln in enumerate(self.lines) if ln[2] == keep[0]]
            if idx:
                self.top = idx[0] + min(keep[1], len(idx) - 1)
        self.clamp()

    @property
    def body(self):
        return max(1, self.rows - 1)

    def clamp(self):
        self.top = max(0, min(self.top, max(0, len(self.lines) - self.body)))

    # -- drawing
    def status(self):
        total = len(self.lines)
        if total <= self.body:
            pos = "all"
        elif self.top == 0:
            pos = "top"
        elif self.top >= total - self.body:
            pos = "end"
        else:
            pos = "%d%%" % (100 * (self.top + self.body) // total)
        left = " %s  %s" % (self.title, pos)
        if self.search:
            left += "  /" + self.search
        right = self.msg or "q close  / search  ? keys"
        room = self.cols - text_width(left) - 2
        if text_width(right) > room:
            right = clip(right, max(0, room)) if room > 8 else ""
        left = clip(left, self.cols - 1)
        gap = max(1, self.cols - text_width(left) - text_width(right) - 1)
        return "\x1b[7m" + left + " " * gap + right + " \x1b[0m"

    def draw(self):
        buf = ["\x1b[?2026h"]
        for r in range(self.body):
            i = self.top + r
            buf.append("\x1b[%d;1H\x1b[0m\x1b[2K" % (r + 1))
            if i < len(self.lines):
                buf.append(self.lines[i][0])
        if self.overlay:
            first = max(1, self.body - len(self.overlay) + 1)
            width = min(self.cols, max(text_width(x) for x in self.overlay) + 4)
            for k, text in enumerate(self.overlay):
                cell = " " + clip(text, width - 2)
                cell += " " * max(0, width - text_width(cell))
                buf.append("\x1b[%d;1H\x1b[0m\x1b[2K\x1b[7m%s\x1b[0m" % (first + k, cell))
        buf.append("\x1b[%d;1H\x1b[0m\x1b[2K" % self.rows)
        buf.append(self.status())
        buf.append("\x1b[?2026l")
        self.write("".join(buf))

    def write(self, s):
        data = s.encode("utf-8", "replace")
        while data:
            try:
                n = os.write(self.out, data)
            except InterruptedError:
                continue
            data = data[n:]

    # -- input
    def keys(self, data):
        s = data.decode("utf-8", "replace")
        i = 0
        while i < len(s):
            if s[i] == "\x1b" and i + 1 < len(s) and s[i + 1] in "[O":
                j = i + 2
                if s[i + 1] == "[":
                    while j < len(s) and not ("\x40" <= s[j] <= "\x7e"):
                        j += 1
                yield s[i:j + 1]
                i = j + 1
            else:
                yield s[i]
                i += 1

    def next_key(self, timeout):
        """The next key, or None if none came within timeout seconds."""
        if not self.queue:
            import select
            try:
                ready, _, _ = select.select([self.fd], [], [], timeout)
            except InterruptedError:
                return None
            if not ready:
                return None
            try:
                data = os.read(self.fd, 1024)
            except InterruptedError:
                return None
            if not data:
                raise EOFError
            self.queue.extend(self.keys(data))
        return self.queue.pop(0) if self.queue else None

    def prompt(self):
        typed = ""
        while True:
            if self.resized:
                self.resized = False
                self.relayout()
                self.draw()
            self.write("\x1b[%d;1H\x1b[0m\x1b[2K/%s\x1b[?25h" % (self.rows, typed))
            k = self.next_key(0.25)
            if k is None:
                continue
            if k in ("\r", "\n"):
                self.write("\x1b[?25l")
                return typed
            if k in ("\x1b", "\x03", "\x07"):
                self.write("\x1b[?25l")
                return None
            if k in ("\x7f", "\x08"):
                typed = typed[:-1]
            elif len(k) == 1 and k >= " " and not CONTROL_RE.match(k):  # a pasted C1 control is not text
                typed += k

    def matches(self):
        if not self.search:
            return []
        t = self.search.lower()
        return [k for k, ln in enumerate(self.lines) if t in ln[1].lower()]

    def goto_match(self, forward=True, start=None):
        found = self.matches()
        if not found:
            self.msg = "not found: " + (self.search or "")
            return
        ref = self.match if start is None else start
        if forward:
            nxt = [k for k in found if k > ref]
            k = nxt[0] if nxt else found[0]
        else:
            prv = [k for k in found if k < ref]
            k = prv[-1] if prv else found[-1]
        if (forward and not [x for x in found if x > ref]) or (not forward and not [x for x in found if x < ref]):
            self.msg = "wrapped"
        self.match = k
        self.top = max(0, k - 2)
        self.clamp()

    def act(self, k):
        page = max(1, self.body - 1)
        half = max(1, self.body // 2)
        self.msg = ""
        if self.overlay:
            self.overlay = []
            if k in ("?", "h", "\x1b"):
                return True
        if k in ("q", "Q", "\x03"):
            return False
        if k in ("j", "\x1b[B", "\x1bOB", "\x0e", "\x05", "\r", "\n"):
            self.top += 1
        elif k in ("k", "\x1b[A", "\x1bOA", "\x10", "\x19"):
            self.top -= 1
        elif k in (" ", "f", "\x1b[6~", "\x06", "\x16"):
            self.top += page
        elif k in ("b", "\x1b[5~", "\x02"):
            self.top -= page
        elif k in ("d", "\x04"):
            self.top += half
        elif k in ("u", "\x15"):
            self.top -= half
        elif k in ("g", "<", "\x1b[H", "\x1b[1~", "\x1bOH", "\x1b[7~"):
            self.top = 0
        elif k in ("G", ">", "\x1b[F", "\x1b[4~", "\x1bOF", "\x1b[8~"):
            self.top = len(self.lines)
        elif k == "/":
            term = self.prompt()
            if term is not None:
                self.search = term.strip() or None
                self.relayout()
                if self.search:
                    self.goto_match(True, start=self.top - 1)
        elif k == "n" and self.search:
            self.goto_match(True)
        elif k == "N" and self.search:
            self.goto_match(False)
        elif k == "\x1b":
            if self.search:
                self.search = None
                self.relayout()
        elif k in ("?", "h"):
            self.overlay = list(self.HELP)
        elif k in ("r", "\x0c"):
            self.relayout()
        self.clamp()
        return True

    def run(self):
        import signal
        import termios
        old = termios.tcgetattr(self.fd)
        new = termios.tcgetattr(self.fd)
        new[0] &= ~(termios.IXON | termios.ICRNL)
        new[3] &= ~(termios.ICANON | termios.ECHO | termios.ISIG | termios.IEXTEN)
        new[6][termios.VMIN] = 1
        new[6][termios.VTIME] = 0

        def on_winch(signum, frame):
            self.resized = True

        prev = signal.signal(signal.SIGWINCH, on_winch)
        termios.tcsetattr(self.fd, termios.TCSANOW, new)
        self.write("\x1b[?1049h\x1b[?25l\x1b[?7l")
        try:
            while True:
                if self.resized:
                    self.resized = False
                    self.relayout()
                    self.draw()
                try:
                    k = self.next_key(0.25)
                    if k is None:
                        continue
                    if not self.act(k):
                        break
                except EOFError:
                    break
                if not self.queue:
                    self.draw()
        finally:
            self.write("\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l")
            termios.tcsetattr(self.fd, termios.TCSANOW, old)
            signal.signal(signal.SIGWINCH, prev)


# ---------------------------------------------------------------- panes (tmux and Rex)
# The pane beside this one comes from tmux or from Rex. Each pane remembers the Markdown pane it
# opened last in a small state file, so a new --pane call replaces it and --close can close it.

PANE_LABEL = "md · "
TMUX_PANE_ID_RE = re.compile(r"%\d+")


def pane_backend():
    """The terminal that can open a pane here and the pane to split beside: ("tmux", $TMUX_PANE),
    ("rex", $REX_BLOCK) or (None, None). tmux comes first because tmux can run inside a Rex pane,
    and the innermost one is where you are. Windows gets neither, because the viewer needs a Unix
    terminal, even under the tmux of MSYS2 or Cygwin."""
    if os.name == "nt":
        return None, None
    pane = os.environ.get("TMUX_PANE")
    if os.environ.get("TMUX") and pane and shutil.which("tmux"):
        return "tmux", pane
    block = os.environ.get("REX_BLOCK")
    if block and shutil.which("rex"):
        return "rex", block
    return None, None


def rex(cmd, timeout=20):
    try:
        p = subprocess.run(["rex"] + cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise TimeoutError("rex %s did not answer within %d seconds" % (cmd[0], timeout)) from None
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip() or "rex %s failed" % cmd[0])
    return p.stdout


def tmux(cmd, timeout=20):
    """Run a tmux command and return what it prints. Plain tmux commands talk to the server
    named in $TMUX, the one this pane belongs to."""
    try:
        p = subprocess.run(["tmux"] + cmd, capture_output=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise TimeoutError("tmux %s did not answer within %d seconds" % (cmd[0], timeout)) from None
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip() or "tmux %s failed" % cmd[0])
    return p.stdout


def pane_state_file(anchor):
    return os.path.join(CACHE, "pane-" + hashlib.sha1(anchor.encode()).hexdigest()[:12])


def pane_key(backend, anchor):
    """The name the state file of an anchor pane is hashed from. Rex keeps its block id. A tmux
    pane id is unique only within its server, and a restarted server hands out the same ids
    again, so it is joined to the server's socket path and process id, the first two comma
    fields of $TMUX."""
    if backend == "tmux":
        fields = os.environ.get("TMUX", "").split(",")
        return "tmux:%s:%s:%s" % (fields[0], fields[1] if len(fields) > 1 else "", anchor)
    return anchor


def pane_command(args, targets):
    """The command the new pane runs: this script with --in-pane and the same choices. A value
    that starts with - goes as --option=value, so the pane does not read it as an option."""
    def opt(flag, name, value):
        return ["--%s=%s" % (name, value)] if value.startswith("-") else [flag, value]

    cmd = [sys.executable, SCRIPT, "--in-pane"] + targets
    for s in args.section:
        cmd += opt("-s", "section", s)
    for r in args.lines:
        cmd += opt("-l", "lines", r)
    if args.query:
        cmd += opt("-q", "query", args.query) + ["-n", str(args.top)]
    for h in args.hl:
        cmd += opt("--hl", "hl", h)
    if args.toc:
        cmd.append("--toc")
    if args.width:
        cmd += ["-w", str(args.width)]
    if args.urls:
        cmd.append("--urls")
    if args.raw:
        cmd.append("--raw")
    if args.title:
        cmd += opt("--title", "title", args.title)
    # The pane starts with the environment of tmux or Rex, not this one, so NO_COLOR and
    # --color travel as an option.
    color = "never" if args.color == "auto" and os.environ.get("NO_COLOR") else args.color
    if color != "auto":
        cmd.append("--color=" + color)
    return cmd


def sh_quote(arg):
    """arg in single quotes, for any POSIX shell. shlex.quote leaves a word such as =ls bare,
    and zsh, often the default-shell tmux runs commands with, turns a bare =word into a path."""
    return "'" + arg.replace("'", "'\"'\"'") + "'"


def tmux_dir(path):
    """path as a tmux -c value. tmux expands #{...} formats in it, and an argument that ends in ;
    ends the tmux command, so # is doubled and a final ; is escaped."""
    path = path.replace("#", "##")
    return path[:-1] + "\\;" if path.endswith(";") else path


def tmux_split_argv(anchor, direction, ratio, cwd, no_focus, command, old_size=False):
    """The tmux arguments that open a pane on one side of the anchor pane, with ratio percent of
    its space, starting in cwd and running command (one shell string). -P -F prints the new
    pane's id. -d keeps the focus where it is. old_size gives the size as -p PCT, for tmux before
    3.1, which rejects -l PCT%."""
    argv = ["split-window", "-t", anchor, "-h" if direction in ("right", "left") else "-v"]
    if direction in ("left", "above"):
        argv.append("-b")
    argv += ["-p", str(ratio)] if old_size else ["-l", "%d%%" % ratio]
    argv += ["-c", tmux_dir(cwd), "-P", "-F", "#{pane_id}"]
    if no_focus:
        argv.append("-d")
    return argv + [command]


def rex_close_old(anchor):
    try:
        with open(pane_state_file(anchor)) as fh:
            old = fh.read().strip()
    except OSError:
        return None
    if not old:
        return None
    try:
        info = json.loads(rex(["block", "inspect", old, "--json"], timeout=10))
        if str(info.get("block", {}).get("label", "")).startswith(PANE_LABEL):
            rex(["block", "close", old], timeout=10)
            return old
    except Exception:
        pass
    return None


def tmux_close_old(anchor):
    """Close the pane only if it still runs this script (its start command has --in-pane), so a
    pane id that tmux has since given to another pane is left alone. A missing pane is gone."""
    try:
        with open(pane_state_file(pane_key("tmux", anchor))) as fh:
            old = fh.read().strip()
    except OSError:
        return None
    if not TMUX_PANE_ID_RE.fullmatch(old) or old == anchor:
        return None
    try:
        start = tmux(["display-message", "-p", "-t", old, "#{pane_start_command}"], timeout=10)
        if "--in-pane" in start:
            tmux(["kill-pane", "-t", old], timeout=10)
            return old
    except Exception:
        pass
    return None


def close_old_pane(anchor):
    """Close the Markdown pane this pane opened last, if it is still there. Returns its id or None.
    anchor is the pane pane_backend() names."""
    backend = pane_backend()[0]
    if backend == "tmux":
        return tmux_close_old(anchor)
    if backend == "rex":
        return rex_close_old(anchor)
    return None


def anchor_columns(anchor):
    """The width of the anchor pane in columns, or 0 when it cannot be read."""
    backend = pane_backend()[0]
    try:
        if backend == "tmux":
            return int(tmux(["display-message", "-p", "-t", anchor, "#{pane_width}"], timeout=10).strip() or 0)
        if backend == "rex":
            return int(json.loads(rex(["block", "call", "-b", anchor, "size"], timeout=10)).get("columns") or 0)
    except Exception:
        pass
    return 0


def working_folder():
    """The folder md-render runs in, or the home folder when that one has been removed."""
    try:
        return os.getcwd()
    except OSError:
        return os.path.expanduser("~")


def rex_open(anchor, direction, ratio, label, no_focus, cmd):
    """Open the pane with rex split. Returns its block id, or None after saying why."""
    split = ["split", "-b", anchor, "--split", direction, "--ratio", str(ratio),
             "--label", label, "-c", working_folder(), "--json"]
    if no_focus:
        split.append("--focus=false")
    try:
        res = json.loads(rex(split + ["--"] + cmd))
    except Exception as e:
        warn("%s: could not open a Rex pane (%s); showing it here instead" % (PROG, e))
        return None
    ids = res.get("block_ids") if isinstance(res, dict) else None
    if not (isinstance(ids, list) and ids and isinstance(ids[0], str) and ids[0]):
        warn("%s: rex did not report the new pane's id; showing it here instead" % PROG)
        return None
    return ids[0]


def tmux_open(anchor, direction, ratio, no_focus, cmd):
    """Open the pane with tmux split-window. Returns its pane id, or None after saying why."""
    command = "exec " + " ".join(sh_quote(a) for a in cmd)
    cwd = working_folder()
    try:
        try:
            out = tmux(tmux_split_argv(anchor, direction, ratio, cwd, no_focus, command))
        except RuntimeError:  # tmux before 3.1 takes the size only as -p PCT
            out = tmux(tmux_split_argv(anchor, direction, ratio, cwd, no_focus, command, old_size=True))
    except Exception as e:
        warn("%s: could not open a tmux pane (%s); showing it here instead" % (PROG, e))
        return None
    # -P -F prints the id on a line of its own; anything else on stdout is not the id.
    pane = next((ln.strip() for ln in out.splitlines() if TMUX_PANE_ID_RE.fullmatch(ln.strip())), None)
    if not pane:
        warn("%s: tmux did not print the new pane's id; showing it here instead" % PROG)
        return None
    return pane


def make_cache():
    """Create the cache folder, readable by this user only. False when that is not possible,
    for example in a sandbox or with a read-only home folder."""
    try:
        os.makedirs(CACHE, mode=0o700, exist_ok=True)
        return True
    except OSError:
        return False


def save_private(path, text):
    """Write text to path, readable by this user only. False when it cannot be written."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    except OSError:
        return False
    try:
        with open(fd, "w", encoding="utf-8") as fh:
            if hasattr(os, "fchmod"):
                os.fchmod(fh.fileno(), 0o600)  # a copy from an older version may be readable by all
            fh.write(text)
        return True
    except OSError:
        return False


def open_pane(args, docs, stdin_text):
    """Show the parts in a new pane beside this one. Returns (pane id, side), or None after a
    note on stderr, and then the caller prints the parts in place."""
    backend, anchor = pane_backend()
    if not backend:
        warn("%s: --pane needs tmux or Rex; showing it here instead" % PROG)
        return None
    key = pane_key(backend, anchor)
    cached = make_cache()
    targets = []
    for doc, sel, rng in docs:
        if doc.path == "-":  # the pane reads piped text from a copy, one per anchor pane
            base = pane_state_file(key) + ".md"
            if not (cached and save_private(base, stdin_text or "")):
                warn("%s: could not save standard input for the pane in %s; showing it here instead"
                     % (PROG, CACHE))
                return None
            args.title = args.title or "stdin"
        else:
            base = doc.path
        targets.append(base + ("#" + sel if sel else "") + (":" + rng if rng else ""))
    names = sorted({os.path.basename(d.label) for d, _, _ in docs})
    label = PANE_LABEL + (names[0] if len(names) == 1 else "%d files" % len(names))
    cmd = pane_command(args, targets)
    close_old_pane(anchor)
    direction = args.split
    if direction == "auto":
        cols = anchor_columns(anchor)
        direction = "below" if 0 < cols < 120 else "right"
    ratio = max(10, min(90, args.ratio))
    if backend == "tmux":
        pane = tmux_open(anchor, direction, ratio, args.no_focus, cmd)
    else:
        pane = rex_open(anchor, direction, ratio, label, args.no_focus, cmd)
    if pane is None:
        return None
    try:
        with open(pane_state_file(key), "w") as fh:
            fh.write(pane)
    except OSError:
        warn("%s: could not note pane %s in %s, so --close and the next --pane will not find it"
             % (PROG, pane, CACHE))
    return pane, direction


# ---------------------------------------------------------------- main

class Parser(argparse.ArgumentParser):
    def error(self, message):
        # "unrecognized arguments: ..." quotes the command line as typed. Only the message is
        # changed, so the usage line above it keeps any color argparse gives it.
        super().error(visible(message))


def build_parser():
    # The examples block of the module docstring: from "Examples:" to the first blank line.
    examples = (__doc__ or "").partition("Examples:")[2].split("\n\n", 1)[0].rstrip()
    ap = Parser(
        prog=PROG, formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Render Markdown in the terminal: a whole file, or only the parts you ask for.",
        epilog="examples:" + examples if examples else None)
    ap.add_argument("files", nargs="*", metavar="FILE",
                    help="Markdown file; add #Heading or :120-180 to pick a part; - reads standard input")
    ap.add_argument("-s", "--section", action="append", default=[], metavar="TEXT",
                    help="section by heading text, number, or 'Parent > Child' (repeatable)")
    ap.add_argument("-q", "--query", metavar="WORDS", help="show the sections that best match these words")
    ap.add_argument("-n", "--top", type=int, default=3, metavar="N", help="how many sections -q shows (3)")
    ap.add_argument("-l", "--lines", action="append", default=[], metavar="A-B",
                    help="line range, widened to whole tables and code blocks (repeatable)")
    ap.add_argument("-t", "--toc", action="store_true", help="print the outline with section numbers")
    ap.add_argument("--json", action="store_true", help="print the outline as JSON (implies --toc)")
    ap.add_argument("--hl", action="append", default=[], metavar="WORD", help="highlight a word (repeatable)")
    ap.add_argument("-w", "--width", type=int, metavar="N", help="text width (default 100, or MD_WIDTH)")
    ap.add_argument("--pager", dest="pager", action="store_const", const="always", help="always page")
    ap.add_argument("-P", "--no-pager", dest="pager", action="store_const", const="never", help="never page")
    ap.add_argument("--pane", action="store_true", help="show it in a pane beside this one (tmux or Rex); q closes it")
    ap.add_argument("--no-focus", action="store_true", help="with --pane, keep the cursor where it is")
    ap.add_argument("--split", choices=["auto", "right", "below", "left", "above"], default="auto",
                    help="with --pane, where the pane goes (auto: right, or below a narrow pane)")
    ap.add_argument("--ratio", type=int, default=50, metavar="PCT", help="with --pane, its share of the space")
    ap.add_argument("--close", action="store_true", help="close the Markdown pane this pane opened")
    ap.add_argument("--raw", action="store_true", help="print the selected Markdown source, unrendered")
    ap.add_argument("--urls", action="store_true", help="print link addresses after link text (on without color)")
    ap.add_argument("--color", choices=["auto", "always", "never"], default="auto")
    ap.add_argument("--title", help=argparse.SUPPRESS)
    ap.add_argument("--in-pane", action="store_true", help=argparse.SUPPRESS)
    return ap


def describe(doc, a, b, crumbs, whole):
    text = doc.label
    if crumbs:
        text += " › " + " › ".join(crumbs)
    if not whole:
        text += " · lines %d–%d" % (a + 1, doc.trim_end(a, b))
    return text


def read_stdin():
    """Standard input as text, read the way files are: UTF-8, with bytes that are not UTF-8
    shown as U+FFFD instead of stopping the program."""
    raw = getattr(sys.stdin, "buffer", None)
    if raw is None:
        return sys.stdin.read()
    return raw.read().decode("utf-8", "replace")


def run(argv):
    args = build_parser().parse_args(argv)
    args.top = max(1, args.top)
    if args.json:
        args.toc = True
    if args.close:
        backend, anchor = pane_backend()
        closed = close_old_pane(anchor) if backend else None
        print("%s: closed the Markdown pane %s" % (PROG, visible(closed)) if closed
              else "%s: no Markdown pane is open" % PROG)
        return 0
    tty = sys.stdout.isatty()
    color = args.color == "always" or (args.color == "auto" and tty and not os.environ.get("NO_COLOR")
                                       and os.environ.get("TERM") != "dumb")
    if color and os.name == "nt":
        os.system("")
    painter = Painter(color, links=color)
    show_urls = args.urls or not color
    if not args.files:
        if sys.stdin.isatty():
            if args.section or args.lines or args.query or args.toc or args.pane or args.raw:
                warn("%s: name a Markdown file, for example: %s notes.md -s Results" % (PROG, PROG))
                return 2
            return list_markdown(None, painter)
        args.files = ["-"]

    stdin_text = None
    docs = []
    errors = []
    for f in args.files:
        path, sel, rng = split_target(f)
        if path == "-":
            if stdin_text is None:
                stdin_text = read_stdin()
            docs.append((Doc("-", stdin_text, args.title or "stdin"), sel, rng))
            continue
        if os.path.isdir(path):
            if args.pane or len(args.files) > 1:
                errors.append("%s: %s is a folder; name a file in it" % (PROG, pretty_path(path)))
                continue
            return list_markdown(path, painter)
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError as e:
            errors.append("%s: %s: %s" % (PROG, f, e.strerror or e))
            continue
        docs.append((Doc(os.path.abspath(path), text, args.title or pretty_path(path)), sel, rng))

    choosing = bool(args.section or args.lines or args.query)
    if args.toc and not (args.pane or args.in_pane) and (args.json or not (choosing or any(s or r for _, s, r in docs))):
        for doc, _, _ in docs:
            print(toc_output(doc, painter, args.json))
        for e in errors:
            warn(e)
        return 1 if errors and not docs else 0

    terms = query_terms(args.query) if args.query else []

    parts = []  # (doc, start, end, crumbs, whole)
    for doc, sel, rng in docs:
        picked = []
        for q in ([sel] if sel else []) + list(args.section):
            hits = doc.find_sections(q)
            if not hits:
                sug = doc.suggestions(q)
                msg = "%s: no section in %s matches %r" % (PROG, doc.label, q)
                if sug:
                    msg += "; close: " + ", ".join(repr(x) for x in sug)
                msg += " (%s %s --toc lists them)" % (PROG, shlex.quote(doc.label) if doc.path != "-" else "-")
                errors.append(msg)
            picked += [(s["start"], s["end"], s["path"]) for s in hits]
        for r in ([rng] if rng else []) + list(args.lines):
            try:
                a, b, single = parse_range(r, max(1, len(doc.lines)))
            except ValueError as e:
                errors.append("%s: %s" % (PROG, e))
                continue
            a, b = doc.paragraph_at(a) if single else doc.snap(a, b)
            picked.append((a, b, doc.crumbs_at(a)))
        if terms:
            hits = doc.query_parts(terms, args.top)
            if not hits:
                errors.append("%s: nothing in %s mentions %s" % (PROG, doc.label, " or ".join(repr(t) for t in terms)))
            picked += hits
        if not (sel or rng or choosing):
            if not args.toc:
                parts.append((doc, 0, len(doc.lines), None, True))
            continue
        for a, b, crumbs in dedupe(picked):
            parts.append((doc, a, b, crumbs, False))
    if args.query and not terms and docs:  # query_terms skips common words and single letters
        if re.search(r"\w", args.query):
            errors.append("%s: -q %r has only common words or single letters; try a more specific word"
                          % (PROG, args.query))
        else:
            errors.append("%s: -q %r has no words to look for" % (PROG, args.query))

    for e in errors:
        warn(e)
    if not parts and not args.toc:
        return 2 if errors else 0
    if not docs:  # --toc, but no file could be read: no outline to show, here or in a pane
        return 1

    if args.pane and not args.in_pane:
        opened = open_pane(args, docs, stdin_text)
        if opened:
            pane, direction = opened
            where = {"right": "on the right", "left": "on the left", "below": "below", "above": "above"}[direction]
            print("%s: opened %s %s (q in it closes it), showing:" % (PROG, visible(pane), where))
            if args.toc and not parts:
                print("  outline of " + ", ".join(d.label for d, _, _ in docs))
            for doc, a, b, crumbs, whole in parts:
                print("  " + describe(doc, a, b, crumbs, whole))
            return 0

    if args.raw and not args.in_pane:
        text = "\n\n".join("\n".join(doc.source[a:b]).rstrip("\n") for doc, a, b, _, _ in parts) + "\n"
        # Into a pipe or a file every character is kept, so --raw > part.md copies it exactly.
        write_out(visible(text) if tty else text)
        return 0

    title = os.path.basename(parts[0][0].label) if parts else "outline"
    base_words = list(args.hl) + terms

    def build(cols, search=None):
        return compose(docs, parts, args, painter, cols, make_hl(base_words, search), show_urls)

    if args.in_pane and sys.stdin.isatty() and sys.stdout.isatty():
        Viewer(build, title).run()
        return 0
    cols, rows = terminal_size()
    lines = build(cols)
    text = "\n".join(ln[0] if color else ln[0].rstrip() for ln in lines) + "\n"
    if args.in_pane:
        page(text, title, stay=True)
    elif tty and args.pager != "never" and (args.pager == "always" or len(lines) > rows - 1):
        page(text, title, stay=False)
    else:
        write_out(text)
    return 0


def make_hl(words, search=None):
    pats = sorted({re.escape(visible(wd)) for wd in words if wd.strip()}, key=len, reverse=True)
    alts = []
    if pats:
        alts.append(r"(?<!\w)(?:" + "|".join(pats) + ")")
    if search:
        alts.append(re.escape(search))
    return re.compile("|".join(alts), re.I) if alts else None


def compose(docs, parts, args, painter, cols, hl, show_urls):
    """Rendered lines as (painted, plain, anchor). The anchor names the block a line came from,
    so the viewer can keep its place when the width changes."""
    margin, w, wide = layout(cols, args.width)
    pad = " " * margin
    out = []

    def emit(runs, anchor):
        if runs:
            out.append((pad + painter.paint(runs), pad + runs_text(runs), anchor))
        else:
            out.append(("", "", anchor))

    if args.toc:
        for di, (doc, _, _) in enumerate(docs):
            if di:
                emit([], ("toc", di))
            for runs in toc_runs(doc, wide):
                emit(runs, ("toc", di))
    multi_doc = len({id(p[0]) for p in parts}) > 1
    for pi, (doc, a, b, crumbs, whole) in enumerate(parts):
        if out:
            emit([], (pi, -1))
        if not whole or multi_doc or args.in_pane:
            rng = None if whole else (a + 1, doc.trim_end(a, b))
            for ln in header_line(doc.label, crumbs, rng, w):
                emit(ln, (pi, -1))
            emit([], (pi, -1))
        if args.raw:  # the source as written: the terminal shows each tab, so chop counts its columns
            for k, src in enumerate(doc.source[a:b]):
                runs = [(visible(src), S("codetext"))] if src else []
                if hl is not None:
                    runs = highlight(runs, hl)
                for chunk in chop(runs, wide, margin) if runs else [[]]:
                    emit(chunk, (pi, k))
            continue
        ctx = Ctx(doc.refs, hl, show_urls)
        front = doc.front_end if a == 0 else 0
        first = True
        for bi, blk in enumerate(parse_blocks(doc.lines[a:b], doc.refs, front_len=front)):
            rendered = render_block(blk, ctx, w, wide, 0)
            if not rendered:
                continue
            if not first:
                emit([], (pi, bi))
            first = False
            for ln in rendered:
                emit(ln, (pi, bi))
    return out


def utf8_streams():
    """Read and write pipes and files as UTF-8. On Windows Python uses the ANSI code page for
    them, which has no box drawing characters, so redirected output would fail. The console
    itself is left alone; it already takes Unicode."""
    for stream, errors in ((sys.stdin, "replace"), (sys.stdout, "replace"), (sys.stderr, "backslashreplace")):
        try:
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors=errors)
        except (AttributeError, OSError, ValueError):
            pass


def main():
    if os.name == "nt":
        utf8_streams()
    in_pane = "--in-pane" in sys.argv[1:]
    try:
        code = run(sys.argv[1:])
    except KeyboardInterrupt:
        code = 130
    except SystemExit as e:  # argparse turned down the arguments; in a pane, keep that on screen too
        if not in_pane:
            raise
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except RecursionError:
        warn("%s: the Markdown nests too deeply to render (try --raw)" % PROG)
        code = 1
    except Exception as e:  # in a pane, keep the error on screen long enough to read
        if not in_pane:
            raise
        warn("%s: %s: %s" % (PROG, type(e).__name__, e))
        code = 1
    if in_pane and code not in (0, 130):
        try:
            input("\n(press Return to close)")
        except (EOFError, KeyboardInterrupt):
            pass
    sys.exit(code)


if __name__ == "__main__":
    main()
