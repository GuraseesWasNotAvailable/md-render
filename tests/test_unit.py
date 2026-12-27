"""Unit tests for the helpers md-render is built on: display width, line ranges, targets, and the
pane helpers, with tmux and rex replaced by stand-ins so that nothing runs or opens."""
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

try:
    from . import support
except ImportError:  # run as plain modules: python -m unittest discover -s tests
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import support

md = support.load_module()


class TextWidthTest(unittest.TestCase):
    def check(self, text, expected):
        self.assertEqual(md.text_width(text), expected, "text_width(%r)" % text)

    def test_empty(self):
        self.check("", 0)

    def test_ascii_is_one_column_per_character(self):
        self.check("hello", 5)
        self.check("a b-c_d!", 8)

    def test_cjk_is_two_columns(self):
        self.check("中", 2)
        self.check("中文", 4)
        self.check("日本語のテキスト", 16)
        self.check("한국어", 6)

    def test_fullwidth_forms_are_two_columns(self):
        self.check("\uff21\uff22", 4)  # fullwidth A and B

    def test_emoji_is_two_columns(self):
        self.check("\U0001F680", 2)  # rocket
        self.check("\U0001F389", 2)  # party popper
        self.check("\u2705", 2)      # check mark button

    def test_mixed_text(self):
        self.check("ab中\U0001F680", 6)

    def test_combining_marks_are_zero(self):
        self.check("e\u0301", 1)
        self.check("cafe\u0301", 4)
        self.check("a\u0300\u0301\u0302", 1)

    def test_zero_width_characters(self):
        self.check("\u200b", 0)
        self.check("a\u200bb", 2)

    def test_zwj_sequence_is_one_emoji(self):
        self.check("\U0001F469\u200d\U0001F4BB", 2)                    # woman technologist
        self.check("\U0001F468\u200d\U0001F469\u200d\U0001F467", 2)    # family
        self.check("x\U0001F468\u200d\U0001F469\u200d\U0001F467y", 4)

    def test_skin_tone_modifier_adds_nothing(self):
        self.check("\U0001F44D\U0001F3FD", 2)

    def test_emoji_presentation_selector_widens(self):
        self.check("\u2764\ufe0f", 2)  # heavy black heart, emoji style


class VisibleTest(unittest.TestCase):
    """visible(text) shows each control character but tab and newline as a symbol one column wide."""

    CONTROLS = [c for c in range(0xA0) if (c < 0x20 and c not in (0x09, 0x0A)) or c >= 0x7F]

    def test_c0_controls_become_their_control_pictures(self):
        for c in self.CONTROLS:
            if c < 0x20:
                with self.subTest(code=hex(c)):
                    self.assertEqual(md.visible(chr(c)), chr(0x2400 + c))
        self.assertEqual(md.visible("\x1b]0;title\x07"), "\u241b]0;title\u2407")

    def test_del_and_c1_controls(self):
        self.assertEqual(md.visible("\x7f"), "\u2421")
        for c in range(0x80, 0xA0):
            with self.subTest(code=hex(c)):
                self.assertEqual(md.visible(chr(c)), "\ufffd")

    def test_other_text_stays(self):
        for text in ("", "plain", "tab\there\nnext line", "é 中 \U0001F680 \u00a0 \u2028 \u241b \ufffd"):
            with self.subTest(text=text):
                self.assertEqual(md.visible(text), text)

    def test_every_symbol_is_one_column(self):
        shown = md.visible("".join(chr(c) for c in self.CONTROLS))
        self.assertEqual(len(shown), len(self.CONTROLS))
        for ch in shown:
            self.assertEqual(md.char_width(ch), 1, hex(ord(ch)))
        self.assertEqual(md.text_width(shown), len(self.CONTROLS))

    def test_twice_is_once(self):
        text = "a\x1b[2Jb\x9bc\x7fd\x00"
        self.assertEqual(md.visible(md.visible(text)), md.visible(text))

    def test_lone_surrogates_become_the_replacement_character(self):
        # A byte that is not UTF-8, in a file name or an argument, reaches Python as a lone
        # surrogate: 0x9B, the 8-bit CSI, as U+DC9B. Written out, it would go out raw or stop md-render.
        self.assertEqual(md.visible("t\udc9b[2J\udcff"), "t\ufffd[2J\ufffd")
        self.assertEqual(md.visible("\ud800\udbff\udc00\udfff"), "\ufffd" * 4)

    def test_names_show_tab_and_newline_too(self):
        # A name is shown on one line, so a newline in a file name cannot add a line to a listing.
        self.assertEqual(md.visible_name("x.md\nREADME.md\tz.md"), "x.md\u240aREADME.md\u2409z.md")
        for text in ("a\x1b]0;t\x07\x9b\x7f\udc9b", "", "plain é 中 \U0001F680.md"):
            with self.subTest(text=text):
                self.assertEqual(md.visible_name(text), md.visible(text))
        for ch in md.visible_name("\t\n"):
            self.assertEqual(md.char_width(ch), 1, hex(ord(ch)))
        self.assertEqual(md.visible_name(md.visible_name("a\tb\n\x1b")), md.visible_name("a\tb\n\x1b"))


