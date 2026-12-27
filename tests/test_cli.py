"""The command line: help, input sources, folders, errors, panes outside tmux and Rex, color, width."""
import glob
import os
import re
import subprocess
import sys
import unittest

try:
    from . import support
except ImportError:  # run as plain modules: python -m unittest discover -s tests
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import support

PLAN = support.fixture("release-plan.md")
ALL_MD = sorted(os.path.basename(p) for p in glob.glob(os.path.join(support.FIXTURES, "*.md")))
PIPED = "# From a pipe\n\nPiped text with a [link](https://example.com/piped).\n\n## Part\n\nPart text.\n"


class HelpTest(unittest.TestCase):
    def test_help_exits_0_and_lists_the_options(self):
        code, out, err = support.cached_run(["--help"])
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith("usage: "), out[:40])
        for option in ("--section", "--query", "--top", "--lines", "--toc", "--json", "--hl", "--width",
                       "--pager", "--no-pager", "--pane", "--no-focus", "--split", "--ratio", "--close",
                       "--raw", "--urls", "--color"):
            self.assertIn(option, out)
        self.assertIn("examples:", out)

    def test_hidden_options_stay_hidden(self):
        out = support.cached_run(["--help"])[1]
        self.assertNotIn("--in-pane", out)
        self.assertNotIn("--title", out)

    def test_unknown_option_exits_2(self):
        code, out, err = support.cached_run([PLAN, "--no-such-option"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("unrecognized arguments: --no-such-option", err)

    def test_bad_choice_exits_2(self):
        code, out, err = support.cached_run([PLAN, "--color=sometimes"])
        self.assertEqual(code, 2)
        self.assertIn("invalid choice", err)


class StdinTest(unittest.TestCase):
    def test_dash_reads_standard_input(self):
        code, out, err = support.cached_run(["-"], stdin=PIPED)
        self.assertEqual(code, 0, err)
        self.assertIn("From a pipe", out)
        self.assertIn("Piped text with a link (https://example.com/piped).", out)
        self.assertNotIn("#", out)

    def test_no_file_with_piped_input_reads_it(self):
        code, out, err = support.cached_run([], stdin=PIPED)
        self.assertEqual(code, 0, err)
        self.assertIn("Part text.", out)

    def test_section_of_standard_input(self):
        code, out, err = support.cached_run(["-", "-s", "Part"], stdin=PIPED)
        self.assertEqual(code, 0, err)
        headers = support.part_headers(out)
        self.assertEqual(len(headers), 1)
        self.assertIn("stdin", headers[0])
        self.assertEqual(support.crumbs(headers[0]), "Part")
        self.assertNotIn("Piped text", out)

    def test_outline_of_standard_input(self):
        import json
        data = json.loads(support.cached_run(["-", "--json"], stdin=PIPED)[1])
        self.assertEqual(data["file"], "-")
        self.assertEqual(data["title"], "From a pipe")

    def test_empty_standard_input(self):
        code, out, err = support.cached_run(["-"], stdin="")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "")


class FolderTest(unittest.TestCase):
    def test_folder_lists_markdown_files_with_titles(self):
        code, out, err = support.cached_run([support.FIXTURES])
        self.assertEqual(code, 0, err)
        rows = {}
        for line in out.splitlines():
            name, _, title = line.partition("  ")
            rows[name] = title.strip()
        self.assertEqual(sorted(rows), ALL_MD)
        self.assertEqual(rows["release-plan.md"], "Fernpad 2.4 release plan")
        self.assertEqual(rows["Notes #1.md"], "Odd file name")
        self.assertEqual(rows["front-matter.md"], "Tomato soup")
        self.assertEqual(rows["crlf.md"], "Line endings")
        self.assertEqual(rows["bom.md"], "Byte order mark")  # the first heading, after the byte order mark
        self.assertEqual(rows["empty.md"], "")
        self.assertNotIn("not-markdown.txt", out)

    def test_folder_without_markdown(self):
        code, out, err = support.cached_run([support.fixture("no-markdown")])
        self.assertEqual(code, 0, err)
        self.assertIn("No Markdown files in", out)

    def test_folder_among_several_arguments_is_an_error(self):
        code, out, err = support.cached_run([support.FIXTURES, support.fixture("bom.md")])
        self.assertIn("is a folder", err)
        self.assertIn("Text after a byte order mark.", out)

    @unittest.skipUnless(hasattr(os, "openpty"), "needs a pseudo terminal")
    def test_no_arguments_in_a_terminal_lists_this_folder(self):
        code, out, err = run_with_terminal_stdin([], cwd=support.FIXTURES)
        self.assertEqual(code, 0, err)
        self.assertIn("release-plan.md  Fernpad 2.4 release plan", out.splitlines())

    @unittest.skipUnless(hasattr(os, "openpty"), "needs a pseudo terminal")
    def test_no_file_with_a_selector_in_a_terminal_asks_for_one(self):
        code, out, err = run_with_terminal_stdin(["-s", "Goals"], cwd=support.FIXTURES)
        self.assertEqual(code, 2)
        self.assertIn("name a Markdown file", err)


def run_with_terminal_stdin(args, cwd):
    """Run the script with a pseudo terminal as stdin, as when it is typed at a prompt."""
    master, slave = os.openpty()
    try:
        proc = subprocess.run([sys.executable, support.SCRIPT] + args, stdin=slave,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                              env=support.clean_env(100), timeout=support.TIMEOUT)
    finally:
        os.close(slave)
        os.close(master)
    return proc.returncode, support.decode(proc.stdout), support.decode(proc.stderr)


class MissingFileTest(unittest.TestCase):
    def test_missing_file_exits_nonzero_with_an_error(self):
        missing = support.fixture("no-such-file.md")
        code, out, err = support.cached_run([missing])
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("no-such-file.md", err)

    def test_missing_target_names_the_whole_argument(self):
        missing = support.fixture("no-such-file.md") + "#Intro"
        code, out, err = support.cached_run([missing])
        self.assertNotEqual(code, 0)
        self.assertIn("no-such-file.md#Intro", err)


class PaneOutsideMultiplexersTest(unittest.TestCase):
    """With neither tmux nor Rex around, --pane prints in place and says so on stderr."""

    def test_pane_prints_here(self):
        code, out, err = support.cached_run([PLAN, "-s", "Beta", "--pane"])
        self.assertEqual(code, 0, err)
        self.assertIn("pane", err.lower())
        self.assertEqual(support.crumbs(support.part_headers(out)[0]), "Rollout › Beta")
        self.assertIn("The beta goes to ten percent of users", out)

    def test_pane_output_matches_a_plain_render(self):
        plain = support.cached_run([PLAN, "-s", "Beta"])[1]
        self.assertEqual(support.cached_run([PLAN, "-s", "Beta", "--pane"])[1], plain)

    def test_pane_note_is_one_line(self):
        err = support.cached_run([PLAN, "--pane", "--no-focus", "--split", "below"])[2]
        self.assertEqual(len(err.strip().splitlines()), 1, err)

    @unittest.skipUnless(support.has_tmux_backend(), "the script under test has no tmux backend")
    def test_pane_note_names_both_backends(self):
        err = support.cached_run([PLAN, "--pane"])[2].lower()
        self.assertIn("tmux", err)
        self.assertIn("rex", err)

    def test_close_with_no_pane_open(self):
        code, out, err = support.cached_run(["--close"])
        self.assertEqual(code, 0, err)
        self.assertRegex(out + err, r"(?i)\bno\b.*\bpane\b.*\bopen\b")


class ColorTest(unittest.TestCase):
    def test_always_emits_sgr_and_osc8(self):
        code, out, err = support.cached_run([support.fixture("inline.md"), "--color=always"])
        self.assertEqual(code, 0, err)
        self.assertRegex(out, r"\x1b\[[0-9;]+m")
        self.assertIn("\x1b]8;;https://example.com/guide\x1b\\", out)

    def test_never_emits_no_escape_bytes(self):
        for name in ALL_MD:
            with self.subTest(name=name):
                code, out, err = support.cached_run([support.fixture(name), "--color=never"])
                self.assertEqual(code, 0, err)
                self.assertNotIn(support.ESC, out)

    def test_auto_is_plain_when_piped(self):
        out = support.cached_run([support.fixture("inline.md")])[1]
        self.assertNotIn(support.ESC, out)
        self.assertEqual(out, support.cached_run([support.fixture("inline.md"), "--color=never"])[1])

    def test_always_beats_no_color(self):
        out = support.cached_run([PLAN, "--color=always"], env_extra={"NO_COLOR": "1"})[1]
        self.assertIn(support.ESC, out)

    def test_color_text_matches_plain_text(self):
        plain = support.cached_run([PLAN, "--color=never", "--urls"])[1]
        color = support.cached_run([PLAN, "--color=always", "--urls"])[1]
        self.assertEqual([ln.rstrip() for ln in support.strip_sgr(color).splitlines()], plain.splitlines())

    def test_highlight_word(self):
        out = support.cached_run([PLAN, "-s", "Beta", "--hl", "channel", "--color=always"])[1]
        self.assertEqual(support.codes_before(out, "channel"), ["30", "43"])
        self.assertIsNone(support.codes_before(out, "ten percent"))


class WidthTest(unittest.TestCase):
    def test_width_option_wraps_prose(self):
        out = support.cached_run([PLAN, "-w", "40"], columns=100)[1]
        widths = [support.width(ln) for ln in out.splitlines()]
        self.assertLessEqual(max(widths), 42)  # 40 columns of text plus the 2 column margin
        self.assertGreaterEqual(max(widths), 38)  # lines are filled, not just short
        flat = " ".join(out.split())
        self.assertIn("Cold start must stay under 400 ms on a three year old laptop.", flat)

    def test_width_has_a_floor(self):
        out = support.cached_run([PLAN, "-w", "5"], columns=100)[1]
        self.assertLessEqual(max(support.width(ln) for ln in out.splitlines()), 22)
        self.assertIn("Fernpad", out)

    def test_md_width_caps_prose_but_not_tables(self):
        out = support.cached_run([PLAN], columns=100, env_extra={"MD_WIDTH": "50"})[1]
        prose = support.lines_after(out, "Fernpad 2.4 release plan")[1:5]
        self.assertTrue(prose[0].strip().startswith("Fernpad is a small"), prose)
        for ln in prose:
            self.assertLessEqual(support.width(ln), 52, ln)
        self.assertGreater(max(support.width(ln) for ln in prose), 40)
        out = support.cached_run([support.fixture("tables.md")], columns=100, env_extra={"MD_WIDTH": "50"})[1]
        lines = out.splitlines()
        heading = next(k for k, ln in enumerate(lines) if ln.strip() == "Wide table")
        self.assertEqual(support.width(lines[heading + 1]), 52)  # the heading rule follows MD_WIDTH
        border = next(ln for ln in lines[heading:] if ln.strip().startswith("┌"))
        self.assertEqual(support.width(border), 98)  # the wide table still uses the whole screen

    def test_md_width_has_a_floor_of_40(self):
        out = support.cached_run([PLAN], columns=100, env_extra={"MD_WIDTH": "10"})[1]
        prose = support.lines_after(out, "Fernpad 2.4 release plan")[1:4]
        self.assertTrue(all(support.width(ln) <= 42 for ln in prose), prose)
        self.assertGreater(max(support.width(ln) for ln in prose), 30)

    def test_no_line_is_wider_than_the_terminal(self):
        for columns in (40, 72, 100):
            for name in ALL_MD:
                with self.subTest(columns=columns, name=name):
                    code, out, err = support.cached_run([support.fixture(name)], columns=columns)
                    self.assertEqual(code, 0, err)
                    for ln in out.splitlines():
                        self.assertLessEqual(support.width(ln), columns, ln)

    def test_columns_sets_the_wrap_width(self):
        wide = support.cached_run([PLAN], columns=100)[1]
        narrow = support.cached_run([PLAN], columns=60)[1]
        self.assertGreater(len(narrow.splitlines()), len(wide.splitlines()))
        self.assertEqual(max(support.width(ln) for ln in narrow.splitlines()), 58)


class ExitCodeTest(unittest.TestCase):
    def test_success_is_quiet_on_stderr(self):
        for args in ([PLAN], [PLAN, "--toc"], [PLAN, "--json"], [PLAN, "-s", "Goals"], [PLAN, "--raw"]):
            with self.subTest(args=args[1:]):
                code, out, err = support.cached_run(args)
                self.assertEqual((code, err), (0, ""))
                self.assertTrue(out.strip())

    def test_toc_with_a_missing_file_still_lists_the_others(self):
        code, out, err = support.cached_run([support.fixture("no-such-file.md"), PLAN, "--toc"])
        self.assertIn("no-such-file.md", err)
        self.assertIn("Fernpad 2.4 release plan", out)

    def test_toc_of_only_missing_files_fails(self):
        code, out, err = support.cached_run([support.fixture("no-such-file.md"), "--toc"])
        self.assertNotEqual(code, 0)
        self.assertIn("no-such-file.md", err)

    def test_toc_of_only_missing_files_fails_with_any_other_option(self):
        missing = support.fixture("no-such-file.md")
        for args in ([missing, "--toc", "-s", "Beta"], [missing, "--toc", "--pane"],
                     [missing, "--json", "--pane"], [support.FIXTURES, "--toc", "--pane"]):
            with self.subTest(args=args[1:]):
                code, out, err = support.cached_run(args)
                self.assertEqual((code, out), (1, ""))
                self.assertEqual(len(err.splitlines()), 1, err)  # the file's error and no pane note


if __name__ == "__main__":
    unittest.main()
