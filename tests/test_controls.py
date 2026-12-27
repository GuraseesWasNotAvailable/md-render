"""Control characters in a file, a file name or an argument show as symbols, so a file cannot
send commands to the terminal: set the window title, write the clipboard or clear the screen.

The documents are built here and piped in, not kept as fixtures, so that cat on a file in the
repo never sends them. The few tests that need files make them in a temporary folder.
"""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest

try:
    from . import support
except ImportError:  # run as plain modules: python -m unittest discover -s tests
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import support

ESC, BEL = "\x1b", "\x07"
TITLE = ESC + "]0;pwned" + BEL                                                 # sets the window title
CLIP = ESC + "]52;c;" + base64.b64encode(b"md-render").decode("ascii") + BEL   # writes the clipboard
CLEAR = ESC + "[2J" + ESC + "[31m"                                             # clears the screen, then red
SMALL = "\x00\x07\x08\x0b\x0c\x7f\x9b"                                         # NUL BEL BS VT FF DEL, C1 CSI
ALL = TITLE + CLIP + CLEAR + SMALL

CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # every control character but tab and newline
OWN = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;;([^\x1b\x07]*)\x1b\\")  # SGR, and the OSC 8 link pair

DOC = "\n".join([
    "---",
    "title: Front " + ALL,
    "---",
    "",
    "# Heading " + ALL,
    "",
    "Paragraph " + ALL + " text.",
    "",
    "- List item " + ALL,
    "",
    "| Name | Value |",
    "|------|-------|",
    "| Cell " + ALL + " | 1 |",
    "| Plain | 2 |",
    "",
    "A code span `Span " + ALL + "` here.",
    "",
    "```text",
    "Fenced " + ALL,
    "```",
    "",
    "A [link " + ESC + SMALL + " text](https://example.com/" + ALL + ") and a note[^n].",
    "",
    "[^n]: Footnote " + ALL,
    "",
    "<div>Html " + ALL + " block</div>",
    "",
    "> [!NOTE]",
    "> Alert " + ALL,
    "",
    "Entities &#x9d;0;title&#x9c; &#x90;q &#13;cr &#12;ff end.",
    "",
])

RAW = "# Raw " + ALL + "\n\nTab\there " + ALL + "\n\n## Part\n\nPart\ttext " + SMALL + "\n"

ENTITIES = "\n".join([  # &#x9d; decodes to the C1 control that starts a terminal command
    "# A &#x9d; B",
    "",
    "| Name | Value |",
    "|------|-------|",
    "| x&#x9d;&#x9d;&#x9d;&#x9d;y | 1 |",
    "| Plain | 2 |",
    "",
    "## (&#x9d;)",
    "",
    "Inside.",
    "",
    "## Other",
    "",
    "Outside.",
    "",
])


def shown(text):
    """text as md-render should show it: a C0 control as its control picture, DEL as ␡ and a C1
    control as �. Written out here rather than taken from the script under test."""
    out = []
    for ch in text:
        o = ord(ch)
        if o < 0x20 and ch not in "\t\n":
            out.append(chr(0x2400 + o))
        elif o == 0x7F:
            out.append("\u2421")
        elif 0x80 <= o < 0xA0:
            out.append("\ufffd")
        else:
            out.append(ch)
    return "".join(out)


def flat(out):
    return " ".join(out.split())


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


