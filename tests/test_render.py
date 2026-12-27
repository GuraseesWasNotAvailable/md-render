"""How md-render draws each kind of Markdown block and inline element.

Output goes to a pipe in these tests, so it is plain text with link addresses inline,
except where a test asks for --color=always.
"""
import json
import os
import re
import sys
import unittest

try:
    from . import support
except ImportError:  # run as plain modules: python -m unittest discover -s tests
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import support

fixture = support.fixture


def render(name, *args, columns=100):
    code, out, err = support.cached_run([fixture(name)] + list(args), columns=columns)
    if code != 0:
        raise AssertionError("md-render %s exited %d: %s" % (name, code, err))
    return out


def stripped(out):
    """Output lines without the left margin and trailing spaces."""
    return [ln.strip() for ln in out.splitlines()]


class WholeFileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code, cls.out, cls.err = support.cached_run([fixture("release-plan.md")])

    def test_exit_code_and_quiet_stderr(self):
        self.assertEqual(self.code, 0)
        self.assertEqual(self.err, "")

    def test_keeps_heading_and_paragraph_text(self):
        for text in ("Fernpad 2.4 release plan", "Goals", "Performance", "Accessibility", "Schedule",
                     "Freeze dates", "Risks", "Rollout", "General availability",
                     "Cold start must stay under 400 ms", "Everyone gets the update",
                     "Feature freeze", "Desktop team", "The sync server upgrade may slip."):
            self.assertIn(text, self.out)

    def test_strips_markdown_markers(self):
        self.assertNotRegex(self.out, r"(?m)^\s*#{1,6}\s")
        for marker in ("**", "`", "](", "|------|", "| Week |"):
            self.assertNotIn(marker, self.out)
        self.assertNotRegex(self.out, r"(?m)^\s*[-*+] ")

    def test_no_escape_bytes_when_piped(self):
        self.assertNotIn(support.ESC, self.out)

    def test_every_paragraph_word_survives(self):
        start = support.find_line("release-plan.md", "## Goals") + 2
        paragraph = support.source_lines("release-plan.md")[start:start + 3]
        self.assertTrue(paragraph[0].startswith("The release should"), paragraph)
        flat = " ".join(self.out.split())
        self.assertIn(" ".join(" ".join(paragraph).split()), flat)


class InlineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = render("inline.md")
        cls.flat = " ".join(cls.out.split())
        cls.color = render("inline.md", "--color=always")

    def test_emphasis_markers_removed(self):
        self.assertIn("Plain bold text, italic text, also italic, both at once, struck out and inline code.",
                      self.flat)
        for marker in ("**", "~~", "`", "_also italic_"):
            self.assertNotIn(marker, self.out)

    def test_intraword_underscores_and_single_tildes_stay(self):
        self.assertIn("Underscores inside words stay: snake_case_name and draft_v2_ too.", self.flat)
        self.assertIn("A single tilde means about: ~20 minutes, or 15~25 on a slow day.", self.flat)
        self.assertIsNone(support.codes_before(self.color, "v2"))
        self.assertIsNone(support.codes_before(self.color, "20 minutes"))

    def test_escaped_characters_are_literal(self):
        self.assertIn("Escaped *stars* stay literal.", self.flat)

    def test_link_url_inline_when_not_a_terminal(self):
        self.assertIn("the guide (https://example.com/guide)", self.flat)

    def test_reference_link_resolves_and_definition_is_hidden(self):
        self.assertIn("a reference (https://example.com/reference)", self.flat)
        self.assertNotIn("[ref]", self.out)
        self.assertEqual(self.out.count("https://example.com/reference"), 1)  # the link, not the definition

    def test_autolink_and_bare_url_print_once(self):
        for url in ("https://example.org/auto", "https://example.net/bare/path"):
            self.assertEqual(self.out.count(url), 1, url)
        self.assertNotIn("<https://", self.out)

    def test_image_shows_its_alt_text(self):
        self.assertIn("[image: diagram of the flow]", self.out)

    def test_hard_line_break(self):
        after = support.lines_after(self.out, "Line one ends with a hard break")
        self.assertTrue(after and after[0].strip() == "line two follows it.", after[:1])

    def test_footnote_marker(self):
        self.assertIn("marker[1]", self.out)

    def test_footnote_definition_is_shown(self):
        self.assertIn("[1]: Footnotes render as plain text.", self.flat)

    def test_color_styles(self):
        c = self.color
        self.assertRegex(c, r"\x1b\[[0-9;]*1[0-9;]*mbold text\x1b\[0m")
        self.assertRegex(c, r"\x1b\[[0-9;]*3[0-9;]*mitalic text\x1b\[0m")
        self.assertRegex(c, r"\x1b\[[0-9;]*9[0-9;]*mstruck out\x1b\[0m")
        self.assertRegex(c, r"\x1b\[[0-9;]*36[0-9;]*minline code\x1b\[0m")

    def test_color_links_are_osc8_hyperlinks(self):
        self.assertIn("\x1b]8;;https://example.com/guide\x1b\\the guide\x1b]8;;\x1b\\", self.color)
        self.assertIn("\x1b]8;;https://example.com/reference\x1b\\a reference\x1b]8;;\x1b\\", self.color)
        self.assertIn("\x1b]8;;https://example.org/auto\x1b\\https://example.org/auto\x1b]8;;\x1b\\", self.color)
        # With color the address lives in the hyperlink, not in the text.
        self.assertNotIn("(https://example.com/guide)", self.color)

    def test_urls_flag_prints_addresses_with_color(self):
        out = render("inline.md", "--color=always", "--urls")
        self.assertIn("(https://example.com/guide)", support.strip_sgr(out))


class FootnoteDefinitionTest(unittest.TestCase):
    """A footnote definition shows as text, however short, on a row of its own. A link reference
    definition shows nothing, even right after footnote definitions."""

    def render(self, doc, *args):
        code, out, err = support.cached_run(["-"] + list(args), stdin=doc)
        self.assertEqual((code, err), (0, ""))
        return out

    def test_one_word_definition_is_shown(self):
        out = self.render("Claim[^a].\n\n[^a]: https://example.com/source\n")
        self.assertEqual(stripped(out), ["Claim[a].", "", "[a]: https://example.com/source"])

    def test_one_word_definitions_look_like_longer_ones(self):
        one = "Claims[^a][^b].\n\n[^a]: https://example.com/one\n[^b]: <https://example.com/two>\n"
        longer = one.replace("]: ", "]: see ")
        for args in ((), ("--color=always",)):
            with self.subTest(args=args):
                self.assertEqual(self.render(longer, *args).replace("see ", ""), self.render(one, *args))

    def test_link_definitions_beside_footnotes_stay_hidden(self):
        doc = ("A claim[^a], a [link][ref] and [another][x^y].\n\n"
               "[^a]: https://example.com/source\n"
               "[ref]: https://example.com/reference\n"
               "[x^y]: https://example.com/caret\n"
               "[^b]: https://example.com/second\n")
        self.assertEqual(stripped(self.render(doc)), [
            "A claim[a], a link (https://example.com/reference) and another (https://example.com/caret).",
            "",
            "[a]: https://example.com/source",
            "",
            "[b]: https://example.com/second",
        ])

    def test_each_definition_starts_a_row(self):
        doc = ("Claims[^a][^b][^c].\n\n"
               "[^a]: https://example.com/a\n"
               "[^b]: https://example.com/b\n"
               "[^c]: A longer note that wraps\n"
               "onto the next line.\n")
        self.assertEqual(stripped(self.render(doc, "-w", "40")), [
            "Claims[a][b][c].",
            "",
            "[a]: https://example.com/a",
            "[b]: https://example.com/b",
            "[c]: A longer note that wraps onto the",
            "next line.",
        ])

    def test_link_definition_after_a_longer_definition_stays_hidden(self):
        for notes in (["[^1]: A note of several words."],
                      ["[^1]: https://example.com/one", "[^2]: A note of several words."],
                      ["[^1]: A note of several words.", "[^2]: https://example.com/two"]):
            with self.subTest(notes=notes):
                doc = "Notes[^1][^2] and a [link].\n\n" + "\n".join(notes) + "\n[link]: https://example.com/link\n"
                self.assertEqual(stripped(self.render(doc)), [
                    "Notes[1][2] and a link (https://example.com/link).",
                    "",
                ] + [n.replace("[^", "[") for n in notes])

    def test_link_definition_after_lines_indented_under_a_footnote_stays_hidden(self):
        doc = ("Claim[^a] and [r].\n\n"
               "[^a]: https://example.com/a\n"
               "    more text under the note\n"
               "[r]: https://example.com/r\n")
        self.assertEqual(stripped(self.render(doc)), [
            "Claim[a] and r (https://example.com/r).",
            "",
            "[a]: https://example.com/a more text under the note",
        ])


