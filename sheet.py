"""Student-facing feedback sheet: the poem shown with its scansion merged into
each line and plain-language notes underneath, written as a PDF.

Imported lazily from grade_poem.main() when --sheet is given.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, fields, is_dataclass
from pathlib import Path

from fpdf import FPDF

import forms
from grade_poem import (
    Diagnostic,
    LengthResult,
    MeterLine,
    Poem,
    PoemLine,
    RhymeGroup,
    Scansion,
)

# ───────────────────────────── FONTS ─────────────────────────────

_FONT_DIRS = (
    "/usr/share/fonts/truetype/ebgaramond/static",
    "/usr/share/fonts/truetype/ebgaramond",
    "/usr/share/fonts/opentype/ebgaramond",
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/truetype/liberation",
    "/usr/share/fonts/truetype/liberation2",
    "/usr/share/fonts/truetype/noto",
    "/usr/share/fonts/truetype",
    "/usr/local/share/fonts",
    "/Library/Fonts",
    "/System/Library/Fonts/Supplemental",
    "/System/Library/Fonts",
    "C:/Windows/Fonts",
)

# Families in order of preference; each maps a PDF style to candidate file names.
_FONT_FAMILIES: tuple[tuple[str, dict[str, tuple[str, ...]]], ...] = (
    ("EB Garamond", {
        "": ("EBGaramond-Regular.ttf", "EBGaramond12-Regular.ttf"),
        "B": ("EBGaramond-Bold.ttf", "EBGaramond12-Bold.ttf"),
        "I": ("EBGaramond-Italic.ttf", "EBGaramond12-Italic.ttf"),
        "BI": ("EBGaramond-BoldItalic.ttf",),
    }),
    ("DejaVu Serif", {
        "": ("DejaVuSerif.ttf",),
        "B": ("DejaVuSerif-Bold.ttf",),
        "I": ("DejaVuSerif-Italic.ttf",),
        "BI": ("DejaVuSerif-BoldItalic.ttf",),
    }),
    ("Liberation Serif", {
        "": ("LiberationSerif-Regular.ttf",),
        "B": ("LiberationSerif-Bold.ttf",),
        "I": ("LiberationSerif-Italic.ttf",),
        "BI": ("LiberationSerif-BoldItalic.ttf",),
    }),
    ("Noto Serif", {
        "": ("NotoSerif-Regular.ttf",),
        "B": ("NotoSerif-Bold.ttf",),
        "I": ("NotoSerif-Italic.ttf",),
        "BI": ("NotoSerif-BoldItalic.ttf",),
    }),
)

# fpdf2's built-in serif only covers latin-1, so typographic characters fold to ASCII
_FOLD = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"',
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-",
    "\u2212": "-", "\u2026": "...", "\u00a0": " ", "\u00ad": "-",
})


def _fold(text: str) -> str:
    folded = text.translate(_FOLD)
    return "".join(ch if ord(ch) < 256 else "?" for ch in folded)


def _find_font(name: str) -> str | None:
    for directory in _FONT_DIRS:
        path = Path(directory) / name
        if path.is_file():
            return str(path)
    return None


def _register_fonts(pdf: FPDF) -> tuple[str, bool]:
    """Register the best available serif family. Returns (family, unicode_ok);
    unicode_ok is False when falling back to the built-in Times."""
    for _label, styles in _FONT_FAMILIES:
        found: dict[str, str] = {}
        for style, names in styles.items():
            for name in names:
                path = _find_font(name)
                if path:
                    found[style] = path
                    break
        if "" not in found:
            continue
        substitutes = {
            "": found[""],
            "B": found.get("B") or found[""],
            "I": found.get("I") or found[""],
            "BI": found.get("BI") or found.get("B") or found.get("I") or found[""],
        }
        for style, path in substitutes.items():
            pdf.add_font("sheet", style, path)
        return "sheet", True
    return "times", False


# ───────────────────────────── STYLE ─────────────────────────────

PAGE_W, PAGE_H = 215.9, 279.4  # US Letter, portrait
MARGIN_X = 17.0
MARGIN_TOP = 15.0
CONTENT_W = PAGE_W - 2 * MARGIN_X
BOTTOM = PAGE_H - 18.0

X_POEM = MARGIN_X + 10.0
X_NOTE = X_POEM
LABEL_W = 15.0
X_TEXT = X_NOTE + LABEL_W
TEXT_W = MARGIN_X + CONTENT_W - X_TEXT

TITLE_SIZE = 18.0
TITLE_LH = 8.2
AUTHOR_SIZE = 11.5
META_SIZE = 8.2
LEGEND_SIZE = 8.2
STANZA_NO_SIZE = 7.8
POEM_SIZE = 12.0
LABEL_SIZE = 7.2
NOTE_SIZE = 9.6
HINT_SIZE = 8.8
HEADING_SIZE = 12.5
SUBHEAD_SIZE = 10.5

POEM_LH = 5.3
NOTE_LH = 4.4
HINT_LH = 4.0
LINE_GAP = 1.2
STANZA_GAP = 2.4

INK = (28, 26, 23)
MUTED = (96, 92, 86)
FAINT = (146, 140, 130)
RULE = (196, 190, 178)
ERROR = (150, 34, 38)
WARNING = (134, 98, 22)
BAR = (92, 98, 108)

# ───────────────────────────── ANNOTATIONS ─────────────────────────────

_LABELS = {
    "length": "Length",
    "meter:near-miss": "Meter",
    "meter:incorrect": "Meter",
    "meter:ambiguous": "Meter",
    "meter:stress": "Meter",
    "meter:beats": "Meter",
    "rhyme:incorrect": "Rhyme",
    "rhyme:near-miss": "Rhyme",
    "rhyme:ambiguous": "Rhyme",
    "spelling": "Spelling",
    "spelling::elision": "Elision",
    "grammar": "Grammar",
}


@dataclass(frozen=True)
class Annotation:
    lineno: int
    label: str
    severity: str  # "error" | "warning"
    text: str
    hint: str = ""


_BACKTICK_RE = re.compile(r"`([^`]+)`")


def _prose(text: str) -> str:
    """Turn the terminal report's `word` markup into typographic quotes."""
    return _BACKTICK_RE.sub("\u201c\\1\u201d", text)


