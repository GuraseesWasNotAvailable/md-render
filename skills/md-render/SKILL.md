---
name: md-render
description: "Shows a Markdown (.md) file, or just the part that answers the question, in a terminal pane beside the chat (tmux or Rex). Use it whenever the user wants to see or read one (show me, open, pull up, a report, plan, notes, README) and right after writing a report for them to read."
---

# md-render, Markdown in a pane beside the chat

`md-render` renders Markdown in the terminal, either the whole file or only the sections or lines asked for. With `--pane` it opens the result in a tmux or Rex pane beside the chat. The pane re-renders when it is resized and closes on `q`. If `md-render` is not installed, ask the user to install it with `pipx install git+https://github.com/GuraseesWasNotAvailable/md-render`.

Open a pane only when the user is talking with you directly. A subagent, a background task or a scheduled run should not open one, because the pane would appear in the user's terminal without them asking. Name the file and the section in your result instead.

## Show the relevant part

1. **Find the file.** Use the path the user gives. Otherwise look where they work, such as the project folder, its docs and recent reports (`find . -name '*.md' -mtime -14`). If more than one file fits, ask which one in a single line.
2. **Find the part.**
   - `md-render FILE --json` gives the outline, with each section's number, title, path and line range.
   - `grep -n -i -E 'word|synonym' FILE` finds where the user's words appear.
   - `md-render FILE -q "their words" -P --color=never` shows what md-render's own ranking picks, as plain text you can read.
   - Read the candidate lines when the choice is not obvious. Show the smallest set of sections or line ranges that answers the question. Show the whole file only when the user asks for the file.
3. **Open it.** Run `md-render FILE -s 'Section title' --pane --no-focus`. Repeat `-s` for more sections, add `-l A-B` for part of a long section and `--hl word` to highlight a word. Copy section titles from the outline. The command prints the new pane's id and each part it shows, with line ranges.
4. **Check** when it matters. `tmux capture-pane -p -t ID | head -20` in tmux, or `rex capture -b ID --trim | head -20` in Rex, shows what the pane displays.
5. **Reply** in a line or two. Say what is on screen (section names, line ranges) and that `q` in the pane closes it. Do not paste the excerpt into the chat when the pane opened.

## When no pane opens

When `--pane` cannot open a pane, it prints in place and says so on stderr. That happens outside tmux and Rex, and also when the split fails. If the command does not print `md-render: opened`, no pane opened. The output stays in your tool result, where the user cannot see it. Quote the relevant excerpt in the reply instead, kept short, and give the command they can run themselves, such as `md-render FILE -s 'Section'`.

## Reference

| Use | Command |
|---|---|
| Whole file, paged when long | `md-render FILE` |
| Outline | `md-render FILE --toc` (or `--json`) |
| Sections by title, number or path | `md-render FILE -s Results -s 2.1 -s 'Results > Costs'` |
| Best-matching sections | `md-render FILE -q "rate limit" -n 3` |
| Lines, widened to whole tables and code blocks | `md-render FILE -l 120-180`, and `-l 120` is the block around line 120 |
| Part named in the file argument | `md-render 'FILE#Results'` or `md-render FILE:120-180` |
| Several files | `md-render a.md b.md -q "words"` |
| From a pipe | `some-command \| md-render -` |
| In a pane | add `--pane`, with `--no-focus` to keep the cursor in the chat and `--split below` or `--ratio 40` to place it |
| Close the pane | `md-render --close` |
| Plain text for reading | `--color=never` or a pipe (link addresses print inline), or `--raw` for the Markdown source |

- One Markdown pane per chat pane. A new `--pane` call replaces the last one.
- Documents that number their own headings keep those numbers. In a file with "## 3. Costs", `-s 3` is that section. Other files use the outline's numbers.
- Tables too wide for the pane become one card per row.
- Pane keys are j k or arrows, space b, d u, g G, `/` to search with n N, Esc to clear the search, `?` for help and q to close.
- The user can run all of this themselves in any shell.