class RenderTest(unittest.TestCase):
    """One document with control characters in every kind of block."""

    @classmethod
    def setUpClass(cls):
        cls.code, cls.plain, cls.err = support.cached_run(["-", "--color=never"], stdin=DOC)
        cls.color = support.cached_run(["-", "--color=always"], stdin=DOC)[1]

    def test_plain_output_has_no_control_character(self):
        self.assertEqual((self.code, self.err), (0, ""))
        self.assertIsNone(CONTROL.search(self.plain), repr(self.plain))
        self.assertNotIn("\t", self.plain)

    def test_every_block_shows_the_symbols(self):
        text = flat(self.plain)
        for lead in ("title: Front ", "Heading ", "Paragraph ", "• List item ", "│ Cell ", "code span Span ",
                     "│ Fenced ", "[n]: Footnote ", "Html ", "│ Alert "):
            with self.subTest(block=lead):
                self.assertIn(lead + shown(ALL), text)
        self.assertIn("link " + shown(ESC + SMALL) + " text (https://example.com/" + shown(ALL) + ")", text)
        self.assertIn("│ Note", text)  # the alert is still an alert

    def test_entities_that_decode_to_control_characters_show_symbols(self):
        # &#x9d; and &#x90; decode to C1 controls, &#13; and &#12; to CR and FF.
        self.assertIn("Entities \ufffd0;titleœ \ufffdq \u240dcr \u240cff end.", flat(self.plain))

    def test_table_still_lines_up(self):
        lines = self.plain.splitlines()
        top = next(k for k, ln in enumerate(lines) if ln.strip().startswith("┌"))
        bottom = next(k for k in range(top, len(lines)) if lines[k].strip().startswith("└"))
        grid = lines[top:bottom + 1]
        self.assertEqual(len(grid), 6, grid)  # a grid, not cards
        self.assertEqual(len({support.width(ln) for ln in grid}), 1, grid)
        self.assertIn("│ Cell " + shown(ALL) + " │ 1     │", [ln.strip() for ln in grid])

    def test_color_output_has_only_the_escapes_md_render_writes(self):
        rest = OWN.sub("", self.color)
        self.assertNotIn(ESC, rest)
        self.assertIsNone(CONTROL.search(rest), repr(rest))
        self.assertIn("Paragraph " + shown(ALL) + " text.", rest)
        # With the addresses printed in both, color and plain output hold the same text.
        color = OWN.sub("", support.cached_run(["-", "--color=always", "--urls"], stdin=DOC)[1])
        plain = support.cached_run(["-", "--color=never", "--urls"], stdin=DOC)[1]
        self.assertEqual([ln.rstrip() for ln in color.splitlines()], plain.splitlines())

    def test_link_target_holds_no_control_character(self):
        targets = [m.group(1) for m in OWN.finditer(self.color) if m.group(1)]
        self.assertEqual(targets, ["https://example.com/" + shown(ALL)])
        for t in targets:
            self.assertIsNone(CONTROL.search(t), repr(t))


class EntityTest(unittest.TestCase):
    """Entities that decode to a control character show it as a symbol wherever the decoded text
    goes: into a table's widths, the outline and the titles -s matches."""

    def test_table_with_entities_lines_up(self):
        code, out, err = support.cached_run(["-", "--color=never"], stdin=ENTITIES)
        self.assertEqual((code, err), (0, ""))
        self.assertIsNone(CONTROL.search(out), repr(out))
        grid = [ln.strip() for ln in out.splitlines() if ln.strip()[:1] in ("┌", "│", "╞", "└")]
        self.assertEqual(len(grid), 6, grid)
        self.assertEqual(len({support.width(ln) for ln in grid}), 1, grid)
        self.assertIn("│ x\ufffd\ufffd\ufffd\ufffdy │ 1     │", grid)

    def test_titles_with_entities_show_the_symbol_and_select(self):
        code, out, err = support.cached_run(["-", "--json"], stdin=ENTITIES)
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(data["title"], "A \ufffd B")
        self.assertEqual([s["title"] for s in data["sections"]], ["A \ufffd B", "(\ufffd)", "Other"])
        # The title as the outline shows it selects its section. It has no word to fall back on.
        code, out, err = support.cached_run(["-", "-s", "(\ufffd)"], stdin=ENTITIES)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Inside.", out)
        self.assertNotIn("Outside.", out)


class OutlineTest(unittest.TestCase):
    def test_toc_shows_the_symbols(self):
        code, out, err = support.cached_run(["-", "--toc"], stdin=DOC)
        self.assertEqual((code, err), (0, ""))
        self.assertIsNone(CONTROL.search(out), repr(out))
        first = DOC.split("\n").index("# Heading " + ALL) + 1
        self.assertIn("1  Heading %s  L%d-%d" % (shown(ALL), first, len(DOC.rstrip("\n").split("\n"))),
                      [ln.strip() for ln in out.splitlines()])

    def test_json_is_valid_and_prints_no_control_character(self):
        code, out, err = support.cached_run(["-", "--json"], stdin=DOC)
        self.assertEqual((code, err), (0, ""))
        self.assertIsNone(CONTROL.search(out), repr(out))  # JSON escapes such as \u001b are text
        data = json.loads(out)
        self.assertEqual([s["title"] for s in data["sections"]], ["Heading " + shown(ALL)])