class HeadingTest(unittest.TestCase):
    DOC = "# One\n\n## Two\n\n### Three\n\n#### Four\n\n##### Five\n\n###### Six\n\nBody text.\n"

    @classmethod
    def setUpClass(cls):
        cls.plain = support.cached_run(["-"], stdin=cls.DOC, columns=60)[1]
        cls.color = support.cached_run(["-", "--color=always"], stdin=cls.DOC, columns=60)[1]

    def line_after(self, text):
        return support.lines_after(self.plain, text)[0]

    def test_all_titles_without_hashes(self):
        lines = stripped(self.plain)
        for title in ("One", "Two", "Three", "Four", "Five", "Six"):
            self.assertIn(title, lines)
        self.assertNotIn("#", self.plain)

    def test_level_one_is_padded_inside_its_bar(self):
        # The first heading sits in a reverse-video bar with a space on each side.
        self.assertEqual(self.plain.splitlines()[0].rstrip(), "   One")
        self.assertIn("7", support.codes_before(self.color, " One ") or [])  # 7 is reverse video

    def test_level_two_has_a_rule_under_it(self):
        self.assertRegex(self.line_after("Two").strip(), r"^─{20,}$")

    def test_lower_levels_have_no_rule(self):
        for title in ("Three", "Four", "Five", "Six"):
            self.assertNotIn("─", self.line_after(title), title)

    def test_levels_look_different(self):
        styles = {}
        for title in ("One", "Two", "Three", "Four", "Five"):
            m = re.search(r"\x1b\[([0-9;]*)m *%s\b" % title, self.color)
            self.assertIsNotNone(m, title)
            styles[title] = m.group(1)
        self.assertEqual(len(set(styles.values())), 5, styles)

    def test_setext_headings(self):
        doc = "Top title\n=========\n\nIntro.\n\nSub part\n--------\n\nBody.\n"
        out = support.cached_run(["-"], stdin=doc, columns=60)[1]
        self.assertNotIn("===", out)
        self.assertRegex(support.lines_after(out, "Sub part")[0].strip(), r"^─{20,}$")
        data = json.loads(support.cached_run(["-", "--json"], stdin=doc)[1])
        self.assertEqual([(s["level"], s["title"]) for s in data["sections"]], [(1, "Top title"), (2, "Sub part")])


class CodeBlockTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = render("code.md")
        cls.lines = stripped(cls.out)

    def block(self, opener):
        """The stripped lines of the code box that starts with opener, borders included."""
        i = self.lines.index(opener)
        j = self.lines.index("╰─", i)
        return self.lines[i:j + 1]

    def test_fenced_block_keeps_code_and_indentation(self):
        self.assertEqual(self.block("╭─ python"), [
            "╭─ python",
            "│ def greet(name):",
            "│     # say hello",
            '│     return "Hello, " + name',
            "╰─",
        ])

    def test_language_labels(self):
        for lang in ("python", "js", "bash", "json", "diff", "text"):
            self.assertIn("╭─ " + lang, self.lines)

    def test_code_text_is_not_treated_as_markdown(self):
        self.assertIn("│ console.log(`total: ${total}`);", self.lines)
        self.assertIn('│ export APP_HOME="$HOME/app"', self.lines)
        self.assertIn("│ **not bold in code**", self.lines)
        self.assertIn("│ # not a heading inside a fence", self.lines)

    def test_heading_inside_a_fence_is_not_a_section(self):
        data = json.loads(support.cached_run([fixture("code.md"), "--json"])[1])
        titles = [s["title"] for s in data["sections"]]
        self.assertNotIn("not a heading inside a fence", titles)
        self.assertIn("Plain fence", titles)

    def test_tilde_fence_holds_backtick_fences(self):
        i = self.lines.index("│ a fence inside a tilde fence")
        self.assertEqual(self.lines[i - 1], "│ ```")
        self.assertEqual(self.lines[i + 1], "│ ```")

    def test_indented_code_block(self):
        i = self.lines.index("│ indented code line one")
        self.assertEqual(self.lines[i - 1], "╭─")
        self.assertEqual(self.lines[i + 1], "│     indented more")

    def test_tab_shows_as_four_spaces(self):
        out = render("tabs.md")
        self.assertNotIn("\t", out)
        lines = stripped(out)
        i = lines.index("╭─ make")
        self.assertEqual(lines[i:i + 5], [
            "╭─ make",
            "│ labels:",
            "│     print-labels --size small shelf.tsv",
            "│         --dry-run",
            "╰─",
        ])

    def test_long_code_line_is_cut_not_wrapped(self):
        source = support.source_lines("code.md")
        long_line = next(ln for ln in source if ln.startswith("0123456789 0123456789"))
        out = self.out.splitlines()
        i = next(k for k, ln in enumerate(out) if ln.strip().startswith("│ 0123456789"))
        first = out[i].split("│ ", 1)[1]
        rest = out[i + 1].split("┆ ", 1)[1]
        self.assertEqual(first + rest, long_line)
        for ln in out:
            self.assertLessEqual(support.width(ln), 100)

    def test_syntax_colors(self):
        color = render("code.md", "--color=always", "-s", "Python")
        self.assertRegex(color, r"\x1b\[[0-9;]+mdef\x1b\[0m")
        self.assertRegex(color, r"\x1b\[[0-9;]+mreturn\x1b\[0m")
        self.assertRegex(color, r'\x1b\[[0-9;]+m"Hello, "\x1b\[0m')
        self.assertIn("greet(name):", support.strip_sgr(color))


class TableTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = render("tables.md")
        cls.narrow = render("tables.md", columns=40)

    def grid(self, out, header_text):
        """The output lines of the box-drawn table whose header row contains header_text."""
        lines = out.splitlines()
        i = next(k for k, ln in enumerate(lines) if header_text in ln and "│" in ln)
        top = i - 1
        bottom = next(k for k in range(i, len(lines)) if lines[k].strip().startswith("└"))
        return lines[top:bottom + 1]

    def test_box_drawing_borders(self):
        grid = [ln.strip() for ln in self.grid(self.out, "Size")]
        self.assertEqual(grid, [
            "┌───────┬───────┐",
            "│ Size  │ Price │",
            "╞═══════╪═══════╡",
            "│ Small │  3.50 │",
            "│ Large │  5.25 │",
            "└───────┴───────┘",
        ])

    def test_alignment(self):
        grid = [ln.strip() for ln in self.grid(self.out, "Center")]
        self.assertIn("│ a           │   b    │     c │", grid)
        self.assertIn("│ longer left │  mid   │  1234 │", grid)

    def test_pipes_inside_cells(self):
        grid = [ln.strip() for ln in self.grid(self.out, "Pattern")]
        self.assertIn("│ a|b     │ either a or b   │", grid)
        self.assertIn("│ x | y   │ an escaped pipe │", grid)

    def test_rows_line_up(self):
        for header in ("Size", "Center", "Pattern", "Component"):
            widths = {support.width(ln.strip()) for ln in self.grid(self.out, header)}
            self.assertEqual(len(widths), 1, header)

    def test_wide_table_wraps_cells_when_it_fits(self):
        grid = self.grid(self.out, "Component")
        self.assertTrue(any("Rebuild the" in ln for ln in grid))
        for ln in grid:
            self.assertLessEqual(support.width(ln), 100)

    def test_header_only_table(self):
        grid = [ln.strip() for ln in self.grid(self.out, "Region")]
        self.assertEqual(len(grid), 4, grid)  # top border, header, header rule, bottom border
        part = self.narrow.split("Header only", 1)[1]
        self.assertNotIn("┌", part)
        for word in ("Region", "Primary", "contact", "Escalation", "cadence", "Notes"):
            self.assertRegex(part, r"\b%s\b" % word)  # whole words, not cut into a grid
        self.assertIn("Text after the header only table.", part)

    def test_wide_table_becomes_cards_when_narrow(self):
        part = self.narrow.split("Wide table", 1)[1].split("Header only", 1)[0]
        self.assertNotIn("┌", part)
        self.assertNotIn("│", part)
        cards = stripped(part)
        for title in ("▍ Editor core", "▍ Search index", "▍ Sync client"):
            self.assertIn(title, cards)
        for entry in ("Current version: 2.3.1", "Target version: 2.4.0", "Owner team: Desktop", "Status: Blocked"):
            self.assertIn(entry, cards)
        self.assertIn("Text after the wide table.", cards)
        for ln in self.narrow.splitlines():
            self.assertLessEqual(support.width(ln), 40)

    def test_small_tables_stay_grids_when_narrow(self):
        self.assertIn("│ Small │  3.50 │", stripped(self.narrow))

    def test_cjk_cells_line_up(self):
        out = render("unicode.md")
        grid = self.grid(out, "名前")
        self.assertEqual(len({support.width(ln) for ln in grid}), 1, grid)
        self.assertIn("│ 한국어 │ 333   │", [ln.strip() for ln in grid])


class ListTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = render("lists.md")
        cls.raw = cls.out.splitlines()
        cls.lines = stripped(cls.out)

    def indent(self, text):
        line = next(ln for ln in self.raw if ln.strip() == text)
        return len(line) - len(line.lstrip(" "))

    def test_bullets_by_depth(self):
        for line in ("• Tent", "• Sleeping bag", "◦ Liner", "▪ Spare liner", "◦ Pillow", "• Stove"):
            self.assertIn(line, self.lines)

    def test_nesting_indents(self):
        self.assertLess(self.indent("• Sleeping bag"), self.indent("◦ Liner"))
        self.assertLess(self.indent("◦ Liner"), self.indent("▪ Spare liner"))
        self.assertEqual(self.indent("◦ Liner"), self.indent("◦ Pillow"))

    def test_ordered_list_keeps_its_start_number(self):
        i = self.lines.index("3. Check the weather")
        self.assertEqual(self.lines[i + 1:i + 3], ["4. Pack the car", "5. Leave early"])

    def test_task_marks(self):
        self.assertIn("✓ Book the campsite", self.lines)
        self.assertIn("☐ Buy fuel", self.lines)
        self.assertIn("✓ Charge the lamp", self.lines)  # [X] counts as done
        self.assertNotIn("[x]", self.out)
        self.assertNotIn("[ ]", self.out)

    def test_done_tasks_are_dimmed(self):
        color = render("lists.md", "--color=always")
        self.assertIn("2", support.codes_before(color, "Book the campsite") or [])  # 2 is dim
        self.assertNotIn("2", support.codes_before(color, "Buy fuel") or [])

    def test_loose_list_keeps_blank_lines(self):
        i = self.lines.index("• The first item has a paragraph.")
        self.assertEqual(self.lines[i + 1], "")
        self.assertEqual(self.lines[i + 2], "• The second item follows a blank line.")

    def test_code_inside_a_list_item(self):
        i = self.lines.index("1. Install the tool:")
        self.assertEqual(self.lines[i + 2:i + 5], ["╭─ sh", "│ make install", "╰─"])
        self.assertGreater(self.indent("╭─ sh"), self.indent("1. Install the tool:"))
        self.assertIn("2. Run it.", self.lines)


class QuoteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = render("quotes.md")
        cls.lines = stripped(cls.out)

    def test_quote_bar_and_lazy_lines(self):
        self.assertIn("│ Measure twice and cut once.", self.lines)
        self.assertNotIn(">", self.out)

    def test_nested_quote(self):
        self.assertIn("│ Outer line", self.lines)
        self.assertIn("│ │ Inner line", self.lines)

    def test_github_alert_labels(self):
        for label, text in (("Note", "Notes carry extra context."), ("Tip", "Tips make a task easier."),
                            ("Important", "Important text needs attention."),
                            ("Warning", "Warnings flag a risk."),
                            ("Caution", "Caution marks a step that can lose data.")):
            i = self.lines.index("│ " + label)
            self.assertEqual(self.lines[i + 1], "│ " + text)
        self.assertNotIn("[!", self.out)

    def test_alert_labels_have_their_own_colors(self):
        color = render("quotes.md", "--color=always")
        styles = set()
        for label in ("Note", "Tip", "Important", "Warning", "Caution"):
            m = re.search(r"\x1b\[([0-9;]+)m│ %s\x1b\[0m" % label, color)
            self.assertIsNotNone(m, label)
            styles.add(m.group(1))
        self.assertEqual(len(styles), 5, styles)


class FrontMatterTest(unittest.TestCase):
    """Front matter shows as dim key lines above the document, without its --- fences."""

    @classmethod
    def setUpClass(cls):
        cls.out = render("front-matter.md")
        cls.lines = stripped(cls.out)

    def test_keys_show_before_the_title(self):
        self.assertEqual(self.lines[:3], ["title: Tomato soup", "serves: 4", "tags: [soup, winter]"])
        self.assertGreater(self.lines.index("Tomato soup"), 3)

    def test_fences_are_not_rules_or_headings(self):
        self.assertNotIn("---", self.out)
        before_title = self.lines[:self.lines.index("Tomato soup")]
        self.assertFalse(any(ln and set(ln) == {"─"} for ln in before_title), before_title)

    def test_keys_are_dim(self):
        color = render("front-matter.md", "--color=always")
        self.assertRegex(color, r"\x1b\[2mtitle: Tomato soup\x1b\[0m")

    def test_outline_ignores_front_matter(self):
        data = json.loads(support.cached_run([fixture("front-matter.md"), "--json"])[1])
        self.assertEqual(data["title"], "Tomato soup")
        self.assertEqual([s["title"] for s in data["sections"]], ["Tomato soup", "Ingredients", "Method"])
        self.assertEqual(data["lines"], len(support.source_lines("front-matter.md")))
        self.assertEqual(data["sections"][0]["start"], support.find_line("front-matter.md", "# Tomato soup") + 1)

    def test_a_section_does_not_repeat_front_matter(self):
        out = render("front-matter.md", "-s", "Method")
        self.assertNotIn("serves", out)
        self.assertIn("Simmer everything", out)


class HtmlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = render("html.md")
        cls.flat = " ".join(cls.out.split())

    def test_tags_are_removed_and_text_kept(self):
        for tag in ("<p", "</p>", "<div", "<details", "<summary", "<b>", "<kbd>", "<a ", "<span", "<img", "<br"):
            self.assertNotIn(tag, self.out)
        self.assertIn("A bold word inside a div.", self.flat)
        self.assertIn("Custom element text stays readable.", self.flat)  # unknown tags in a block go too
        self.assertNotIn("x-badge", self.out)
        self.assertIn("Press Ctrl + S to save", self.flat)
        self.assertIn("a span keeps its text.", self.flat)

    def test_image_alt_text(self):
        self.assertIn("[image: Project logo]", self.out)

    def test_details_summary(self):
        self.assertIn("▸ Show the build steps", self.out)
        self.assertIn("Run the build, then the tests.", self.out)

    def test_html_link_keeps_its_address(self):
        self.assertIn("the help page (https://example.com/help)", self.flat)

    def test_comments_are_hidden(self):
        self.assertNotIn("hidden comment", self.out)
        self.assertNotIn("<!--", self.out)

    def test_unknown_tags_stay_as_typed(self):
        self.assertIn("run app <FILE> to open a file.", self.flat)


class UnicodeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = render("unicode.md")

    def test_cjk_and_emoji_text_survive(self):
        for text in ("多言語のメモ", "这是一个测试段落，包含中文字符和 English words 混合在一起。",
                     "日本語のテキストと絵文字 \U0001F680 と \U0001F44D\U0001F3FD を含む行です。",
                     "a family \U0001F468\u200d\U0001F469\u200d\U0001F467,"):
            self.assertIn(text, self.out)

    def test_combining_accent_is_kept(self):
        self.assertIn("cafe\u0301 with a combining accent.", self.out)

    def test_cjk_wraps_within_the_width(self):
        out = render("unicode.md", columns=24)
        for ln in out.splitlines():
            self.assertLessEqual(support.width(ln), 24, ln)
        self.assertIn("这是", out)


class EncodingTest(unittest.TestCase):
    def test_crlf_line_endings(self):
        out = render("crlf.md")
        if os.name != "nt":
            self.assertNotIn("\r", out)
        self.assertIn("Windows style text over two lines.", " ".join(out.split()))
        data = json.loads(support.cached_run([fixture("crlf.md"), "--json"])[1])
        self.assertEqual([s["title"] for s in data["sections"]], ["Line endings", "First", "Second"])

    def test_crlf_on_standard_input(self):
        # Files are read with universal newlines; standard input on POSIX is not.
        with open(fixture("crlf.md"), "rb") as fh:
            data = fh.read()
        self.assertIn(b"\r\n", data)
        code, out, err = support.cached_run(["-"], stdin=data)
        self.assertEqual(code, 0, err)
        raw = support.cached_run(["-", "--raw"], stdin=data)[1]
        if os.name != "nt":
            self.assertNotIn("\r", out)
            self.assertNotIn("\r", raw)
        self.assertIn("Windows style text over two lines.", " ".join(out.split()))
        self.assertEqual(raw, support.source_text("crlf.md").rstrip("\n") + "\n")

    def test_byte_order_mark(self):
        out = render("bom.md")
        self.assertNotIn("\ufeff", out)
        self.assertNotIn("#", out)
        self.assertEqual(out.splitlines()[0].strip(), "Byte order mark")
        data = json.loads(support.cached_run([fixture("bom.md"), "--json"])[1])
        self.assertEqual(data["title"], "Byte order mark")
        self.assertEqual(data["sections"][0]["level"], 1)

    def test_invalid_utf8_is_replaced_not_fatal(self):
        code, out, err = support.cached_run([fixture("invalid-utf8.md")])
        self.assertEqual(code, 0, err)
        self.assertIn("Good text, then bad bytes", out)
        self.assertIn("\ufffd", out)
        self.assertIn("Still readable.", out)
        self.assertEqual(err, "")

    def test_empty_file(self):
        code, out, err = support.cached_run([fixture("empty.md")])
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "")
        self.assertEqual(err, "")


class RuleTest(unittest.TestCase):
    def test_thematic_break_spans_the_text_width(self):
        out = support.cached_run(["-"], stdin="Above\n\n---\n\nBelow\n", columns=60)[1]
        rule = support.lines_after(out, "Above")[1].strip()
        self.assertRegex(rule, r"^─+$")
        self.assertEqual(support.width(rule), 56)  # 60 columns less a 2 column margin each side


if __name__ == "__main__":
    unittest.main()
