# Probator Poematum

*A grading aid for poetry assignments against editable forms.*

## ⚠️🛑🚨 VIBE-CODED SLOP WARNING 🚨🛑⚠️

This software is **almost entirely** produced by LLMs. As I have long said, AI
agents are very curious tools: it's like having a highly talented assistant with
ADD and substance abuse issues. So why do I use them? Well, they can accomplish
quite a bit, even if poorly, and my condition of life no longer permits me quite
so much time for involved programming projects as I once had. In particular, I
have an excellent wife, seven children, several chickens (fewer every week,
though), and an honestly-more-than-full-time job as a humanities teacher at a
classical Christian school. I love this life and render thanks to God for it
daily, but it does put limits on how much code I can crank out.

Thus, clankers to the rescue. They can do an awful lot in the time it would take
for me to research and implement new projects on my own. I can't say the quality
is great (not that the quality of my own work has always been stellar; just look
at [BCML](https://github.com/NiceneNerd/BCML)), but I can say that I usually
know enough about what's going on to make sure it's not a **complete** mess.

Do be suspicious of this work. Feel free to add human review. You don't have to
trust the clankers. My only assurance is that, if I bothered posting a README,
it probably means the output was good enough to satisfy my own daily use.

## Why?

Grading a stack of student poems by hand means counting syllables, reading
stress, checking rhyme, measuring stanzas, and catching spelling and grammar
slips. Keeping the same standard across a whole class is slow work, and a
general-purpose grammar checker flags poetic elisions and capitalized line
starts as errors.

Probator Poematum runs those checks against an editable form: a small YAML file
that gives the stanza shape, meter targets, and rhyme schemes for one
assignment. It prints a report, writes a student-facing PDF sheet with scansion
and plain-language notes, and serves a local web workbench for stepping through
findings one poem at a time. The poem file is never modified.

## Setup

Requirements:

- Python 3.11 or newer.
- [uv](https://docs.astral.sh/uv/) to install the locked Python dependencies.
- `espeak-ng` for [Prosodic](https://github.com/quadrismegistus/prosodic).
- Java 17 or newer for [LanguageTool](https://languagetool.org/). The first
  spelling and grammar check downloads LanguageTool if it is not cached. If
  LanguageTool cannot start, pass `--no-language-tool` to skip those checks;
  the web workbench shows them as unavailable.

On Debian or Ubuntu, install the system packages with:

```sh
sudo apt install espeak-ng openjdk-17-jre-headless
```

Clone the repository and install the Python dependencies:

```sh
git clone https://github.com/NiceneNerd/probator-poematum.git
cd probator-poematum
uv sync
```

`uv sync` creates `.venv/` and installs the versions pinned in `uv.lock`. There
is no build step; run the commands below from the clone with `uv run`.

## Usage

Grade a poem against the form in its frontmatter, or against common meter when
none is named. A legacy frontmatter `meter` field that names ballad meter is
also honored:

```sh
uv run python grade_poem.py poem.md
```

Pick a built-in template from `form_templates/` or give a path to a YAML form
of your own. `--list-forms` prints the templates:

```sh
uv run python grade_poem.py poem.md --form sonnet
uv run python grade_poem.py poem.md --form path/to/assignment.yaml
uv run python grade_poem.py --list-forms
```

Write a student-facing PDF sheet. Each poem line is merged with its scansion,
with stressed syllables in bold and feet divided by `|`, and plain-language
notes sit under the lines. Add `--review` to choose which findings the sheet
includes before it is written:

```sh
uv run python grade_poem.py poem.md --form haiku --sheet sheet.pdf
uv run python grade_poem.py poem.md --form haiku --sheet sheet.pdf --review
```

Use `--json PATH` to write diagnostics and the summary as JSON, and `-o PATH` to
save the report. `--ignore-rule RULE` and `--ignore-word WORD` add entries to
the ignore lists; both can be repeated. `--no-language-tool` skips spelling and
grammar.

A poem is a UTF-8 text file. Stanzas are separated by blank lines. Markdown
headings and italic-only lines are ignored. Optional YAML frontmatter at the
top can set `title`, `author`, `form`, and `overrides`:

```yaml
---
title: Morning
author: Example Student
form: haiku
---
```

The web workbench serves a folder of `.md` files at
`http://127.0.0.1:8000/` by default. It shows the poem with scansion on the
left, findings on the right, and a Checks panel for the form, per-poem
overrides, check families, ignored rules, and ignored words. Per-poem changes
go in a sidecar file next to the poem, `<poem stem>.grader.json`; the poem file
is not modified.

```sh
uv run python poem_web.py --root path/to/poems
uv run python poem_web.py --root path/to/poems --port 9000
```

Exit status is `0` after a normal grading run, even when it finds problems. It
is `1` when LanguageTool fails, and `2` for usage errors, an unreadable poem,
or an invalid form.

## Contributing

File bugs and feature requests on the
[issue tracker](https://github.com/NiceneNerd/probator-poematum/issues). Pull
requests are welcome; run `uv run pytest` before you open one. Include the
poem text and the exact command when a finding looks wrong, since results
depend on the form and the frontmatter.

Source lives at
[github.com/NiceneNerd/probator-poematum](https://github.com/NiceneNerd/probator-poematum).

## License

This software is licensed under the MIT License. See [`LICENSE`](LICENSE).

## Special Thanks

[Prosodic](https://github.com/quadrismegistus/prosodic) handles pronunciation
and scansion. [LanguageTool](https://languagetool.org/) handles spelling and
grammar through
[language-tool-python](https://github.com/jxmorris12/language_tool_python).
[fpdf2](https://py-pdf.github.io/fpdf2/) builds the PDF sheets,
[Textual](https://textual.textualize.io/) draws the review screen, and
[FastAPI](https://fastapi.tiangolo.com/) serves the web workbench.