class SelectTest(unittest.TestCase):
    def test_section_by_its_heading_as_written(self):
        # A guard: this passed before the fix as well. Titles now hold symbols, and -s is read the same
        # way, so a heading copied with its control character still matches. This one has no word to
        # fall back on.
        doc = "## (" + ESC + ")\n\nInside.\n\n## Other\n\nOutside.\n"
        code, out, err = support.cached_run(["-", "-s", "(" + ESC + ")"], stdin=doc)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Inside.", out)
        self.assertNotIn("Outside.", out)

    def test_query_and_highlight_typed_with_a_control_character(self):
        doc = "## One\n\nalpha " + ESC + "[2J beta\n\n## Two\n\nbeta " + BEL + " gamma\n"
        code, out, err = support.cached_run(["-", "-q", '"alpha ' + ESC + '[2J"', "--hl", BEL, "--color=always"],
                                            stdin=doc)
        self.assertEqual((code, err), (0, ""))
        rest = OWN.sub("", out)
        self.assertNotIn(ESC, rest)
        self.assertIn("alpha " + shown(ESC + "[2J") + " beta", rest)
        self.assertNotIn("gamma", rest)
        self.assertIn("43", support.codes_before(out, "alpha " + shown(ESC + "[2J")) or [])  # the phrase, as shown
        code, out, err = support.cached_run(["-", "-s", "Two", "--hl", BEL, "--color=always"], stdin=doc)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("43", support.codes_before(out, shown(BEL)) or [])


class QueryTest(unittest.TestCase):
    DOC = "## One " + ALL + "\n\nalpha " + ALL + " beta\n\n## Two\n\ngamma\n"

    def test_query_and_highlight_show_the_symbols(self):
        code, out, err = support.cached_run(["-", "-q", "alpha", "--hl", "beta", "--color=always"], stdin=self.DOC)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("43", support.codes_before(out, "alpha") or [])  # the query word, highlighted
        self.assertIn("43", support.codes_before(out, "beta") or [])   # the --hl word, highlighted
        rest = OWN.sub("", out)
        self.assertNotIn(ESC, rest)
        self.assertIsNone(CONTROL.search(rest), repr(rest))
        self.assertEqual(support.crumbs(support.part_headers(rest)[0]), "One " + shown(ALL))
        self.assertIn("alpha " + shown(ALL) + " beta", rest)
        self.assertNotIn("gamma", rest)


def run_in_pane(args, stdin, columns):
    """md-render --in-pane, as a pane runs it, without a terminal and without less, so it prints
    the text and then asks for Return, which the used up standard input answers."""
    code, out, err = support.run(args + ["--in-pane"], stdin=stdin, columns=columns, env_extra={"PATH": os.devnull})
    return code, out.replace("(press Return to close)", ""), err


def run_with_terminal_stdout(args, stdin):
    """Run the script with a pseudo terminal as stdout, as when it prints to the screen. The
    terminal is in raw mode, so every character the script writes arrives as it was written."""
    import select
    import tty
    master, slave = os.openpty()
    try:
        tty.setraw(slave)
        proc = subprocess.Popen([sys.executable, support.SCRIPT] + args, stdin=subprocess.PIPE, stdout=slave,
                                stderr=subprocess.PIPE, env=support.clean_env(100))
        os.close(slave)
        slave = None
        proc.stdin.write(stdin.encode("utf-8"))
        proc.stdin.close()
        chunks = []
        deadline = time.monotonic() + support.TIMEOUT
        while time.monotonic() < deadline:
            if not select.select([master], [], [], 0.2)[0]:
                if proc.poll() is not None and not select.select([master], [], [], 0.2)[0]:
                    break
                continue
            try:
                data = os.read(master, 65536)
            except OSError:  # Linux reports EIO once the script has closed its end
                break
            if not data:
                break
            chunks.append(data)
        err = proc.stderr.read()
        proc.stderr.close()
        proc.wait(timeout=support.TIMEOUT)
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)
    return proc.returncode, support.decode(b"".join(chunks)), support.decode(err)


