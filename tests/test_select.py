"""Picking parts of a file: sections, queries, line ranges, file targets, outlines, raw source."""
import json
import os
import sys
import unittest

try:
    from . import support
except ImportError:  # run as plain modules: python -m unittest discover -s tests
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import support

PLAN = support.fixture("release-plan.md")
HANDBOOK = support.fixture("handbook.md")
TABLES = support.fixture("tables.md")
CODE = support.fixture("code.md")
ODD = support.fixture("Notes #1.md")
TABS = support.fixture("tabs.md")


def ok(args, **kw):
    code, out, err = support.cached_run(args, **kw)
    if code != 0:
        raise AssertionError("md-render %s exited %d: %s" % (" ".join(args), code, err))
    return out


def parts(out):
    """[(crumbs, (first, last) or None)] for each part header in the output."""
    return [(support.crumbs(h), support.line_range(h)) for h in support.part_headers(out)]


def section(name, heading, after=None):
    """(first, last) 1-based lines of the section that starts at the line heading (the first
    one below the line after, if given), ending before the next heading of the same or a
    higher level, without trailing blank lines. For fixtures without code blocks."""
    lines = support.source_lines(name)
    start = support.find_line(name, heading, support.find_line(name, after) if after else 0)
    level = len(heading) - len(heading.lstrip("#"))
    end = len(lines)
    for k in range(start + 1, len(lines)):
        stripped = lines[k].lstrip("#")
        if lines[k].startswith("#") and stripped.startswith(" ") and len(lines[k]) - len(stripped) <= level:
            end = k
            break
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return start + 1, end


class SectionByTitleTest(unittest.TestCase):
    def test_title_is_case_insensitive(self):
        for query in ("Schedule", "schedule", "SCHEDULE"):
            with self.subTest(query=query):
                out = ok([PLAN, "-s", query])
                self.assertEqual(parts(out), [("Schedule", section("release-plan.md", "## Schedule"))])

    def test_section_includes_its_subsections_and_nothing_after(self):
        out = ok([PLAN, "-s", "Schedule"])
        for text in ("Feature freeze", "Freeze dates", "Holidays move the schedule"):
            self.assertIn(text, out)
        for text in ("Risks", "sync", "Rollout"):
            self.assertNotIn(text, out)

    def test_title_prefix_and_partial_words(self):
        self.assertEqual(parts(ok([PLAN, "-s", "general avail"]))[0][0], "Rollout › General availability")
        self.assertEqual(parts(ok([PLAN, "-s", "freeze"]))[0][0], "Schedule › Freeze dates")

    def test_same_title_twice_gives_both(self):
        self.assertEqual([c for c, _ in parts(ok([PLAN, "-s", "Notes"]))],
                         ["Schedule › Notes", "Risks › Notes"])

    def test_document_title_gives_the_whole_file(self):
        out = ok([PLAN, "-s", "Fernpad 2.4 release plan"])
        self.assertEqual(parts(out)[0][1], (1, len(support.source_lines("release-plan.md"))))
        self.assertIn("Everyone gets the update", out)


class SectionByNumberAndPathTest(unittest.TestCase):
    def test_number(self):
        out = ok([PLAN, "-s", "2.1"])
        self.assertEqual(parts(out), [("Schedule › Freeze dates", section("release-plan.md", "### Freeze dates"))])
        self.assertIn("The branch is cut on the Monday of week 1.", out)

    def test_top_level_number(self):
        self.assertEqual(parts(ok([PLAN, "-s", "4"]))[0][0], "Rollout")

    def test_path(self):
        out = ok([PLAN, "-s", "Risks > Notes"])
        self.assertEqual(parts(out), [("Risks › Notes", section("release-plan.md", "### Notes", after="## Risks"))])
        self.assertIn("The sync upgrade is the risk to watch.", out)
        self.assertNotIn("Holidays", out)

    def test_path_with_the_arrow_the_header_shows(self):
        self.assertEqual(parts(ok([PLAN, "-s", "Schedule › Notes"]))[0][0], "Schedule › Notes")

    def test_repeated_sections_and_nesting(self):
        out = ok([PLAN, "-s", "Goals", "-s", "Rollout"])
        self.assertEqual([c for c, _ in parts(out)], ["Goals", "Rollout"])
        # A section inside another one asked for is not shown twice.
        out = ok([PLAN, "-s", "Schedule", "-s", "Freeze dates"])
        self.assertEqual([c for c, _ in parts(out)], ["Schedule"])