class NotUtf8NameTest(unittest.TestCase):
    """A file name that is not UTF-8, as Python holds it: 0x9B, the 8-bit CSI, as U+DC9B. macOS
    refuses such names, so nothing here makes one."""

    def test_json_names_the_file_exactly_in_escapes(self):
        path = os.path.join(os.sep + "notes", "plan\udc9b.md")  # never opened
        text = md.toc_output(md.Doc(path, "# A\n\nb\n", "plan\udc9b.md"), md.Painter(False, False), True)
        self.assertFalse(any(0xD800 <= ord(c) < 0xE000 for c in text), ascii(text))
        self.assertIn("plan\\udc9b.md", text)
        self.assertEqual(json.loads(text)["file"], path)

    @unittest.skipIf(os.name == "nt", "Windows names are UTF-16, which has no such bytes")
    def test_folder_listing_shows_the_replacement_character(self):
        out = io.StringIO()
        with mock.patch.object(md.os, "listdir", return_value=["notes\udc9b2J.md"]), \
                mock.patch.object(md.os.path, "getmtime", return_value=0), contextlib.redirect_stdout(out):
            self.assertEqual(md.list_markdown(os.sep + "nowhere", md.Painter(False, False)), 0)
        self.assertEqual(out.getvalue(), "notes\ufffd2J.md  \n")


class TTY(io.StringIO):
    def isatty(self):
        return True


class RemovedFolderTest(unittest.TestCase):
    """md-render in a working folder that has been removed, which os.getcwd reports by raising."""

    def run_md(self, argv, listing=None):
        out, err = io.StringIO(), io.StringIO()
        gone = FileNotFoundError(2, "No such file or directory")
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(md.os, "getcwd", side_effect=gone))
            stack.enter_context(mock.patch.object(md.sys, "stdin", TTY()))  # typed at a prompt
            if listing is not None:
                stack.enter_context(mock.patch.object(md.os, "listdir", return_value=listing))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = md.run(argv)
        return code, out.getvalue(), err.getvalue()

    def test_no_file_says_the_folder_cannot_be_read(self):
        code, out, err = self.run_md([])
        self.assertEqual((code, out), (1, ""))
        self.assertIn("cannot read the folder you are in (No such file or directory)", err)

    def test_dot_says_the_folder_cannot_be_read(self):
        # "." is the removed folder too. Listing it would find no file, and "No Markdown files in
        # .." would read as the parent folder, so it gets the message above.
        code, out, err = self.run_md(["."], listing=[])
        self.assertEqual((code, out), (1, ""))
        self.assertIn("cannot read the folder you are in (No such file or directory)", err)

    def test_another_folder_is_still_listed(self):
        # A guard: this passed before the fix as well. Only "." is the removed folder itself, and a
        # folder such as ../notes may still be there.
        out = io.StringIO()
        with mock.patch.object(md.os, "getcwd", side_effect=FileNotFoundError(2, "No such file or directory")), \
                mock.patch.object(md.os, "listdir", return_value=["a.md"]), \
                mock.patch.object(md.os.path, "getmtime", return_value=0), contextlib.redirect_stdout(out):
            folder = os.path.join(os.pardir, "md-render-test-nowhere")
            self.assertEqual(md.list_markdown(folder, md.Painter(False, False)), 0)
        self.assertEqual(out.getvalue(), "a.md  \n")


