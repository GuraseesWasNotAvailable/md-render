"""Helpers shared by the md-render tests. Standard library only.

The script under test is md_render.py at the top of the repo, or the file named by the
MD_RENDER_SCRIPT environment variable, so the same suite can check another copy of it.

Every run gets an environment without REX_BLOCK, TMUX and TMUX_PANE, so no test can open,
split or close a pane in the terminal the tests run in. NO_COLOR and MD_WIDTH are removed
too, so the results do not depend on the shell they were started from.
"""
import functools
import importlib.machinery
import importlib.util
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURES = os.path.join(HERE, "fixtures")
SCRIPT = os.path.abspath(os.environ.get("MD_RENDER_SCRIPT") or os.path.join(ROOT, "md_render.py"))

SCRUBBED = ("REX_BLOCK", "TMUX", "TMUX_PANE", "NO_COLOR", "MD_WIDTH")
TIMEOUT = 60
ESC = "\x1b"
SGR_RE = re.compile(r"\x1b\[[0-9;]*m")
OSC8_RE = re.compile(r"\x1b\]8;;([^\x1b]*)\x1b\\")


def fixture(name):
    """Absolute path of a file in tests/fixtures."""
    return os.path.join(FIXTURES, name)


def source_text(name):
    """A fixture as md-render reads it: UTF-8 with bad bytes replaced, no BOM, LF line ends."""
    with open(fixture(name), "rb") as fh:
        text = fh.read().decode("utf-8", "replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


def source_lines(name):
    """The fixture's lines, numbered from 0 (md-render numbers them from 1)."""
    lines = source_text(name).split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def find_line(name, text, start=0):
    """Index (from 0) of the first line at or after start that equals text."""
    lines = source_lines(name)
    for i in range(start, len(lines)):
        if lines[i] == text:
            return i
    raise AssertionError("%r has no line %r" % (name, text))


def clean_env(columns=None, extra=None):
    """os.environ without the pane and style variables, plus COLUMNS and any extra values.
    An extra value of None removes that variable."""
    env = {k: v for k, v in os.environ.items() if k.upper() not in SCRUBBED}
    if columns is not None:
        env["COLUMNS"] = str(columns)
    for key, value in (extra or {}).items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


def decode(data):
    text = data.decode("utf-8", "replace")
    if os.name == "nt":  # text mode on Windows writes \r\n for every \n
        text = text.replace("\r\n", "\n")
    return text


def run(args, stdin=None, columns=100, env_extra=None, cwd=None):
    """Run the script and return (exit code, stdout, stderr) as text.

    stdin is text (or bytes) to pipe in. Without it the script gets an empty stdin that is
    not a terminal, so it never waits for input or measures the terminal the tests run in.
    Output goes to pipes, so md-render prints plain text unless --color=always is given."""
    kwargs = {}
    if stdin is None:
        kwargs["stdin"] = subprocess.DEVNULL
    else:
        kwargs["input"] = stdin if isinstance(stdin, bytes) else stdin.encode("utf-8")
    proc = subprocess.run([sys.executable, SCRIPT] + [str(a) for a in args],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env=clean_env(columns, env_extra), cwd=cwd, timeout=TIMEOUT, **kwargs)
    return proc.returncode, decode(proc.stdout), decode(proc.stderr)


@functools.lru_cache(maxsize=None)
def _cached(args, stdin, columns, env_items):
    return run(list(args), stdin=stdin, columns=columns, env_extra=dict(env_items))


def cached_run(args, stdin=None, columns=100, env_extra=None):
    """run(), remembered for the whole test run. For checks that only read the output."""
    return _cached(tuple(args), stdin, columns, tuple(sorted((env_extra or {}).items())))


_module = None


def load_module():
    """Import the script under test as the module md_render, once per test run."""
    global _module
    if _module is None:
        loader = importlib.machinery.SourceFileLoader("md_render", SCRIPT)
        spec = importlib.util.spec_from_file_location("md_render", SCRIPT, loader=loader)
        module = importlib.util.module_from_spec(spec)
        saved = sys.modules.get("md_render")
        sys.modules["md_render"] = module
        try:
            loader.exec_module(module)
        except BaseException:
            if saved is None:
                sys.modules.pop("md_render", None)
            else:
                sys.modules["md_render"] = saved
            raise
        _module = module
    return _module


def has_tmux_backend():
    """True when the script under test has the tmux pane backend. Older copies of the script,
    from before the tmux backend, have none."""
    mod = load_module()
    if any("tmux" in name.lower() for name in vars(mod)):
        return True
    try:
        with open(SCRIPT, encoding="utf-8") as fh:
            return "TMUX_PANE" in fh.read()
    except OSError:
        return False


def width(text):
    """Display width in terminal columns, measured by the script's own text_width."""
    return load_module().text_width(text)


def cells(line):
    """The columns a terminal uses for a line printed from column 0: a tab moves to the next
    multiple of 8, and the script's own text_width measures everything between tabs."""
    col = 0
    for k, piece in enumerate(line.split("\t")):
        if k:
            col += 8 - col % 8
        col += width(piece)
    return col


def strip_sgr(text):
    return OSC8_RE.sub("", SGR_RE.sub("", text))


def codes_before(out, text):
    """The SGR codes, as a list such as ['1', '35'], of the escape right before text, or None."""
    m = re.search(r"\x1b\[([0-9;]*)m" + re.escape(text), out)
    return m.group(1).split(";") if m else None


def part_headers(out):
    """The dim '── file  ›  section  ·  lines A–B ──' line above each part of the output."""
    return [ln.strip() for ln in out.splitlines() if ln.lstrip().startswith("── ")]


def crumbs(header):
    """'Schedule › Freeze dates' from a part header, or '' when it names no section."""
    body = header.strip().strip("─").strip()
    if "  ›  " not in body:
        return ""
    return body.split("  ›  ", 1)[1].split("  ·  ", 1)[0].strip()


def line_range(header):
    """(first, last) line numbers named in a part header, or None."""
    m = re.search(r"lines (\d+)\D(\d+)", header)
    return (int(m.group(1)), int(m.group(2))) if m else None


def lines_after(out, text):
    """The output lines that follow the first line containing text."""
    lines = out.splitlines()
    for i, ln in enumerate(lines):
        if text in ln:
            return lines[i + 1:]
    raise AssertionError("no line contains %r in:\n%s" % (text, out))