def _hint_for(d: Diagnostic) -> str:
    parts: list[str] = []
    for help_ in d.helps:
        if help_.startswith("scansion:"):
            continue  # the scansion is already merged into the poem line
        if d.code.startswith("rhyme:"):
            continue  # terminal wording cites file line numbers
        text = help_.strip()
        if text:
            parts.append(text[0].upper() + text[1:])
    return _prose(" ".join(parts))


def finding_key(d: Diagnostic) -> tuple:
    """Stable identity of one diagnostic within a grading run."""
    return (
        d.lineno, d.severity, d.code, d.message, d.friendly, d.spans,
        d.notes, d.helps, d.stanza, d.stanza_line,
    )


def _canonical(value):
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _canonical(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, (tuple, list)):
        return [_canonical(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _canonical(val) for key, val in sorted(value.items())}
    return value


def finding_id(d: Diagnostic) -> str:
    """Deterministic opaque ID of one diagnostic, derived from finding_key."""
    payload = json.dumps(
        _canonical(finding_key(d)), sort_keys=True, separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def annotation_fields(d: Diagnostic) -> tuple[str, str, str]:
    """Student-facing (label, text, hint) for one diagnostic."""
    return (
        _LABELS.get(d.code, d.code.split(":")[0].capitalize()),
        _prose(d.friendly or d.message),
        _hint_for(d),
    )


def collect_annotations(diagnostics: list[Diagnostic]) -> list[Annotation]:
    """One student-facing annotation per diagnostic, in file order."""
    out: list[Annotation] = []
    for d in sorted(diagnostics, key=lambda x: x.lineno):
        label, text, hint = annotation_fields(d)
        out.append(Annotation(
            lineno=d.lineno,
            label=label,
            severity=d.severity,
            text=text,
            hint=hint,
        ))
    return out


def collect_marks(
    diagnostics: list[Diagnostic], lines_by_no: dict[int, PoemLine]
) -> dict[int, list[tuple[int, int, str]]]:
    """Character ranges to underline in each poem line: (start, end, severity).
    Whole-line spans (meter findings) are skipped; their note sits under the line."""
    raw: dict[int, dict[tuple[int, int], str]] = {}
    for d in diagnostics:
        for sp in d.spans:
            ln = lines_by_no.get(sp.lineno)
            if ln is None:
                continue
            start = max(0, min(sp.start, len(ln.text)))
            end = max(start, min(sp.end, len(ln.text)))
            if end <= start or (start == 0 and end >= len(ln.text)):
                continue
            slot = raw.setdefault(sp.lineno, {})
            if slot.get((start, end)) == "error":
                continue
            slot[(start, end)] = "error" if d.severity == "error" else d.severity
    return {
        lineno: [(s, e, sev) for (s, e), sev in sorted(spans.items())]
        for lineno, spans in raw.items()
    }


@dataclass(frozen=True)
class LinePiece:
    text: str
    style: str  # "plain" | "stress" | "bar"
    src_start: int | None = None  # 0-based range in the original poem line
    src_end: int | None = None


@dataclass(frozen=True)
class PlacedPiece:
    x: float
    width: float
    text: str
    style: str
    src_start: int | None = None
    src_end: int | None = None


def _font_style(piece_style: str) -> str:
    return "B" if piece_style == "stress" else ""


def merged_line_pieces(line_text: str, scansion: Scansion | None) -> list[LinePiece]:
    """Build the merged poem/scansion line as styled pieces: original text with
    stressed syllable ranges in style 'stress', and foot-divider bars inserted.
    A bar inside a word is tight; a bar between words uses normal spaces and
    leaves the line's original punctuation and case untouched."""
    if not line_text:
        return []
    if scansion is None:
        return [LinePiece(line_text, "plain", 0, len(line_text))]

    syllables = [syl for foot in scansion.feet for syl in foot.syllables]
    stressed = [False] * len(line_text)
    for syl in syllables:
        if syl.stressed and 0 <= syl.start < syl.end <= len(line_text):
            for i in range(syl.start, syl.end):
                stressed[i] = True

    # (position, kind, replace_end): tight = insert "|", replace/insert = " | "
    events: list[tuple[int, str, int]] = []
    for left, right in zip(scansion.feet, scansion.feet[1:]):
        if not left.syllables or not right.syllables:
            continue
        prev_syl = left.syllables[-1]
        next_syl = right.syllables[0]
        if prev_syl.end < 0 or next_syl.start < 0:
            continue
        if prev_syl.word == next_syl.word:
            # syllables of one word are contiguous in the line; place the bar
            # between them without adding spaces
            pos = max(0, min(next_syl.start, len(line_text)))
            events.append((pos, "tight", pos))
            continue
        gap_start = max(0, min(prev_syl.end, len(line_text)))
        gap_end = max(gap_start, min(next_syl.start, len(line_text)))
        gap = line_text[gap_start:gap_end]
        ws = re.search(r"\s+", gap)
        if ws is not None:
            start = gap_start + ws.start()
            events.append((start, "replace", gap_start + ws.end()))
        else:
            events.append((gap_end, "insert", gap_end))

    events.sort(key=lambda event: (event[0], 0 if event[1] == "tight" else 1))
    pieces: list[LinePiece] = []

    def emit_bar(tight: bool) -> None:
        if tight:
            pieces.append(LinePiece("|", "bar"))
        else:
            pieces.append(LinePiece(" ", "plain"))
            pieces.append(LinePiece("|", "bar"))
            pieces.append(LinePiece(" ", "plain"))

    def emit_text(start: int, end: int) -> None:
        i = start
        while i < end:
            style = "stress" if stressed[i] else "plain"
            j = i + 1
            while j < end and ("stress" if stressed[j] else "plain") == style:
                j += 1
            pieces.append(LinePiece(line_text[i:j], style, i, j))
            i = j

    cursor = 0
    for pos, kind, replace_end in events:
        pos = max(cursor, min(pos, len(line_text)))
        if pos > cursor:
            emit_text(cursor, pos)
        if kind == "tight":
            emit_bar(True)
            cursor = pos
        elif kind == "replace":
            emit_bar(False)
            cursor = max(pos, min(replace_end, len(line_text)))
        else:
            emit_bar(False)
            cursor = pos
    if cursor < len(line_text):
        emit_text(cursor, len(line_text))
    return pieces


# ───────────────────────────── SUMMARY TEXT ─────────────────────────────


def _plural(n: int, singular: str, plural: str | None = None) -> str:
    return singular if n == 1 else (plural or singular + "s")


def _join_and(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + ", and " + items[-1]


def _clause(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def _with_dropped(text: str, dropped: int) -> str:
    if dropped <= 0:
        return text
    base = text[:-1] if text.endswith(".") else text
    return f"{base}, {dropped} dropped as a false positive."


def summary_rows(
    poem: Poem,
    length: LengthResult,
    meter: list[MeterLine],
    rhyme: list[RhymeGroup],
    language_diagnostics: list[Diagnostic] | None,
    form: forms.Form,
    removed: set[tuple] | None = None,
    *,
    checks: dict[str, bool] | None = None,
) -> list[tuple[str, str]]:
    """Summary rows for the sheet. `removed` holds finding keys that the
    teacher took out; they are treated as absent from the summary and the
    affected row states how many findings were dropped. `checks` switches
    families on or off; a disabled family reads Not checked."""
    rows: list[tuple[str, str]] = []
    meter_title = form.title.lower()
    removed = removed or set()
    checks_on = {
        "length": True, "meter": True, "rhyme": True,
        "spelling": True, "grammar": True,
    }
    if checks:
        for key in checks_on:
            if key in checks:
                checks_on[key] = bool(checks[key])

    def is_removed(d: Diagnostic | None) -> bool:
        return d is not None and finding_key(d) in removed

    sizes = [len(st) for st in poem.stanzas]
    if not sizes:
        rows.append(("Stanzas", "No stanzas were found."))
    else:
        counts = Counter(sizes)
        desc = ", ".join(
            f"{n} {_plural(n, 'stanza')} of {size} {_plural(size, 'line')}"
            for size, n in sorted(counts.items())
        )
        if length.passed:
            rows.append(("Stanzas", f"{desc} — matches the assignment."))
        elif any(is_removed(d) for d in length.diagnostics):
            rows.append(("Stanzas", f"{desc}."))
        else:
            rows.append((
                "Stanzas",
                f"{desc}; the assignment asks for "
                f"{forms.stanza_requirement_text(form)}.",
            ))

    mcounts = Counter(m.verdict for m in meter)
    for m in meter:
        if is_removed(m.diagnostic) and m.verdict != "ok":
            mcounts[m.verdict] -= 1
    total = len(meter)
    mproblem = sum(n for v, n in mcounts.items() if v != "ok")
    if not total:
        rows.append(("Meter", "No lines were found to scan."))
    elif mproblem == 0:
        if total == 1:
            rows.append(("Meter", f"The line fits the {meter_title} pattern."))
        else:
            rows.append(("Meter", f"All {total} lines fit the {meter_title} pattern."))
    else:
        parts: list[str] = []
        if mcounts["ok"]:
            parts.append(_clause(mcounts["ok"], "has perfect meter", "have perfect meter"))
        if mcounts["ambiguous"]:
            parts.append(_clause(
                mcounts["ambiguous"], "depends on pronunciation", "depend on pronunciation"
            ))
        if mcounts["near-miss"]:
            if not form.syllables and form.beats:
                off_text = "may have a beat or two off"
            else:
                off_text = "may be a syllable or two off"
            parts.append(_clause(mcounts["near-miss"], off_text, off_text))
        if mcounts["incorrect"]:
            parts.append(_clause(
                mcounts["incorrect"], "does not fit the meter", "do not fit the meter"
            ))
        if mcounts["stress"]:
            parts.append(_clause(
                mcounts["stress"],
                "has an inaccurate stress pattern for the meter",
                "have inaccurate stress patterns for the meter",
            ))
        rows.append(("Meter", f"Of {total} lines ({meter_title}), {_join_and(parts)}."))

    rcounts = Counter(q.verdict for q in rhyme)
    for q in rhyme:
        if any(is_removed(d) for d in q.diagnostics) and q.verdict != "ok":
            rcounts[q.verdict] -= 1
    rproblem = sum(n for v, n in rcounts.items() if v != "ok")
    block_size = form.rhyme_block_size
    every_stanza_is_block = bool(sizes) and all(size == block_size for size in sizes)
    group_word = "stanza" if every_stanza_is_block else f"{block_size}-line group"
    if not rhyme:
        rows.append(("Rhyme", "No rhyme groups were found to check."))
    elif rproblem == 0:
        if len(rhyme) == 1:
            rows.append(("Rhyme", f"The {group_word} rhymes as required."))
        else:
            rows.append((
                "Rhyme",
                f"All {len(rhyme)} {_plural(len(rhyme), group_word)} rhyme as required.",
            ))
    else:
        parts = []
        if rcounts["ok"]:
            parts.append(_clause(rcounts["ok"], "rhymes cleanly", "rhyme cleanly"))
        if rcounts["ambiguous"]:
            parts.append(_clause(
                rcounts["ambiguous"], "may need to be double-checked", "may need to be double-checked"
            ))
        if rcounts["near-miss"]:
            parts.append(_clause(
                rcounts["near-miss"], "has a slant rhyme", "have slant rhymes"
            ))
        if rcounts["incorrect"]:
            parts.append(_clause(
                rcounts["incorrect"],
                "does not rhyme",
                "do not rhyme",
            ))
        rows.append((
            "Rhyme",
            f"Of {len(rhyme)} {_plural(len(rhyme), group_word)}, {_join_and(parts)}.",
        ))

    if language_diagnostics is None:
        rows.append(("Spelling", "Not checked."))
        rows.append(("Grammar", "Not checked."))
    else:
        kept_language = [d for d in language_diagnostics if not is_removed(d)]
        spelling = [d for d in kept_language if d.code == "spelling"]
        elisions = [d for d in kept_language if d.code == "spelling::elision"]
        grammar = [d for d in kept_language if d.code == "grammar"]
        if spelling:
            text = f"{len(spelling)} possible {_plural(len(spelling), 'misspelling')}"
        else:
            text = "No misspellings found"
        if elisions:
            text += (
                f"; {len(elisions)} poetic {_plural(len(elisions), 'elision')} "
                f"(not spelling errors)"
            )
        rows.append(("Spelling", text + "."))

        gerr = sum(d.severity == "error" for d in grammar)
        gwarn = sum(d.severity == "warning" for d in grammar)
        if not gerr and not gwarn:
            rows.append(("Grammar", "No problems found."))
        else:
            bits = []
            if gerr:
                bits.append(f"{gerr} {_plural(gerr, 'error')}")
            if gwarn:
                bits.append(f"{gwarn} {_plural(gwarn, 'warning')}")
            rows.append(("Grammar", f"{_join_and(bits)} to review."))

    language = language_diagnostics or []
    dropped_by_label = {
        "Stanzas": sum(1 for d in length.diagnostics if is_removed(d)),
        "Meter": sum(1 for m in meter if is_removed(m.diagnostic)),
        "Rhyme": sum(
            1 for q in rhyme for d in q.diagnostics if is_removed(d)
        ),
        "Spelling": sum(
            1 for d in language
            if d.code in ("spelling", "spelling::elision") and is_removed(d)
        ),
        "Grammar": sum(
            1 for d in language if d.code == "grammar" and is_removed(d)
        ),
    }
    disabled = {
        "Stanzas": not checks_on["length"],
        "Meter": not checks_on["meter"],
        "Rhyme": not checks_on["rhyme"],
        "Spelling": not checks_on["spelling"],
        "Grammar": not checks_on["grammar"],
    }
    final: list[tuple[str, str]] = []
    for label, text in rows:
        if disabled[label]:
            final.append((label, "Not checked."))
        else:
            final.append((label, _with_dropped(text, dropped_by_label[label])))
    return final


# ───────────────────────────── PDF PAINTING ─────────────────────────────


class _SheetPDF(FPDF):
    sheet_family = "times"
    sheet_fold = staticmethod(lambda s: s)

    def footer(self) -> None:
        self.set_y(-14)
        self.set_font(self.sheet_family, "I", 8.5)
        self.set_text_color(*FAINT)
        self.cell(0, 5, self.sheet_fold(str(self.page_no())), align="C")


class _Sheet:
    def __init__(self, pdf: _SheetPDF, family: str, unicode_ok: bool):
        self.pdf = pdf
        self.family = family
        self.unicode_ok = unicode_ok
        self.y = MARGIN_TOP
        self.running_title = ""

    # ── primitives ──

    def _t(self, text: str) -> str:
        return text if self.unicode_ok else _fold(text)

    def _font(self, style: str = "", size: float = NOTE_SIZE) -> None:
        self.pdf.set_font(self.family, style, size)

    def _tw(self, text: str, style: str = "", size: float = NOTE_SIZE) -> float:
        self._font(style, size)
        return self.pdf.get_string_width(self._t(text))

    def _available(self) -> float:
        return BOTTOM - self.y

    def _new_page(self) -> None:
        self.pdf.add_page()
        self.y = MARGIN_TOP
        if self.running_title:
            self._font("I", META_SIZE)
            self.pdf.set_text_color(*FAINT)
            self.pdf.text(
                MARGIN_X, self.y, self._t(f"{self.running_title} — continued")
            )
            self.y += 6.5

    def _ensure(self, height: float) -> None:
        if self.y + height > BOTTOM:
            self._new_page()

    def _wrap(
        self, text: str, width: float, style: str = "", size: float = NOTE_SIZE
    ) -> list[str]:
        self._font(style, size)
        words = text.split()
        if not words:
            return [""]
        lines: list[str] = []
        cur = words[0]
        for word in words[1:]:
            trial = f"{cur} {word}"
            if self.pdf.get_string_width(self._t(trial)) <= width:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
        return lines

    # ── header / headings ──

    def draw_header(self, path: Path, poem: Poem, meter_label: str = "common meter") -> None:
        self.running_title = poem.title or _humanize(path.stem)
        self._font("B", TITLE_SIZE)
        self.pdf.set_text_color(*INK)
        for line in self._wrap(self.running_title, CONTENT_W, "B", TITLE_SIZE):
            w = self._tw(line, "B", TITLE_SIZE)
            self.pdf.text((PAGE_W - w) / 2, self.y + TITLE_LH * 0.78, self._t(line))
            self.y += TITLE_LH
        if poem.author:
            self.y += 0.5
            self._font("I", AUTHOR_SIZE)
            self.pdf.set_text_color(*MUTED)
            who = f"by {poem.author}"
            self.pdf.text(
                (PAGE_W - self._tw(who, "I", AUTHOR_SIZE)) / 2,
                self.y + 4.4,
                self._t(who),
            )
            self.y += 5.6
        self.y += 1.2
        meta = f"{path.name}  ·  {meter_label}"
        self._font("", META_SIZE)
        self.pdf.set_text_color(*FAINT)
        self.pdf.text(
            (PAGE_W - self._tw(meta, "", META_SIZE)) / 2, self.y + 3.0, self._t(meta)
        )
        self.y += 6.0
        self.pdf.set_draw_color(*RULE)
        self.pdf.set_line_width(0.3)
        self.pdf.line(MARGIN_X, self.y, PAGE_W - MARGIN_X, self.y)
        self.y += 2.6
        legend = (
            "Bold marks stressed syllables; | separates the feet. "
            "Red notes mark things to fix; amber notes are worth checking."
        )
        self._font("I", LEGEND_SIZE)
        self.pdf.set_text_color(*MUTED)
        for line in self._wrap(legend, CONTENT_W, "I", LEGEND_SIZE):
            self.pdf.text(MARGIN_X, self.y + 2.9, self._t(line))
            self.y += 3.9
        self.y += 1.4

    def draw_heading(self, text: str, *, size: float = HEADING_SIZE, gap: float = 0.0) -> None:
        lines = self._wrap(text, CONTENT_W, "B", size)
        lh = size * 0.46
        self._ensure(gap + len(lines) * lh + 10.0)
        self.y += gap
        self._font("B", size)
        self.pdf.set_text_color(*INK)
        for line in lines:
            self.pdf.text(MARGIN_X, self.y + lh * 0.78, self._t(line))
            self.y += lh
        self.y += 1.2

    # ── annotations ──

    def _layout_annotation(self, ann: Annotation) -> tuple[list[str], list[str], float]:
        text_lines = self._wrap(ann.text, TEXT_W, "", NOTE_SIZE)
        hint_lines = (
            self._wrap(ann.hint, TEXT_W, "I", HINT_SIZE) if ann.hint else []
        )
        height = len(text_lines) * NOTE_LH
        if hint_lines:
            height += 0.8 + len(hint_lines) * HINT_LH
        return text_lines, hint_lines, height

    def draw_annotation(self, ann: Annotation) -> None:
        text_lines, hint_lines, height = self._layout_annotation(ann)
        self._ensure(height + 1.0)
        color = ERROR if ann.severity == "error" else WARNING
        self._font("B", LABEL_SIZE)
        self.pdf.set_text_color(*color)
        self.pdf.text(X_NOTE, self.y + NOTE_LH * 0.78 - 0.35, self._t(ann.label.upper()))
        self._font("", NOTE_SIZE)
        self.pdf.set_text_color(*INK)
        for line in text_lines:
            self.pdf.text(X_TEXT, self.y + NOTE_LH * 0.78, self._t(line))
            self.y += NOTE_LH
        if hint_lines:
            self.y += 0.6
            self._font("I", LABEL_SIZE + 0.6)
            self.pdf.set_text_color(*FAINT)
            self.pdf.text(X_NOTE, self.y + HINT_LH * 0.78 - 0.2, self._t("Try"))
            self._font("I", HINT_SIZE)
            self.pdf.set_text_color(*MUTED)
            for line in hint_lines:
                self.pdf.text(X_TEXT, self.y + HINT_LH * 0.78, self._t(line))
                self.y += HINT_LH
        self.y += 0.8

    def draw_structure(self, annotations: list[Annotation]) -> None:
        self.draw_heading("Structure")
        for ann in annotations:
            self.draw_annotation(ann)
        self.y += 1.8

    # ── merged poem + scansion line ──

    def _split_tokens(self, pieces: list[LinePiece]) -> list[list[LinePiece]]:
        """Split styled pieces on whitespace into unbreakable display tokens,
        keeping every source character's offset for underline placement."""
        tokens: list[list[LinePiece]] = []
        cur: list[LinePiece] = []

        def flush() -> None:
            nonlocal cur
            if cur:
                tokens.append(cur)
                cur = []

        for piece in pieces:
            if (
                piece.src_start is not None
                and piece.src_end is not None
                and piece.src_end - piece.src_start == len(piece.text)
            ):
                text = piece.text
                i = 0
                while i < len(text):
                    if text[i].isspace():
                        flush()
                        while i < len(text) and text[i].isspace():
                            i += 1
                    else:
                        j = i
                        while j < len(text) and not text[j].isspace():
                            j += 1
                        cur.append(LinePiece(
                            text[i:j], piece.style,
                            piece.src_start + i, piece.src_start + j,
                        ))
                        i = j
            elif piece.style == "bar":
                cur.append(piece)
            elif piece.text.strip() == "":
                flush()
            else:
                for chunk in piece.text.split():
                    cur.append(LinePiece(chunk, piece.style))
                flush()
        flush()
        return tokens

    def _chunk_token(
        self, token: list[LinePiece], avail: float
    ) -> list[list[tuple[LinePiece, float]]]:
        measured = [
            (piece, self._tw(piece.text, _font_style(piece.style), POEM_SIZE))
            for piece in token
        ]
        if sum(width for _, width in measured) <= avail:
            return [measured]
        chunks: list[list[tuple[LinePiece, float]]] = []
        cur: list[tuple[LinePiece, float]] = []
        cur_w = 0.0
        for piece, width in measured:
            if (
                piece.src_start is not None
                and piece.src_end is not None
                and piece.src_end - piece.src_start == len(piece.text)
            ):
                for k, ch in enumerate(piece.text):
                    cw = self._tw(ch, _font_style(piece.style), POEM_SIZE)
                    if cur and cur_w + cw > avail:
                        chunks.append(cur)
                        cur, cur_w = [], 0.0
                    cur.append((
                        LinePiece(
                            ch, piece.style,
                            piece.src_start + k, piece.src_start + k + 1,
                        ),
                        cw,
                    ))
                    cur_w += cw
            else:
                if cur and cur_w + width > avail:
                    chunks.append(cur)
                    cur, cur_w = [], 0.0
                cur.append((piece, width))
                cur_w += width
        if cur:
            chunks.append(cur)
        return chunks

    def _layout_poem_line(
        self, line_text: str, scansion: Scansion | None
    ) -> list[list[PlacedPiece]]:
        pieces = merged_line_pieces(line_text, scansion)
        tokens = self._split_tokens(pieces)
        if not tokens:
            return [[]]
        avail = MARGIN_X + CONTENT_W - X_POEM
        space_w = self._tw(" ", "", POEM_SIZE)
        rows: list[list[PlacedPiece]] = [[]]
        row_w = 0.0
        for token in tokens:
            chunks = self._chunk_token(token, avail)
            for idx, chunk in enumerate(chunks):
                chunk_w = sum(width for _, width in chunk)
                if idx > 0:
                    rows.append([])
                    row_w = 0.0
                gap = space_w if rows[-1] and idx == 0 else 0.0
                if rows[-1] and row_w + gap + chunk_w > avail:
                    rows.append([])
                    row_w = 0.0
                    gap = 0.0
                x = X_POEM + row_w + gap
                for piece, width in chunk:
                    rows[-1].append(PlacedPiece(
                        x, width, piece.text, piece.style,
                        piece.src_start, piece.src_end,
                    ))
                    x += width
                row_w += gap + chunk_w
        return rows

    def _mark_span_on_row(
        self, row: list[PlacedPiece], start: int, end: int
    ) -> tuple[float, float] | None:
        xs: list[float] = []
        for placed in row:
            if (
                placed.src_start is None
                or placed.src_end is None
                or placed.src_end - placed.src_start != len(placed.text)
            ):
                continue
            a = max(start, placed.src_start)
            b = min(end, placed.src_end)
            if b <= a:
                continue
            style = _font_style(placed.style)
            i0 = a - placed.src_start
            i1 = b - placed.src_start
            xs.append(placed.x + self._tw(placed.text[:i0], style, POEM_SIZE))
            xs.append(placed.x + self._tw(placed.text[:i1], style, POEM_SIZE))
        if not xs:
            return None
        return min(xs), max(xs)

    # ── poem ──

    def draw_poem_line(
        self,
        ln: PoemLine,
        rows: list[list[PlacedPiece]],
        *,
        stanza_no: int,
        first_in_stanza: bool,
        marks: list[tuple[int, int, str]],
    ) -> None:
        for ri, row in enumerate(rows):
            self._ensure(POEM_LH)
            base = self.y + POEM_LH * 0.78
            for placed in row:
                style = _font_style(placed.style)
                self._font(style, POEM_SIZE)
                self.pdf.set_text_color(*(BAR if placed.style == "bar" else INK))
                self.pdf.text(placed.x, base, self._t(placed.text))
            if ri == 0 and first_in_stanza:
                self._font("B", STANZA_NO_SIZE)
                self.pdf.set_text_color(*FAINT)
                self.pdf.text(MARGIN_X, base - 0.1, str(stanza_no))
            for start, end, severity in marks:
                span = self._mark_span_on_row(row, start, end)
                if span is None:
                    continue
                x0, x1 = span
                if severity == "error":
                    self.pdf.set_draw_color(*ERROR)
                    self.pdf.set_line_width(0.38)
                    self.pdf.set_dash_pattern()
                else:
                    self.pdf.set_draw_color(*WARNING)
                    self.pdf.set_line_width(0.32)
                    self.pdf.set_dash_pattern(dash=0.55, gap=0.55)
                self.pdf.line(x0, base + 1.15, x1, base + 1.15)
                self.pdf.set_dash_pattern()
            self.y += POEM_LH

    def _line_block_height(
        self,
        rows: list[list[PlacedPiece]],
        annotations: list[Annotation],
    ) -> float:
        h = max(len(rows), 1) * POEM_LH
        for ann in annotations:
            h += self._layout_annotation(ann)[2]
        return h + LINE_GAP

    def draw_stanza(
        self,
        stanza_no: int,
        stanza_lines: list[PoemLine],
        *,
        scansions: dict[int, Scansion | None],
        marks: dict[int, list[tuple[int, int, str]]],
        annotations: dict[int, list[Annotation]],
    ) -> None:
        rows_by_line = {
            ln.lineno: self._layout_poem_line(ln.text, scansions.get(ln.lineno))
            for ln in stanza_lines
        }
        height = sum(
            self._line_block_height(
                rows_by_line[ln.lineno], annotations.get(ln.lineno, [])
            )
            for ln in stanza_lines
        ) + STANZA_GAP
        full_page = BOTTOM - (MARGIN_TOP + 8.0)
        if height > self._available() and height <= full_page:
            self._new_page()
        for i, ln in enumerate(stanza_lines):
            rows = rows_by_line[ln.lineno]
            self._ensure(len(rows) * POEM_LH + 1.0)
            self.draw_poem_line(
                ln,
                rows,
                stanza_no=stanza_no,
                first_in_stanza=i == 0,
                marks=marks.get(ln.lineno, []),
            )
            anns = annotations.get(ln.lineno, [])
            if anns:
                self.y += 0.5
                for ann in anns:
                    self.draw_annotation(ann)
            self.y += LINE_GAP
        self.y += STANZA_GAP

    def draw_note_line(self, text: str) -> None:
        self._font("I", HINT_SIZE)
        self.pdf.set_text_color(*MUTED)
        for line in self._wrap(text, CONTENT_W, "I", HINT_SIZE):
            self._ensure(HINT_LH)
            self.pdf.text(MARGIN_X, self.y + HINT_LH * 0.78, self._t(line))
            self.y += HINT_LH
        self.y += 0.8

    def draw_summary_row(self, label: str, text: str) -> None:
        ann = Annotation(0, label, "warning", text)
        text_lines, _, height = self._layout_annotation(ann)
        self._ensure(height + 1.0)
        self._font("B", LABEL_SIZE)
        self.pdf.set_text_color(*INK)
        self.pdf.text(X_NOTE, self.y + NOTE_LH * 0.78 - 0.35, self._t(label.upper()))
        self._font("", NOTE_SIZE)
        for line in text_lines:
            self.pdf.text(X_TEXT, self.y + NOTE_LH * 0.78, self._t(line))
            self.y += NOTE_LH
        self.y += 0.8


def _humanize(stem: str) -> str:
    return stem.replace("_", " ").replace("-", " ").strip().title()


def collect_sheet_diagnostics(
    length: LengthResult,
    meter: list[MeterLine],
    rhyme: list[RhymeGroup],
    language_diagnostics: list[Diagnostic] | None,
) -> list[Diagnostic]:
    """All diagnostics that can appear on the sheet, in grading order."""
    diagnostics: list[Diagnostic] = list(length.diagnostics)
    diagnostics += [m.diagnostic for m in meter if m.diagnostic]
    diagnostics += [d for q in rhyme for d in q.diagnostics]
    if language_diagnostics:
        diagnostics += language_diagnostics
    return diagnostics


@dataclass(frozen=True)
class SheetContent:
    annotations: list[Annotation]
    marks: dict[int, list[tuple[int, int, str]]]
    scansions: dict[int, Scansion | None]
    show_no_problems: bool
    summary: list[tuple[str, str]]


def build_sheet_content(
    poem: Poem,
    length: LengthResult,
    meter: list[MeterLine],
    rhyme: list[RhymeGroup],
    language_diagnostics: list[Diagnostic] | None,
    form: forms.Form,
    kept: set[tuple] | None = None,
    *,
    checks: dict[str, bool] | None = None,
) -> SheetContent:
    """Everything the sheet prints, filtered by `kept` finding keys.
    `kept=None` includes every finding."""
    all_diagnostics = collect_sheet_diagnostics(
        length, meter, rhyme, language_diagnostics
    )
    if kept is None:
        included = all_diagnostics
        removed: set[tuple] = set()
    else:
        included = [d for d in all_diagnostics if finding_key(d) in kept]
        removed = {finding_key(d) for d in all_diagnostics} - kept
    enabled_all = checks is None or all(
        checks.get(key, True)
        for key in ("length", "meter", "rhyme", "spelling", "grammar")
    )
    lines_by_no = {ln.lineno: ln for ln in poem.lines}
    return SheetContent(
        annotations=collect_annotations(included),
        marks=collect_marks(included, lines_by_no),
        scansions={ln.lineno: m.scansion for ln, m in zip(poem.lines, meter, strict=True)},
        show_no_problems=not all_diagnostics and enabled_all,
        summary=summary_rows(
            poem, length, meter, rhyme, language_diagnostics, form, removed,
            checks=checks,
        ),
    )


def sheet_pdf_bytes(
    *,
    path: Path,
    poem: Poem,
    length: LengthResult,
    meter: list[MeterLine],
    rhyme: list[RhymeGroup],
    language_diagnostics: list[Diagnostic] | None,
    notes: list[str],
    skip_reason: str = "--no-language-tool",
    form: forms.Form | None = None,
    kept: set[tuple] | None = None,
    checks: dict[str, bool] | None = None,
) -> bytes:
    """Render the student sheet PDF in memory and return its bytes."""
    if form is None:
        form = forms.find_form(forms.default_form_name())
    content = build_sheet_content(
        poem, length, meter, rhyme, language_diagnostics, form, kept,
        checks=checks,
    )
    lines_by_no = {ln.lineno: ln for ln in poem.lines}
    annotations = content.annotations
    marks = content.marks
    scansions = content.scansions

    pdf = _SheetPDF(orientation="P", unit="mm", format="letter")
    family, unicode_ok = _register_fonts(pdf)
    pdf.sheet_family = family
    pdf.sheet_fold = (lambda s: s) if unicode_ok else _fold
    pdf.set_auto_page_break(False)
    sheet = _Sheet(pdf, family, unicode_ok)

    pdf.add_page()
    sheet.draw_header(path, poem, form.title.lower())

    structure = [a for a in annotations if a.lineno not in lines_by_no]
    on_lines: dict[int, list[Annotation]] = {}
    for ann in annotations:
        if ann.lineno in lines_by_no:
            on_lines.setdefault(ann.lineno, []).append(ann)
    if structure:
        sheet.draw_structure(structure)

    for stanza_no, stanza in enumerate(poem.stanzas, start=1):
        sheet.draw_stanza(
            stanza_no, stanza,
            scansions=scansions, marks=marks, annotations=on_lines,
        )

    if content.show_no_problems:
        sheet.y += 1.0
        sheet.draw_note_line("No problems found — the poem meets the assignment.")

    sheet.draw_heading("How it went", gap=2.6)
    for label, text in content.summary:
        sheet.draw_summary_row(label, text)
    if language_diagnostics is None and skip_reason != "--no-language-tool":
        sheet.draw_note_line(f"(Spelling and grammar were not checked: {skip_reason}.)")

    errors = [a for a in annotations if a.severity == "error"]
    if errors:
        sheet.draw_heading("Start here", size=SUBHEAD_SIZE, gap=2.6)
        for ann in errors:
            ln = lines_by_no.get(ann.lineno)
            where = f"Stanza {ln.stanza}, line {ln.stanza_line}" if ln else "Whole poem"
            sheet.draw_summary_row(ann.label, f"{where} — {ann.text}")
            if ann.hint:
                sheet.y -= 0.6
                sheet._font("I", HINT_SIZE)
                sheet.pdf.set_text_color(*MUTED)
                hint = ann.hint
                for line in sheet._wrap(f"Try: {hint}", TEXT_W, "I", HINT_SIZE):
                    sheet._ensure(HINT_LH)
                    sheet.pdf.text(X_TEXT, sheet.y + HINT_LH * 0.78, sheet._t(line))
                    sheet.y += HINT_LH
                sheet.y += 1.0

    if notes:
        sheet.y += 2.0
        for note in notes:
            sheet.draw_note_line(f"Note: {note}")

    return bytes(pdf.output())


def write_sheet(
    output: Path,
    *,
    path: Path,
    poem: Poem,
    length: LengthResult,
    meter: list[MeterLine],
    rhyme: list[RhymeGroup],
    language_diagnostics: list[Diagnostic] | None,
    notes: list[str],
    skip_reason: str = "--no-language-tool",
    form: forms.Form | None = None,
    kept: set[tuple] | None = None,
) -> None:
    output.write_bytes(sheet_pdf_bytes(
        path=path, poem=poem, length=length, meter=meter, rhyme=rhyme,
        language_diagnostics=language_diagnostics, notes=notes,
        skip_reason=skip_reason, form=form, kept=kept,
    ))