class ViewerPromptTest(unittest.TestCase):
    """The search prompt of the pane's viewer, fed one key at a time."""

    def prompt(self, keys):
        viewer = object.__new__(md.Viewer)  # no terminal: only what prompt() reads
        viewer.resized, viewer.rows = False, 24
        viewer.write = lambda s: None
        keys = iter(keys)
        viewer.next_key = lambda timeout: next(keys)
        return viewer.prompt()

    def test_typed_search_leaves_out_c1_controls(self):
        # Pasted text can hold a C1 control, which arrives as one character like any other.
        self.assertEqual(self.prompt(["a", "\x9b", "b", "\x85", "\x80", "\u00e9", "\r"]), "ab\u00e9")

    def test_backspace_and_escape_still_work(self):
        # A guard: this passed before the fix as well.
        self.assertEqual(self.prompt(["a", "b", "\x7f", "c", "\x08", "d", "\r"]), "ad")
        self.assertIsNone(self.prompt(["a", "\x1b"]))


class ParseRangeTest(unittest.TestCase):
    """parse_range(spec, n) returns (start from 0, end exclusive, single line asked for)."""

    def test_valid_ranges(self):
        for spec in ("10-20", "L10-L20", "10:20", "10,20", "10..20", " 10 - 20 "):
            with self.subTest(spec=spec):
                self.assertEqual(md.parse_range(spec, 100), (9, 20, False))

    def test_single_line(self):
        self.assertEqual(md.parse_range("15", 100), (14, 15, True))
        self.assertEqual(md.parse_range("L15", 100), (14, 15, True))

    def test_open_ends(self):
        self.assertEqual(md.parse_range("15-", 100), (14, 100, False))
        self.assertEqual(md.parse_range("-40", 100), (0, 40, False))

    def test_whole_range_equals_document(self):
        self.assertEqual(md.parse_range("1-100", 100), (0, 100, False))

    def test_out_of_range_is_clamped(self):
        self.assertEqual(md.parse_range("90-200", 50), (49, 50, False))
        self.assertEqual(md.parse_range("0-5", 50), (0, 5, False))
        self.assertEqual(md.parse_range("200", 50), (49, 50, True))
        self.assertEqual(md.parse_range("40-", 10), (9, 10, False))

    def test_reversed_range_is_swapped(self):
        for spec in ("20-10", "L20-L10", "20:10", "20,10", "20..10", " 20 - 10 "):
            with self.subTest(spec=spec):
                self.assertEqual(md.parse_range(spec, 100), (9, 20, False))
        self.assertEqual(md.parse_range("5-0", 50), (0, 5, False))       # read as 0-5
        self.assertEqual(md.parse_range("60-40", 50), (39, 50, False))   # read as 40-60, then clamped
        self.assertEqual(md.parse_range("200-90", 50), (49, 50, False))  # read as 90-200, then clamped

    def test_bad_input_raises_value_error(self):
        for spec in ("", "-", "abc", "ten-twenty", "x10", "10-20x", "1-2-3", "#5", "10--20"):
            with self.subTest(spec=spec):
                with self.assertRaises(ValueError) as ctx:
                    md.parse_range(spec, 100)
                self.assertIn(repr(spec), str(ctx.exception))


