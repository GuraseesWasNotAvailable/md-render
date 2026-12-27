# md-render

md-render shows a Markdown file in your terminal, the whole file or only the section you ask for. It comes with a [Claude Code skill](#use-with-claude-code) that opens the part you ask about in a pane beside the chat.

<img src="docs/screenshot.svg" alt="md-render showing a release runbook in a terminal, with a table, a code block and a task list">

## Why

Coding agents write their plans and reports in Markdown, and you end up reading raw asterisks and pipes in a chat window. md-render draws them properly, with real tables, colored code and clickable links. With `--pane` it opens just the part you need in a pane beside the chat, in tmux or Rex, and `q` closes it.

## Install

```sh
pipx install git+https://github.com/GuraseesWasNotAvailable/md-render
```

`pip install git+https://github.com/GuraseesWasNotAvailable/md-render` works too, in a virtual environment. Or download the single file.

```sh
mkdir -p ~/.local/bin
curl -fsSL -o ~/.local/bin/md-render https://raw.githubusercontent.com/GuraseesWasNotAvailable/md-render/HEAD/md_render.py
chmod +x ~/.local/bin/md-render
```

If your shell then says `command not found`, add `~/.local/bin` to your PATH.

md-render needs Python 3.9 or newer and nothing else. Long output pages through `less` when you have it. To try it on the demo file, run this.

```sh
curl -fsSL https://raw.githubusercontent.com/GuraseesWasNotAvailable/md-render/HEAD/docs/demo.md | md-render -
```

## Usage

| Command | Shows |
|---|---|
| `md-render notes.md` | the whole file, paged when it is longer than the screen |
| `md-render notes.md --toc` | the outline, with section numbers and line ranges |
| `md-render notes.md -s Results` | one section, by heading text, number (`-s 2.1`) or path (`-s "Results > Costs"`) |
| `md-render notes.md -q "rate limit"` | the sections that best match the words |
| `md-render notes.md -l 120-180` | a line range, widened to whole tables and code blocks |
| `md-render "notes.md#Results" "plan.md:40-90"` | a part of each file |
| `md-render notes.md -s Results --pane` | that section in a pane beside this one |
| `cat notes.md \| md-render -` | standard input |
| `md-render` | the Markdown files in this folder, newest first |

Add `--hl word` to highlight a word, `--raw` for the Markdown source of the part, `--json` for the outline as JSON and `-P` to skip the pager. When the output goes to a pipe or a file it is plain text, with link addresses inline.

## Panes

`--pane` opens the result in a new pane beside the one you are in. A small viewer runs there. It re-renders when you resize the pane and keeps your place.

- Inside tmux it splits your tmux pane. In Rex, the terminal from Superlogical, it splits your Rex pane. When tmux runs inside Rex, tmux wins, because the innermost one is where you are.
- Anywhere else it prints in place and says so on stderr.
- `--split right`, `below`, `left` or `above` picks the side. The default, `auto`, is right, or below when your pane is narrower than 120 columns.
- `--ratio 40` gives the new pane 40 percent of the space. The default is 50, kept between 10 and 90.
- `--no-focus` leaves the cursor in your pane.
- `--close` closes the pane this one opened. A new `--pane` call replaces it too, so each pane has at most one md-render pane.
- With piped input, `--pane` saves the text to a file for the new pane to read. It goes in `~/.cache/md-render`, or `$XDG_CACHE_HOME/md-render`, and only you can read it. It stays there until you delete it.

### Keys in the pane

| Key | Does |
|---|---|
| `j` `k` or arrows | one line down or up |
| `space` `b` | one page down or up |
| `d` `u` | half a page down or up |
| `g` `G` | top or end |
| `/` | search |
| `n` `N` | next or previous match |
| `Esc` | clear the search |
| `?` | list the keys |
| `q` | close the pane |

## Use with Claude Code

The skill in [skills/md-render](skills/md-render/SKILL.md) makes Claude Code open the part of a file that answers your question in a pane beside the chat, instead of pasting it into the chat.

1. Install md-render and check that `md-render --help` runs.
2. Copy the skill into `~/.claude/skills/`.

   ```sh
   mkdir -p ~/.claude/skills/md-render
   curl -fsSL -o ~/.claude/skills/md-render/SKILL.md https://raw.githubusercontent.com/GuraseesWasNotAvailable/md-render/HEAD/skills/md-render/SKILL.md
   ```

   From a clone, `mkdir -p ~/.claude/skills && cp -r skills/md-render ~/.claude/skills/` does the same.
3. Download the demo file, then start Claude Code inside tmux or Rex in the same folder.

   ```sh
   curl -fsSLO https://raw.githubusercontent.com/GuraseesWasNotAvailable/md-render/HEAD/docs/demo.md
   ```

   Ask "show me the rollback steps in demo.md".

Outside tmux and Rex the skill quotes a short excerpt in the chat and gives you the command to run.

To have Claude open each report as soon as it writes one, add this line to `~/.claude/CLAUDE.md`.

```text
After you write or update a Markdown report, plan or notes file for me to read, open the relevant part with the md-render skill right away. Do not do this from a subagent or a background run.
```

## What it renders

- Headings, setext ones included, numbered in the `--toc` outline
- **Bold**, *italic*, ~~strikethrough~~ and `inline code`
- Links as clickable OSC 8 hyperlinks in terminals that support them, including bare URLs, autolinks and reference links. With color off or `--urls`, the address prints after the text
- Fenced and indented code blocks, colored for Python, JavaScript and TypeScript, JSON, shell, PowerShell, YAML, TOML and INI, Lua, SQL, the C family (C, C++, C#, Java, Go, Rust, Swift, Kotlin and more), diff and HTML or XML
- Tables with box borders and column alignment, which turn into one card per row when the terminal is too narrow
- Bullet, numbered, nested and task lists
- Block quotes and GitHub alerts (Note, Tip, Important, Warning, Caution)
- YAML front matter, shown dim
- HTML, turned into text. Comments are hidden, while links, images, line breaks and `<details>` summaries carry over
- Images as `[image: alt text]`, footnote references and horizontal rules
- Wide characters, so CJK text and emoji line up in tables
- Control characters as symbols, such as ␛ for the escape character, so a file cannot send commands to your terminal. `--raw` into a pipe or a file keeps them as written

## Options

```
usage: md-render [-h] [-s TEXT] [-q WORDS] [-n N] [-l A-B] [-t] [--json] [--hl WORD] [-w N]
                 [--pager] [-P] [--pane] [--no-focus] [--split {auto,right,below,left,above}]
                 [--ratio PCT] [--close] [--raw] [--urls] [--color {auto,always,never}]
                 [FILE ...]

Render Markdown in the terminal: a whole file, or only the parts you ask for.

positional arguments:
  FILE                  Markdown file; add #Heading or :120-180 to pick a part; - reads standard
                        input

options:
  -h, --help            show this help message and exit
  -s, --section TEXT    section by heading text, number, or 'Parent > Child' (repeatable)
  -q, --query WORDS     show the sections that best match these words
  -n, --top N           how many sections -q shows (3)
  -l, --lines A-B       line range, widened to whole tables and code blocks (repeatable)
  -t, --toc             print the outline with section numbers
  --json                print the outline as JSON (implies --toc)
  --hl WORD             highlight a word (repeatable)
  -w, --width N         text width (default 100, or MD_WIDTH)
  --pager               always page
  -P, --no-pager        never page
  --pane                show it in a pane beside this one (tmux or Rex); q closes it
  --no-focus            with --pane, keep the cursor where it is
  --split {auto,right,below,left,above}
                        with --pane, where the pane goes (auto: right, or below a narrow pane)
  --ratio PCT           with --pane, its share of the space
  --close               close the Markdown pane this pane opened
  --raw                 print the selected Markdown source, unrendered
  --urls                print link addresses after link text (on without color)
  --color {auto,always,never}

examples:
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
```

`MD_WIDTH` caps the text width (100 by default), and `NO_COLOR` turns color off. A pane gets its environment from tmux or Rex, not from the command that opened it, so put `MD_WIDTH` in your shell profile.

## Limits

- It is not a full CommonMark implementation. It covers what notes, reports and READMEs use, and unusual nesting can come out differently than on GitHub.
- Panes need tmux or Rex.
- On Windows there is no pane, and paging needs `less` on your PATH. Without it the output prints straight out.

## Development

Run the tests from the repo root with `python3 -m unittest discover -s tests -v`. After a change to the look, `python3 -I docs/make_screenshot.py` redraws `docs/screenshot.svg`. On a Mac, adding `--png shot.png` also draws a larger PNG for sharing.

## License

MIT. See [LICENSE](LICENSE).