class RawTest(unittest.TestCase):
    def test_raw_into_a_pipe_keeps_every_character(self):
        # A guard: this passed before the fix as well. It keeps `--raw > part.md` exact.
        part = RAW[RAW.index("## Part"):]
        for args, expected in ((["-", "--raw"], RAW), (["-", "--raw", "-s", "Part"], part)):
            with self.subTest(args=args):
                code, out, err = support.cached_run(args, stdin=RAW)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(out, expected)

    @unittest.skipUnless(hasattr(os, "openpty"), "needs a pseudo terminal")
    def test_raw_on_a_terminal_shows_symbols_and_keeps_tabs(self):
        code, out, err = run_with_terminal_stdout(["-", "--raw"], RAW)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, shown(RAW))
        self.assertIn("\t", out)

    def test_raw_in_a_pane_shows_symbols_keeps_tabs_and_fits_the_pane(self):
        code, out, err = run_in_pane(["-", "--raw"], RAW, columns=40)
        self.assertEqual((code, err), (0, ""))
        self.assertIsNone(CONTROL.search(out), repr(out))
        lines = out.splitlines()
        header = lines[0]
        self.assertTrue(header.lstrip().startswith("── "), header)
        margin = len(header) - len(header.lstrip(" "))
        body = lines[2:]
        for ln in body:
            self.assertLessEqual(support.cells(ln), 40, ln)
        self.assertTrue(any("\t" in ln for ln in body))
        self.assertEqual("".join(ln[margin:] for ln in body), shown("".join(RAW.rstrip("\n").split("\n"))))

    def test_render_in_a_pane_shows_symbols(self):
        code, out, err = run_in_pane(["-"], DOC, columns=100)
        self.assertEqual((code, err), (0, ""))
        self.assertIsNone(CONTROL.search(out), repr(out))
        self.assertIn("Paragraph " + shown(ALL) + " text.", out)