class ChopTest(unittest.TestCase):
    """chop(runs, width, left) cuts code into lines that fit the width. Given left, the screen
    column each line starts at, a tab counts up to the next multiple of 8, as a terminal shows it."""

    def pieces(self, text, width, left=None):
        runs = [(text, md.PLAIN)]
        lines = md.chop(runs, width) if left is None else md.chop(runs, width, left)
        return ["".join(t for t, _ in line) for line in lines]

    def test_cut_at_the_width(self):
        self.assertEqual(self.pieces("abcdefgh", 3), ["abc", "def", "gh"])

    def test_tab_counts_to_the_next_stop(self):
        self.assertEqual(self.pieces("ab\tcd", 8, left=2), ["ab\tcd"])  # ab at 2-3, the tab to 8, cd at 8-9
        self.assertEqual(self.pieces("ab\tcde", 8, left=2), ["ab\tcd", "e"])
        self.assertEqual(self.pieces("abcdefgh\tx", 8, left=2), ["abcdefgh", "\tx"])  # a tab may start a line
        self.assertEqual(self.pieces("\t\tx", 20, left=0), ["\t\tx"])
        self.assertEqual(self.pieces("\t\tx", 16, left=0), ["\t\t", "x"])
        # Cut before a tab, the tab starts the new line and counts from there: 8 columns, not 6.
        self.assertEqual(self.pieces("abcdefghij\txyz", 10, left=0), ["abcdefghij", "\txy", "z"])

    def test_tab_after_a_wide_character(self):
        self.assertEqual(self.pieces("中\tx", 10, left=0), ["中\tx"])  # 中 at 0-1, the tab to 8, x at 8
        self.assertEqual(self.pieces("中\tx", 8, left=0), ["中\t", "x"])


