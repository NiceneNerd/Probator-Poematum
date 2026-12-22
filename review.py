"""Terminal review screen: choose which findings go on the student sheet.

`build_items` and `ReviewState` hold the logic and do not depend on Textual.
`ReviewApp` and `run_review` draw the screen and return the kept finding keys.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import ListView, ListItem, Static

from grade_poem import Diagnostic, Poem, PoemLine
from sheet import annotation_fields, finding_key


@dataclass(frozen=True)
class SourceLine:
    """One poem line shown with a finding; `spans` are the flagged ranges."""

    location: str
    text: str
    spans: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class ReviewItem:
    key: tuple
    severity: str  # "error" | "warning"
    label: str
    location: str
    text: str
    hint: str = ""
    source: tuple[SourceLine, ...] = ()


def _location(d: Diagnostic, lines_by_no: dict[int, PoemLine]) -> str:
    if d.lineno in lines_by_no:
        ln = lines_by_no[d.lineno]
        return f"Stanza {ln.stanza}, line {ln.stanza_line}"
    return "Whole poem"


def _source_lines(d: Diagnostic, poem: Poem) -> tuple[SourceLine, ...]:
    """Poem lines the finding points at, with their flagged word ranges."""
    lines_by_no = {ln.lineno: ln for ln in poem.lines}
    ranges: dict[int, list[tuple[int, int]]] = {}
    for sp in d.spans:
        ln = lines_by_no.get(sp.lineno)
        if ln is None:
            continue
        start = max(0, min(sp.start, len(ln.text)))
        end = max(start, min(sp.end, len(ln.text)))
        if end <= start or (start == 0 and end >= len(ln.text)):
            continue
        ranges.setdefault(sp.lineno, []).append((start, end))

    if d.code == "length" and d.lineno in lines_by_no:
        stanza_no = lines_by_no[d.lineno].stanza
        linenos = [ln.lineno for ln in poem.lines if ln.stanza == stanza_no]
    else:
        linenos = sorted({sp.lineno for sp in d.spans if sp.lineno in lines_by_no})
        if not linenos and d.lineno in lines_by_no:
            linenos = [d.lineno]

    return tuple(
        SourceLine(
            location=f"Stanza {lines_by_no[no].stanza}, line {lines_by_no[no].stanza_line}",
            text=lines_by_no[no].text,
            spans=tuple(sorted(set(ranges.get(no, [])))),
        )
        for no in linenos
    )


def build_items(diagnostics: list[Diagnostic], poem: Poem) -> list[ReviewItem]:
    """One review item per diagnostic, in file order (whole-poem items first)."""
    lines_by_no = {ln.lineno: ln for ln in poem.lines}
    items: list[ReviewItem] = []
    for d in sorted(diagnostics, key=lambda x: x.lineno):
        label, text, hint = annotation_fields(d)
        items.append(ReviewItem(
            key=finding_key(d),
            severity=d.severity,
            label=label,
            location=_location(d, lines_by_no),
            text=text,
            hint=hint,
            source=_source_lines(d, poem),
        ))
    return items


class ReviewState:
    """Which findings are kept, and where the cursor is."""

    def __init__(self, items: list[ReviewItem]):
        self.items = list(items)
        self.kept: set[tuple] = {item.key for item in self.items}
        self.cursor = 0

    def toggle(self, index: int | None = None) -> None:
        idx = self.cursor if index is None else index
        if not 0 <= idx < len(self.items):
            return
        key = self.items[idx].key
        if key in self.kept:
            self.kept.discard(key)
        else:
            self.kept.add(key)

    def keep_all(self) -> None:
        self.kept = {item.key for item in self.items}

    def keep_none(self) -> None:
        self.kept = set()

    def keep_errors(self) -> None:
        self.kept = {item.key for item in self.items if item.severity == "error"}

    def keep_warnings(self) -> None:
        self.kept = {item.key for item in self.items if item.severity == "warning"}

    def move(self, delta: int) -> None:
        if not self.items:
            self.cursor = 0
            return
        self.cursor = max(0, min(len(self.items) - 1, self.cursor + delta))

    def move_to(self, index: int) -> None:
        if self.items:
            self.cursor = max(0, min(len(self.items) - 1, index))

    @property
    def kept_items(self) -> list[ReviewItem]:
        return [item for item in self.items if item.key in self.kept]


class ReviewApp(App[set[tuple] | None]):
    """Textual screen for toggling findings. Exits with kept keys or None."""

    BINDINGS = [
        Binding("space", "toggle", "Toggle"),
        Binding("j", "down", "Down", show=False),
        Binding("k", "up", "Up", show=False),
        Binding("g", "first", "Top", show=False),
        Binding("G", "last", "Bottom", show=False),
        Binding("a", "keep_all", "All"),
        Binding("n", "keep_none", "None"),
        Binding("e", "keep_errors", "Errors only"),
        Binding("w", "keep_warnings", "Warnings only"),
        Binding("s", "write", "Write sheet"),
        Binding("q", "cancel", "Cancel", show=False),
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    CSS = """
    #title {
        height: 1;
        padding: 0 1;
        text-style: bold;
        background: $accent;
        color: $text;
    }
    #findings {
        height: 1fr;
        border: solid $accent;
    }
    .finding-row {
        padding: 0 1;
    }
    #preview {
        height: auto;
        max-height: 12;
        padding: 0 1;
        border: solid $accent;
    }
    #status {
        height: 1;
        padding: 0 1;
        text-style: bold;
    }
    #help {
        height: 1;
        padding: 0 1;
        color: $text-muted;
    }
    """

    def __init__(self, items: list[ReviewItem]):
        super().__init__()
        self.state = ReviewState(items)

    def compose(self) -> ComposeResult:
        yield Static("Choose the findings to include in the student sheet", id="title")
        with ListView(id="findings"):
            for item in self.state.items:
                yield ListItem(Static(self._row(item), classes="finding-row"))
        yield Static(self._preview_text(), id="preview")
        yield Static(self._status_text(), id="status")
        yield Static(
            "j/k move · Space/Enter toggle · a all · n none · e errors only · "
            "w warnings only · s write sheet · q cancel",
            id="help",
        )

    def on_mount(self) -> None:
        self.query_one("#findings", ListView).focus()
        self._refresh_preview()

    def _row(self, item: ReviewItem) -> Text:
        text = Text()
        text.append("[x] " if item.key in self.state.kept else "[ ] ")
        if item.severity == "error":
            text.append("ERROR ", style="bold red")
        else:
            text.append("WARN  ", style="bold yellow")
        text.append(f"{item.label}  {item.location} — {item.text}")
        return text

    def _status_text(self) -> str:
        return (
            f"{len(self.state.kept)} of {len(self.state.items)} findings included"
        )

    def _preview_text(self) -> Text:
        if not self.state.items:
            return Text("No findings.", style="dim")
        item = self.state.items[self.state.cursor]
        out = Text()
        color = "red" if item.severity == "error" else "yellow"
        out.append(f"{item.label} · {item.location}\n", style=f"bold {color}")
        for src in item.source:
            out.append(f"{src.location}: ", style="dim")
            last = 0
            for start, end in src.spans:
                out.append(src.text[last:start])
                out.append(src.text[start:end], style=f"bold underline {color}")
                last = end
            out.append(src.text[last:])
            out.append("\n")
        out.append(item.text)
        if item.hint:
            out.append(f"\nTry: {item.hint}", style="italic")
        return out

    def _refresh_preview(self) -> None:
        self.query_one("#preview", Static).update(self._preview_text())

    def _refresh_rows(self) -> None:
        rows = list(self.query(".finding-row"))
        for widget, item in zip(rows, self.state.items):
            widget.update(self._row(item))
        self.query_one("#status", Static).update(self._status_text())
        self._refresh_preview()

    def _list_view(self) -> ListView:
        return self.query_one("#findings", ListView)

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if event.list_view.index is not None:
            self.state.move_to(event.list_view.index)
            self._refresh_preview()

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        self.state.toggle()
        self._refresh_rows()

    def action_toggle(self) -> None:
        self.state.toggle()
        self._refresh_rows()

    def action_down(self) -> None:
        self._list_view().action_cursor_down()

    def action_up(self) -> None:
        self._list_view().action_cursor_up()

    def action_first(self) -> None:
        self._list_view().index = 0

    def action_last(self) -> None:
        if self.state.items:
            self._list_view().index = len(self.state.items) - 1

    def action_keep_all(self) -> None:
        self.state.keep_all()
        self._refresh_rows()

    def action_keep_none(self) -> None:
        self.state.keep_none()
        self._refresh_rows()

    def action_keep_errors(self) -> None:
        self.state.keep_errors()
        self._refresh_rows()

    def action_keep_warnings(self) -> None:
        self.state.keep_warnings()
        self._refresh_rows()

    def action_write(self) -> None:
        self.exit(self.state.kept)

    def action_cancel(self) -> None:
        self.exit(None)


def filter_diagnostics(
    diagnostics: list[Diagnostic], kept: Collection[tuple]
) -> list[Diagnostic]:
    """Keep only the diagnostics whose finding key is in `kept`."""
    kept_set = set(kept)
    return [d for d in diagnostics if finding_key(d) in kept_set]


def run_review(items: list[ReviewItem]) -> set[tuple] | None:
    """Open the review screen. Returns the kept finding keys, or None on cancel."""
    app = ReviewApp(items)
    app.run()
    return app.return_value