class SelfNumberedTest(unittest.TestCase):
    """A document that numbers its own headings ('## 3. Operations') is addressed by them."""

    def test_number_means_the_documents_number(self):
        out = ok([HANDBOOK, "-s", "3"])
        self.assertEqual(parts(out), [("3. Operations", section("handbook.md", "## 3. Operations"))])
        self.assertIn("Restart the queue workers", out)
        self.assertNotIn("Setup", out)

    def test_sub_number(self):
        out = ok([HANDBOOK, "-s", "2.1"])
        self.assertEqual(parts(out)[0][0], "2. Setup › 2.1 Requirements")
        self.assertIn("4 GB of memory", out)

    def test_outline_uses_the_documents_numbers(self):
        data = json.loads(ok([HANDBOOK, "--json"]))
        self.assertEqual(data["numbered_by"], "document")
        nums = {s["title"]: s["num"] for s in data["sections"]}
        self.assertEqual(nums["3. Operations"], "3")
        self.assertEqual(nums["2.2 First run"], "2.2")
        self.assertEqual(nums["Overview"], "")

    def test_plain_document_is_numbered_by_md_render(self):
        data = json.loads(ok([PLAN, "--json"]))
        self.assertEqual(data["numbered_by"], "md-render")


class SectionErrorTest(unittest.TestCase):
    def test_no_match_exits_2_with_a_suggestion(self):
        code, out, err = support.cached_run([PLAN, "-s", "Shedule"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("no section in", err)
        self.assertIn("'Shedule'", err)
        self.assertIn("'Schedule'", err)  # the close match
        self.assertIn("--toc", err)

    def test_number_out_of_range(self):
        code, out, err = support.cached_run([PLAN, "-s", "9.9"])
        self.assertEqual(code, 2)
        self.assertIn("no section in", err)

    def test_one_miss_among_hits_still_shows_the_hits(self):
        code, out, err = support.cached_run([PLAN, "-s", "Beta", "-s", "qqqq"])
        self.assertEqual(code, 0)
        self.assertIn("'qqqq'", err)
        self.assertEqual(parts(out)[0][0], "Rollout › Beta")


class QueryTest(unittest.TestCase):
    def test_best_match_first(self):
        # "beta" appears in the intro and the schedule too, but the Beta section is the best match.
        out = ok([PLAN, "-q", "beta", "-n", "1"])
        self.assertEqual([c for c, _ in parts(out)], ["Rollout › Beta"])

    def test_top_limits_the_count(self):
        out = ok([PLAN, "-q", "sync"])
        self.assertEqual([c for c, _ in parts(out)], ["Risks", "Risks › Notes"])  # document order
        out = ok([PLAN, "-q", "sync", "-n", "1"])
        self.assertEqual([c for c, _ in parts(out)], ["Risks › Notes"])  # the stronger match

    def test_quoted_phrase(self):
        out = ok([PLAN, "-q", '"quiet weeks"'])
        self.assertEqual([c for c, _ in parts(out)], ["Rollout › General availability"])

    def test_query_words_are_highlighted_in_color(self):
        out = ok([PLAN, "-q", "sync", "-n", "1", "--color=always"])
        self.assertIn("43", support.codes_before(out, "sync") or [])

    def test_no_match_exits_2(self):
        code, out, err = support.cached_run([PLAN, "-q", "zzzz"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("'zzzz'", err)

    def test_only_common_words_says_so(self):
        for args, stdin in (([PLAN, "-q", "the of"], None),
                            (["-", "-q", "the of"], "# Notes\n\nthe of\n"),
                            ([PLAN, "--pane", "-q", "the of"], None)):  # no pane opens for nothing
            with self.subTest(args=args):
                code, out, err = support.cached_run(args, stdin=stdin)
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(len(err.splitlines()), 1, err)
                self.assertIn("the of", err)
                self.assertIn("common words", err)

    def test_only_common_words_is_said_once_for_several_files(self):
        code, out, err = support.cached_run([PLAN, HANDBOOK, "-q", "how to"])
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(len(err.splitlines()), 1, err)
        self.assertIn("common words", err)

    def test_common_words_beside_a_section_still_show_the_section(self):
        code, out, err = support.cached_run([PLAN, "-s", "Beta", "-q", "the"])
        self.assertEqual(code, 0, err)
        self.assertEqual([c for c, _ in parts(out)], ["Rollout › Beta"])
        self.assertIn("common words", err)

    def test_common_words_with_a_missing_file_name_only_the_file(self):
        code, out, err = support.cached_run([support.fixture("no-such-file.md"), "-q", "the of"])
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(len(err.splitlines()), 1, err)
        self.assertIn("no-such-file.md", err)

    def test_query_without_words_says_so(self):
        for query in ("   ", "\t", "...", '""'):
            with self.subTest(query=query):
                code, out, err = support.cached_run([PLAN, "-q", query])
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(len(err.splitlines()), 1, err)
                self.assertIn("no words", err)
                self.assertNotIn("common words", err)


class LineRangeTest(unittest.TestCase):
    def table_lines(self):
        start = support.find_line("release-plan.md", "| Week | Milestone | Owner |")
        end = support.find_line("release-plan.md", "### Freeze dates")
        lines = support.source_lines("release-plan.md")
        while not lines[end - 1].strip():
            end -= 1
        return start + 1, end

    def test_range_inside_a_table_widens_to_the_table(self):
        first, last = self.table_lines()
        out = ok([PLAN, "-l", "%d-%d" % (first + 2, first + 3)])
        self.assertEqual(parts(out), [("Schedule", (first, last))])
        for text in ("│ Week", "Feature freeze", "General availability", "┌", "└"):
            self.assertIn(text, out)

    def test_range_inside_a_code_block_widens_to_the_block(self):
        fence = support.find_line("code.md", "```python")
        out = ok([CODE, "-l", "%d-%d" % (fence + 3, fence + 3)])
        self.assertEqual(parts(out), [("Python", (fence + 1, fence + 5))])
        self.assertIn("╭─ python", out)
        self.assertIn("│ def greet(name):", out)
        self.assertIn("╰─", out)

    def test_single_line_gives_its_paragraph(self):
        first = support.find_line("release-plan.md", "# Fernpad 2.4 release plan") + 3
        out = ok([PLAN, "-l", str(first + 1)])
        self.assertEqual(parts(out), [("", (first, first + 3))])
        self.assertIn("Fernpad is a small offline notes app.", out)
        self.assertIn("work too.", out)
        self.assertNotIn("Goals", out)

    def test_several_ranges(self):
        out = ok([PLAN, "-l", "1-1", "-l", "56-58"])
        self.assertEqual([r for _, r in parts(out)], [(1, 1), (56, 58)])

    def test_reversed_range_is_read_low_to_high(self):
        forward = ok([PLAN, "-l", "52-58"])
        self.assertEqual([r for _, r in parts(forward)], [(52, 58)])
        for spec in ("58-52", "58:52", "58..52"):
            with self.subTest(spec=spec):
                self.assertEqual(ok([PLAN, "-l", spec]), forward)

    def test_bad_range_exits_2(self):
        code, out, err = support.cached_run([PLAN, "-l", "abc"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("line range", err)
        self.assertIn("'abc'", err)

    def test_range_past_the_end_is_clamped(self):
        n = len(support.source_lines("release-plan.md"))
        out = ok([PLAN, "-l", "%d-%d" % (n - 2, n + 50)])
        self.assertEqual(parts(out)[0][1], (n - 2, n))


class TargetTest(unittest.TestCase):
    def test_file_hash_section(self):
        out = ok([PLAN + "#Freeze dates"])
        self.assertEqual(parts(out), [("Schedule › Freeze dates", section("release-plan.md", "### Freeze dates"))])

    def test_file_hash_number_and_path(self):
        self.assertEqual(parts(ok([PLAN + "#4.1"]))[0][0], "Rollout › Beta")
        self.assertEqual(parts(ok([PLAN + "#Risks > Notes"]))[0][0], "Risks › Notes")

    def test_file_colon_range(self):
        first = support.find_line("release-plan.md", "### Beta") + 1
        out = ok(["%s:%d-%d" % (PLAN, first, first + 3)])
        self.assertEqual(parts(out), [("Rollout › Beta", (first, first + 3))])
        self.assertIn("The beta goes to ten percent of users", out)
        self.assertEqual(ok(["%s:%d-%d" % (PLAN, first + 3, first)]), out)  # reversed reads the same

    def test_hash_in_the_file_name(self):
        out = ok([ODD])
        self.assertIn("Odd file name", out)
        self.assertIn("Text in the second part.", out)
        out = ok([ODD + "#Second part"])
        self.assertEqual([c for c, _ in parts(out)], ["Second part"])
        self.assertNotIn("first part", out)

    def test_several_files(self):
        out = ok([ODD, support.fixture("bom.md")])
        headers = support.part_headers(out)
        self.assertEqual(len(headers), 2)
        self.assertIn("Notes #1.md", headers[0])
        self.assertIn("bom.md", headers[1])
        self.assertIn("Text in the second part.", out)
        self.assertIn("Text after a byte order mark.", out)

    def test_several_targets_with_their_own_parts(self):
        out = ok([PLAN + "#Beta", HANDBOOK + "#3"])
        self.assertEqual([c for c, _ in parts(out)], ["Rollout › Beta", "3. Operations"])


class OutlineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = ok([PLAN, "--toc"])
        cls.data = json.loads(ok([PLAN, "--json"]))

    def test_toc_first_line_names_the_file_and_its_length(self):
        first = self.text.splitlines()[0]
        self.assertIn("release-plan.md", first)
        self.assertIn("%d lines" % len(support.source_lines("release-plan.md")), first)

    def test_toc_lists_numbers_titles_and_ranges(self):
        lines = [ln.strip() for ln in self.text.splitlines()[1:]]
        expected = []
        for s in self.data["sections"]:
            lead = (s["num"] + "  ") if s["num"] else ""
            expected.append("%s%s  L%d-%d" % (lead, s["title"], s["start"], s["end"]))
        self.assertEqual(lines, expected)
        self.assertIn("2.1  Freeze dates  L32-34", lines)

    def test_toc_indents_by_depth(self):
        def indent(text):
            line = next(ln for ln in self.text.splitlines() if text in ln)
            return len(line) - len(line.lstrip(" "))
        self.assertLess(indent("Schedule"), indent("Freeze dates"))
        self.assertEqual(indent("Goals"), indent("Rollout"))

    def test_toc_of_a_file_without_headings(self):
        out = ok([support.fixture("empty.md"), "--toc"])
        self.assertIn("0 lines", out)
        self.assertIn("(no headings)", out)

    def test_toc_of_several_files(self):
        out = ok([ODD, support.fixture("bom.md"), "--toc"])
        self.assertIn("Odd file name", out)
        self.assertIn("Byte order mark", out)
        self.assertLess(out.index("Notes #1.md"), out.index("bom.md"))

    def test_json_schema(self):
        d = self.data
        self.assertEqual(set(d), {"file", "lines", "title", "numbered_by", "sections"})
        self.assertTrue(os.path.samefile(d["file"], PLAN))
        self.assertEqual(d["lines"], len(support.source_lines("release-plan.md")))
        self.assertEqual(d["title"], "Fernpad 2.4 release plan")
        self.assertEqual(d["numbered_by"], "md-render")
        self.assertEqual(len(d["sections"]), 12)
        for s in d["sections"]:
            with self.subTest(section=s["title"]):
                self.assertEqual(set(s), {"num", "level", "title", "path", "start", "end"})
                self.assertIsInstance(s["num"], str)
                self.assertIsInstance(s["level"], int)
                self.assertIsInstance(s["path"], str)
                self.assertTrue(1 <= s["start"] <= s["end"] <= d["lines"], s)

    def test_json_start_points_at_the_heading(self):
        lines = support.source_lines("release-plan.md")
        for s in self.data["sections"]:
            heading = lines[s["start"] - 1]
            self.assertTrue(heading.startswith("#" * s["level"] + " "), heading)
            self.assertIn(s["title"], heading)

    def test_json_end_is_the_last_line_of_the_section(self):
        for s in self.data["sections"]:
            if s["title"] in ("Schedule", "Freeze dates", "Rollout"):
                heading = "#" * s["level"] + " " + s["title"]
                self.assertEqual((s["start"], s["end"]), section("release-plan.md", heading))

    def test_json_numbers_and_paths(self):
        by_title = {s["title"]: s for s in self.data["sections"]}
        self.assertEqual(by_title["Fernpad 2.4 release plan"]["num"], "")
        self.assertEqual(by_title["Fernpad 2.4 release plan"]["path"], "")
        self.assertEqual(by_title["Freeze dates"]["num"], "2.1")
        self.assertEqual(by_title["Freeze dates"]["path"], "Schedule › Freeze dates")
        self.assertEqual(by_title["General availability"]["num"], "4.2")
        self.assertEqual(by_title["General availability"]["level"], 3)

    def test_json_one_object_per_file(self):
        out = ok([ODD, support.fixture("bom.md"), "--json"])
        rows = [json.loads(line) for line in out.splitlines() if line.strip()]
        self.assertEqual([r["title"] for r in rows], ["Odd file name", "Byte order mark"])

    def test_json_of_an_empty_file(self):
        d = json.loads(ok([support.fixture("empty.md"), "--json"]))
        self.assertEqual((d["lines"], d["title"], d["sections"]), (0, None, []))

    def test_toc_with_a_section_shows_both(self):
        out = ok([PLAN, "--toc", "-s", "Beta"])
        self.assertIn("2.1  Freeze dates  L32-34", out)
        self.assertEqual(parts(out)[0][0], "Rollout › Beta")
        self.assertIn("The beta goes to ten percent of users", out)


class RawTest(unittest.TestCase):
    def test_raw_section_is_the_exact_source(self):
        first, last = section("release-plan.md", "## Schedule")
        lines = support.source_lines("release-plan.md")
        out = ok([PLAN, "-s", "Schedule", "--raw"])
        self.assertEqual(out, "\n".join(lines[first - 1:last]) + "\n")

    def test_raw_whole_file(self):
        for name in ("release-plan.md", "code.md", "tables.md", "front-matter.md", "tabs.md"):
            with self.subTest(name=name):
                out = ok([support.fixture(name), "--raw"])
                self.assertEqual(out, support.source_text(name).rstrip("\n") + "\n")

    def test_raw_keeps_tabs_in_every_selection(self):
        lines = support.source_lines("tabs.md")
        fence = support.find_line("tabs.md", "```make")
        shelf = support.find_line("tabs.md", "item\tcount\tshelf")
        build = lines[support.find_line("tabs.md", "## Build"):fence + 5]  # down to the closing fence
        with open(TABS, "rb") as fh:
            data = fh.read()
        cases = (
            ([TABS, "--raw"], None, lines),
            (["-", "--raw"], data, lines),
            ([TABS, "--raw", "-s", "Build"], None, build),
            ([TABS + "#Build", "--raw"], None, build),
            (["-", "--raw", "-s", "Build"], data, build),
            ([TABS, "--raw", "-s", "Build", "--pane"], None, build),  # no tmux or Rex here, so printed in place
            ([TABS, "--raw", "-l", str(fence + 3)], None, lines[fence:fence + 5]),  # widened to the code block
            ([TABS, "--raw", "-l", "%d-%d" % (shelf + 1, shelf + 2)], None, lines[shelf:shelf + 2]),
            (["%s:%d-%d" % (TABS, shelf + 1, shelf + 3), "--raw"], None, lines[shelf:shelf + 3]),
        )
        for args, stdin, expected in cases:
            with self.subTest(args=args):
                self.assertIn("\t", "\n".join(expected))
                self.assertEqual(ok(args, stdin=stdin), "\n".join(expected) + "\n")

    def test_raw_in_a_pane_keeps_tabs_and_fits_the_pane(self):
        # The pane runs md-render --in-pane. With no terminal and no less on PATH, it prints the
        # text, then asks for Return, which the empty standard input answers.
        code, out, err = support.run([TABS, "--raw", "--in-pane"], columns=40, env_extra={"PATH": os.devnull})
        self.assertEqual(code, 0, err)
        lines = out.replace("(press Return to close)", "").splitlines()
        header = lines[0]
        self.assertTrue(header.lstrip().startswith("── "), header)  # the part header, then a blank line
        margin = len(header) - len(header.lstrip(" "))
        body = lines[2:]
        for ln in body:
            self.assertLessEqual(support.cells(ln), 40, ln)  # terminals stop a tab every 8 columns
        self.assertTrue(any("\t" in ln for ln in body))
        self.assertEqual("".join(ln[margin:] for ln in body), "".join(support.source_lines("tabs.md")))

    def test_raw_line_range_is_widened_like_a_render(self):
        start = support.find_line("tables.md", "| Pattern | Meaning |")
        lines = support.source_lines("tables.md")
        out = ok([TABLES, "-l", "%d" % (start + 3), "--raw"])
        self.assertEqual(out, "\n".join(lines[start:start + 4]) + "\n")

    def test_raw_several_parts_are_separated_by_a_blank_line(self):
        lines = support.source_lines("release-plan.md")
        a1, b1 = section("release-plan.md", "### Freeze dates")
        a2, b2 = section("release-plan.md", "### General availability")
        out = ok([PLAN, "-s", "Freeze dates", "-s", "4.2", "--raw"])
        self.assertEqual(out, "\n".join(lines[a1 - 1:b1]) + "\n\n" + "\n".join(lines[a2 - 1:b2]) + "\n")

    def test_raw_crlf_file_has_no_carriage_returns(self):
        out = ok([support.fixture("crlf.md"), "--raw"])
        if os.name != "nt":
            self.assertNotIn("\r", out)
        self.assertEqual(out, support.source_text("crlf.md").rstrip("\n") + "\n")


if __name__ == "__main__":
    unittest.main()