@unittest.skipUnless(support.has_tmux_backend(), "the script under test has no tmux backend")
class PaneHelpersTest(unittest.TestCase):
    """What the pane code makes of the answers of tmux and rex, which are stand-ins here, and what
    md-render does when its working folder has been removed."""

    def open_tmux(self, printed):
        err = io.StringIO()
        with mock.patch.object(md, "tmux", return_value=printed), contextlib.redirect_stderr(err):
            return md.tmux_open("%1", "right", 50, False, ["md-render"]), err.getvalue()

    def open_rex(self, printed):
        err = io.StringIO()
        with mock.patch.object(md, "rex", return_value=printed), contextlib.redirect_stderr(err):
            return md.rex_open("blk-1", "right", 50, "md · a.md", False, ["md-render"]), err.getvalue()

    def test_tmux_pane_id_is_the_line_that_holds_only_an_id(self):
        for printed in ("%7\n", "  %7  \n", "%7\nhook output\n"):
            with self.subTest(printed=printed):
                self.assertEqual(self.open_tmux(printed), ("%7", ""))
        for printed in ("", "no id here\n", "said %7\n"):
            with self.subTest(printed=printed):
                pane, err = self.open_tmux(printed)
                self.assertIsNone(pane)
                self.assertIn("did not print the new pane's id", err)

    def test_rex_block_id_must_be_a_string(self):
        self.assertEqual(self.open_rex('{"block_ids": ["blk-2"]}'), ("blk-2", ""))
        for printed in ('{"block_ids": []}', "[]", "null", '{"block_ids": [7]}', '{"block_ids": "blk-2"}',
                        '{"block_ids": [""]}'):
            with self.subTest(printed=printed):
                pane, err = self.open_rex(printed)
                self.assertIsNone(pane)
                self.assertIn("did not report the new pane's id", err)

    def test_removed_working_folder_opens_the_pane_in_the_home_folder(self):
        calls = []

        def answer(cmd, timeout=20):
            calls.append(cmd)
            return '{"block_ids": ["blk-2"]}' if cmd[0] == "split" else "%7\n"

        with mock.patch.object(md.os, "getcwd", side_effect=FileNotFoundError(2, "No such file or directory")), \
                mock.patch.object(md, "tmux", side_effect=answer), mock.patch.object(md, "rex", side_effect=answer):
            self.assertEqual(md.tmux_open("%1", "right", 50, False, ["md-render"]), "%7")
            self.assertEqual(md.rex_open("blk-1", "right", 50, "md · a.md", False, ["md-render"]), "blk-2")
        home = os.path.expanduser("~")
        self.assertEqual([c[c.index("-c") + 1] for c in calls], [md.tmux_dir(home), home])

    def test_removed_working_folder_still_names_files(self):
        plan = support.fixture("release-plan.md")
        home = os.path.expanduser("~")
        shown = "~" + plan[len(home):] if plan.startswith(home + os.sep) else plan
        with mock.patch.object(md.os, "getcwd", side_effect=FileNotFoundError(2, "No such file or directory")):
            self.assertEqual(md.pretty_path(plan), shown)

    @unittest.skipIf(os.name == "nt", "Windows has no panes")
    def test_rex_label_shows_control_characters_as_symbols(self):
        path = os.path.join(support.FIXTURES, "notes\x1b]0;pwned\x07.md")  # never opened here
        args = md.build_parser().parse_args([path, "--pane"])
        doc = md.Doc(path, "# Notes\n", md.pretty_path(path))
        calls = []

        def answer(cmd, timeout=20):
            calls.append(cmd)
            return '{"block_ids": ["blk-2"]}' if cmd[0] == "split" else '{"columns": 200}'

        nowhere = os.path.join(os.devnull, "cache")  # cannot be made, so no pane record is written
        with mock.patch.object(md, "pane_backend", return_value=("rex", "blk-1")), \
                mock.patch.object(md, "rex", side_effect=answer), mock.patch.object(md, "CACHE", nowhere), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(md.open_pane(args, [(doc, None, None)], None), ("blk-2", "right"))
        split = next(c for c in calls if c[0] == "split")
        self.assertEqual(split[split.index("--label") + 1], "md · notes\u241b]0;pwned\u2407.md")
        self.assertIn(path, split[split.index("--") + 1:])  # the pane opens the file by its real name

    @unittest.skipIf(os.name == "nt", "Windows has no panes")
    def test_rex_label_is_one_line(self):
        path = os.path.join(support.FIXTURES, "x.md\nREADME.md\tz.md")  # never opened here
        args = md.build_parser().parse_args([path, "--pane"])
        doc = md.Doc(path, "# Notes\n", md.pretty_path(path))
        calls = []

        def answer(cmd, timeout=20):
            calls.append(cmd)
            return '{"block_ids": ["blk-2"]}' if cmd[0] == "split" else '{"columns": 200}'

        nowhere = os.path.join(os.devnull, "cache")  # cannot be made, so no pane record is written
        with mock.patch.object(md, "pane_backend", return_value=("rex", "blk-1")), \
                mock.patch.object(md, "rex", side_effect=answer), mock.patch.object(md, "CACHE", nowhere), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(md.open_pane(args, [(doc, None, None)], None), ("blk-2", "right"))
        split = next(c for c in calls if c[0] == "split")
        self.assertEqual(split[split.index("--label") + 1], "md · x.md\u240aREADME.md\u2409z.md")
        self.assertIn(path, split[split.index("--") + 1:])  # the pane opens the file by its real name

    @unittest.skipIf(os.name == "nt", "Windows has no panes")
    def test_pane_messages_show_control_characters_as_symbols(self):
        # A --title, which also names piped text in a pane, and a block id as rex reports it.
        title, block = "notes\x1b]0;pwned\x07.md", "blk\x1b]0;id\x07"
        calls = []

        def answer(cmd, timeout=20):
            calls.append(cmd)
            return json.dumps({"block_ids": [block]}) if cmd[0] == "split" else '{"columns": 200}'

        out, err = io.StringIO(), io.StringIO()
        nowhere = os.path.join(os.devnull, "cache")  # cannot be made, so no pane record is written
        with mock.patch.object(md, "pane_backend", return_value=("rex", "blk-1")), \
                mock.patch.object(md, "rex", side_effect=answer), mock.patch.object(md, "CACHE", nowhere), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = md.run([support.fixture("release-plan.md"), "--pane", "--title", title])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "md-render: opened blk\u241b]0;id\u2407 on the right (q in it closes it), "
                                         "showing:\n  notes\u241b]0;pwned\u2407.md\n")
        split = next(c for c in calls if c[0] == "split")
        self.assertEqual(split[split.index("--label") + 1], "md · notes\u241b]0;pwned\u2407.md")
        self.assertIn("could not note pane blk\u241b]0;id\u2407 in", err.getvalue())

    def test_close_message_shows_control_characters_as_symbols(self):
        out = io.StringIO()
        with mock.patch.object(md, "pane_backend", return_value=("rex", "blk-1")), \
                mock.patch.object(md, "close_old_pane", return_value="blk\x1b]0;id\x07"), \
                contextlib.redirect_stdout(out):
            self.assertEqual(md.run(["--close"]), 0)
        self.assertEqual(out.getvalue(), "md-render: closed the Markdown pane blk\u241b]0;id\u2407\n")

    def test_rex_that_does_not_answer_gives_a_short_error(self):
        with mock.patch.object(md.subprocess, "run", side_effect=subprocess.TimeoutExpired(["rex", "split"], 20)):
            with self.assertRaises(TimeoutError) as ctx:
                md.rex(["split", "-b", "blk-1"])
        self.assertEqual(str(ctx.exception), "rex split did not answer within 20 seconds")