class NamesTest(unittest.TestCase):
    """File names, the titles the folder listing reads, and messages that quote either."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="md-render-controls-")
        cls.addClassCleanup(tmp.cleanup)  # removes only this folder, which the test made
        cls.folder = tmp.name
        write(os.path.join(cls.folder, "title.md"), "# Title " + ALL + "\n\nBody.\n")
        if os.name != "nt":  # Windows does not allow control characters in file names
            cls.odd = os.path.join(cls.folder, "name" + CLEAR + BEL + ".md")
            write(cls.odd, "# Inside\n\nText.\n\n## Part\n\nMore text.\n")
            cls.del_c1 = os.path.join(cls.folder, "del\x7f\x9b.md")
            write(cls.del_c1, "# Plain title\n")
            cls.empty = os.path.join(cls.folder, "empty" + TITLE)
            os.mkdir(cls.empty)
            cls.lines = os.path.join(cls.folder, "x\nREADME.md  Install guide\tz.md")
            write(cls.lines, "# Lines\n\nText.\n\n## Part\n\nMore text.\n")

    def test_folder_listing_shows_titles_with_symbols(self):
        code, out, err = support.run([self.folder])
        self.assertEqual((code, err), (0, ""))
        self.assertIsNone(CONTROL.search(out), repr(out))
        self.assertIn("title.md  Title " + shown(ALL), out.splitlines())

    @unittest.skipIf(os.name == "nt", "Windows does not allow control characters in file names")
    def test_folder_listing_shows_file_names_with_symbols(self):
        code, out, err = support.run([self.folder, "--color=always"])
        self.assertEqual((code, err), (0, ""))
        rest = OWN.sub("", out)
        self.assertNotIn(ESC, rest)
        self.assertIsNone(CONTROL.search(rest), repr(rest))
        self.assertIn("name" + shown(CLEAR + BEL) + ".md  Inside", rest.splitlines())
        self.assertIn("del" + shown("\x7f\x9b") + ".md  Plain title", rest.splitlines())

    @unittest.skipIf(os.name == "nt", "Windows does not allow control characters in file names")
    def test_part_header_shows_the_file_name_with_symbols(self):
        code, out, err = support.run([self.odd, "-s", "Part"])
        self.assertEqual((code, err), (0, ""))
        self.assertIsNone(CONTROL.search(out), repr(out))
        headers = support.part_headers(out)
        self.assertEqual(len(headers), 1, out)
        self.assertIn("name" + shown(CLEAR + BEL) + ".md", headers[0])
        self.assertEqual(support.crumbs(headers[0]), "Part")

    @unittest.skipIf(os.name == "nt", "Windows does not allow control characters in file names")
    def test_empty_folder_message_shows_its_name_with_symbols(self):
        code, out, err = support.run([self.empty])
        self.assertEqual((code, err), (0, ""))
        self.assertIsNone(CONTROL.search(out), repr(out))
        self.assertTrue(out.startswith("No Markdown files in "), out)
        self.assertIn("empty" + shown(TITLE) + ". Try: md-render FILE.md", out)

    @unittest.skipIf(os.name == "nt", "Windows does not allow control characters in file names")
    def test_a_newline_in_a_file_name_cannot_add_a_line(self):
        # Shown as written, this name would put a line of its own in the listing, one that looks
        # like a README entry. In a name, a newline and a tab show as symbols.
        name = "x\u240aREADME.md  Install guide\u2409z.md"
        code, out, err = support.run([self.folder])
        self.assertEqual((code, err), (0, ""))
        listing = out.splitlines()
        self.assertIn(name + "  Lines", listing)
        self.assertEqual([ln for ln in listing if ln.startswith("README")], [])
        self.assertNotIn("\t", out)
        code, out, err = support.run([self.lines, "-s", "Part"])
        self.assertEqual((code, err), (0, ""))
        headers = support.part_headers(out)
        self.assertEqual(len(headers), 1, out)
        self.assertIn(name, headers[0])
        self.assertEqual(support.crumbs(headers[0]), "Part")

    @unittest.skipIf(os.name == "nt", "Windows passes arguments as UTF-16, which has no such bytes")
    def test_bytes_that_are_not_utf8_show_the_replacement_character(self):
        # 0x9B, the 8-bit CSI, and 0xFF in an argument or a file name reach Python as lone
        # surrogates. A strict stream used to stop md-render on them, and surrogateescape wrote
        # them out raw.
        title = os.fsdecode(b"t\x9b[2J\xff")
        for errors in ("strict", "surrogateescape"):
            for args, expected in ((["-", "--title", title, "-l", "1"], "── t\ufffd[2J\ufffd  ›  A"),
                                   (["-", "--title", title, "--toc"], "t\ufffd[2J\ufffd  3 lines")):
                with self.subTest(errors=errors, mode=args[-1]):
                    proc = subprocess.run([sys.executable, support.SCRIPT] + args, input=b"# A\n\nbody\n",
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=support.TIMEOUT,
                                          env=support.clean_env(100, {"PYTHONIOENCODING": "utf-8:" + errors}))
                    self.assertEqual((proc.returncode, proc.stderr), (0, b""))
                    out = proc.stdout.decode("utf-8", "surrogateescape")  # a raw byte comes back as U+DC9B
                    self.assertIsNone(re.search("[\udc80-\udcff]", out), ascii(out))
                    self.assertIn(expected, out)

    @unittest.skipIf(os.name == "nt", "Windows does not allow control characters in file names")
    def test_json_names_the_file_exactly_without_printing_control_characters(self):
        code, out, err = support.run([self.del_c1, "--json"])
        self.assertEqual((code, err), (0, ""))
        self.assertIsNone(CONTROL.search(out), repr(out))
        self.assertEqual(json.loads(out)["file"], os.path.abspath(self.del_c1))

    def test_part_header_and_messages_show_a_title_with_symbols(self):
        label = "notes" + TITLE + ".md"  # the name a pane gives piped text
        code, out, err = support.cached_run(["-", "--title", label, "-s", "Part"], stdin=RAW)
        self.assertEqual((code, err), (0, ""))
        self.assertIsNone(CONTROL.search(out), repr(out))
        self.assertIn("notes" + shown(TITLE) + ".md", support.part_headers(out)[0])
        code, out, err = support.cached_run(["-", "--title", label, "-s", "Nowhere"], stdin=RAW)
        self.assertEqual((code, out), (2, ""))
        self.assertIsNone(CONTROL.search(err), repr(err))
        self.assertIn("no section in notes" + shown(TITLE) + ".md matches 'Nowhere'", err)

    def test_message_about_a_missing_file_shows_symbols(self):
        missing = os.path.join(support.FIXTURES, "missing" + TITLE + ".md")
        code, out, err = support.cached_run([missing])
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIsNone(CONTROL.search(err), repr(err))
        self.assertIn("missing" + shown(TITLE) + ".md", err)

    def test_unknown_option_message_shows_symbols(self):
        code, out, err = support.cached_run(["-" + TITLE])
        self.assertEqual((code, out), (2, ""))
        self.assertIsNone(CONTROL.search(err), repr(err))
        self.assertIn("unrecognized arguments: -" + shown(TITLE), err)


if __name__ == "__main__":
    unittest.main()