class SplitTargetTest(unittest.TestCase):
    """split_target(arg) splits 'file#Section' and 'file:A-B' when the file part exists."""

    plan = support.fixture("release-plan.md")
    odd = support.fixture("Notes #1.md")
    missing = support.fixture("no-such-file.md")

    def test_plain_file(self):
        self.assertEqual(md.split_target(self.plan), (self.plan, None, None))

    def test_stdin(self):
        self.assertEqual(md.split_target("-"), ("-", None, None))

    def test_section_after_hash(self):
        self.assertEqual(md.split_target(self.plan + "#Schedule"), (self.plan, "Schedule", None))
        self.assertEqual(md.split_target(self.plan + "#Rollout > Beta"), (self.plan, "Rollout > Beta", None))
        self.assertEqual(md.split_target(self.plan + "#2.1"), (self.plan, "2.1", None))

    def test_line_range_after_colon(self):
        self.assertEqual(md.split_target(self.plan + ":10-20"), (self.plan, None, "10-20"))
        self.assertEqual(md.split_target(self.plan + ":L10-L20"), (self.plan, None, "L10-L20"))
        self.assertEqual(md.split_target(self.plan + ":42"), (self.plan, None, "42"))
        self.assertEqual(md.split_target(self.plan + ":10..20"), (self.plan, None, "10..20"))

    def test_empty_part_is_not_split(self):
        self.assertEqual(md.split_target(self.plan + "#"), (self.plan + "#", None, None))
        self.assertEqual(md.split_target(self.plan + ":"), (self.plan + ":", None, None))

    def test_missing_file_is_left_whole(self):
        self.assertEqual(md.split_target(self.missing + "#Intro"), (self.missing + "#Intro", None, None))
        self.assertEqual(md.split_target(self.missing + ":1-5"), (self.missing + ":1-5", None, None))

    def test_file_name_with_hash(self):
        self.assertTrue(os.path.exists(self.odd))
        self.assertEqual(md.split_target(self.odd), (self.odd, None, None))
        self.assertEqual(md.split_target(self.odd + "#Second part"), (self.odd, "Second part", None))
        self.assertEqual(md.split_target(self.odd + ":3-5"), (self.odd, None, "3-5"))


if __name__ == "__main__":
    unittest.main()
