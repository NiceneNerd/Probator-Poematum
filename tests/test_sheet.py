from __future__ import annotations

import re
from pathlib import Path

import pytest

import forms
import grade_poem as gp
import sheet

CODE_FRAME = re.compile(r"(error\[|warning\[|= note:|= help:|-->)")


@pytest.fixture(scope="session")
def pros():
    return gp.load_prosodic()


def _poem(lines: list[str]) -> gp.Poem:
    stanzas = []
    for bi, start in enumerate(range(0, len(lines), 4), start=1):
        chunk = lines[start:start + 4]
        stanzas.append([
            gp.PoemLine(start + pi, text, bi, pi)
            for pi, text in enumerate(chunk, start=1)
        ])
    return gp.Poem(Path("poem.txt"), stanzas)


def _meter_rhyme(pros, lines: list[str]):
    poem = _poem(lines)
    plines = gp.parse_prosodic(pros, lines)
    form = forms.find_form("common-meter")
    return gp.grade_meter(plines, poem.lines, form), gp.grade_rhyme(poem, plines, form)


# ───────────────────────────── friendly text ─────────────────────────────


def test_meter_friendly_texts(pros):
    cases = [
        (
            ["I walk along the quiet", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting by"],
            "meter:near-miss",
            "This line has 7 syllables; the meter wants 8 here.",
        ),
        (
            ["Still the wicked prosper always.", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting by"],
            "meter:stress",
            "The stresses don't seem to match the meter (this line reads naturally as "
            "trochaic); common meter uses iambs: da-DUM.",
        ),
        (
            ["The fire burns bright upon the hill", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting by"],
            "meter:ambiguous",
            "The syllable count depends on pronunciation: “fire” can be read with "
            "1 or 2 syllables; the meter expects 8 on this line.",
        ),
        (
            ["The blorptastic dragon is here", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting by"],
            "meter:ambiguous",
            "The scanner had to estimate the pronunciation of “blorptastic”; "
            "check that this line really has 8 syllables.",
        ),
        (
            ["I walk along", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting by"],
            "meter:incorrect",
            "This line has 4 syllables; the meter wants 8 here (off by 4).",
        ),
    ]
    for lines, code, expected in cases:
        meter, _ = _meter_rhyme(pros, lines)
        diag = meter[0].diagnostic
        assert diag is not None and diag.code == code
        assert diag.friendly == expected, (code, diag.friendly)
        assert "`" not in diag.friendly


def test_rhyme_friendly_texts(pros):
    cases = [
        (
            ["I walk along the quiet way", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting home"],
            "rhyme:incorrect",
            "Lines 2 and 4 of this stanza should rhyme; “sky” and “home” do not.",
        ),
        (
            ["I walk along the quiet way", "And watch the morning late",
             "The birds are singing all the day", "And clouds go drifting lane"],
            "rhyme:near-miss",
            "Lines 2 and 4 of this stanza should rhyme exactly; “late” and “lane” "
            "only share the vowel sound (assonance), not the consonants after it.",
        ),
        (
            ["I walk along the quiet way", "And watch the morning love",
             "The birds are singing all the day", "And clouds go drifting prove"],
            "rhyme:near-miss",
            "Lines 2 and 4 of this stanza should rhyme exactly; “love” and “prove” "
            "only share the final consonants (slant rhyme), not the vowel sound.",
        ),
        (
            ["I walk along the quiet way", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting sky"],
            "rhyme:near-miss",
            "Lines 2 and 4 end on the same word “sky”; they should really have two "
            "different words that rhyme.",
        ),
        (
            ["I walk along the quiet way", "And watch the morning zib",
             "The birds are singing all the day", "And clouds go drifting bib"],
            "rhyme:ambiguous",
            "The pronunciation of “zib” is not in the dictionary, so the rhyme "
            "between lines 2 and 4 is a guess; check it by ear.",
        ),
        (
            ["I walk along the quiet way", "And watch the morning in",
             "The birds are singing all the day", "And clouds have always been"],
            "rhyme:ambiguous",
            "Lines 2 and 4 rhyme exactly under one reading of the end word “been”, "
            "but not under the other; check which reading you meant.",
        ),
        (
            ["I walk along the quiet love", "And watch the morning sky",
             "The birds are singing all the prove", "And clouds go drifting by"],
            "rhyme:ambiguous",
            "Lines 1 and 3 may stay unrhymed (ABCB) or rhyme exactly (ABAB); "
            "“love” and “prove” only share the final consonants (slant rhyme), "
            "not the vowel sound.",
        ),
        (
            ["And all the day is done", "My hands have gentle been.",
             "My prayers have been holy and long.", "I know I have not sinned."],
            "rhyme:ambiguous",
            "Lines 2 and 4 do not rhyme exactly under any reading of the end word "
            "“been”; check it by ear.",
        ),
    ]
    for lines, code, expected in cases:
        _, rhyme = _meter_rhyme(pros, lines)
        diag = next(d for d in rhyme[0].diagnostics if d.code == code)
        assert diag.friendly == expected, (code, diag.friendly)
        assert "`" not in diag.friendly


def test_language_friendly_elision_and_spelling():
    lines = ["Are my suff'rings indeed.", "No comfort I recieved."]
    poem = _poem(lines)
    diagnostics = gp.check_language(poem, "en-US", gp.DEFAULT_IGNORE_RULES)
    elision = next(d for d in diagnostics if d.code == "spelling::elision")
    assert elision.friendly == (
        "“suff'rings” is a poetic elision (dropped letters marked by the "
        "apostrophe), not a misspelling."
    )
    spelling = next(d for d in diagnostics if d.code == "spelling")
    assert spelling.friendly == "Possible misspelling: “recieved”."


# ───────────────────────────── scansion ─────────────────────────────


def test_scansion_feet_stresses_and_merged_line(pros):
    lines = ["The birds are singing all the day", "They live long, prosper and grow great,"]
    plines = gp.parse_prosodic(pros, lines)
    meter = gp.grade_meter(plines, _poem(lines).lines, forms.find_form("common-meter"))

    sc = meter[0].scansion
    assert sc is not None
    assert [f.label for f in sc.feet] == ["iamb", "iamb", "pyrrhic", "iamb"]
    sylls = [s for f in sc.feet for s in f.syllables]
    assert [s.text for s in sylls] == [
        "The", "birds", "are", "sing", "ing", "all", "the", "day",
    ]
    assert [s.stressed for s in sylls] == [
        False, True, False, True, False, False, False, True,
    ]

    pieces = sheet.merged_line_pieces(lines[0], sc)
    assert "".join(p.text for p in pieces) == (
        "The birds | are sing|ing all | the day"
    )
    assert [(p.text, p.style) for p in pieces if p.style == "stress"] == [
        ("birds", "stress"), ("sing", "stress"), ("day", "stress"),
    ]
    # every source-backed piece maps back to its exact characters in the line
    for piece in pieces:
        if piece.src_start is not None:
            assert lines[0][piece.src_start:piece.src_end] == piece.text
    # a bar that splits a word is tight; bars between words have spaces
    display = "".join(p.text for p in pieces)
    assert "sing|ing" in display and " | " in display

    pieces = sheet.merged_line_pieces(lines[1], meter[1].scansion)
    assert "".join(p.text for p in pieces) == (
        "They live | long, pro|sper and grow | great,"
    )
    for piece in pieces:
        if piece.src_start is not None:
            assert lines[1][piece.src_start:piece.src_end] == piece.text
    # original punctuation survives the merged display untouched
    display = "".join(p.text for p in pieces)
    assert "long, pro|sper" in display
    assert display.endswith("great,")

    # missing scansion falls back to the plain line
    assert sheet.merged_line_pieces("Plain line", None) == [
        sheet.LinePiece("Plain line", "plain", 0, 10)
    ]


def test_merged_line_layout_wraps_and_maps_marks_to_original_offsets(pros):
    line = (
        "They live long, prosper and grow great, and still they never "
        "think of all the poor and lonely people waiting in the cold"
    )
    plines = gp.parse_prosodic(pros, [line])
    sc = gp.scansion_of(plines[0], line)
    pdf = sheet._SheetPDF(orientation="P", unit="mm", format="letter")
    family, unicode_ok = sheet._register_fonts(pdf)
    page = sheet._Sheet(pdf, family, unicode_ok)
    rows = page._layout_poem_line(line, sc)
    assert len(rows) > 1  # long merged line wraps instead of running past the margin
    avail = sheet.MARGIN_X + sheet.CONTENT_W - sheet.X_POEM
    for row in rows:
        right = max(p.x + p.width for p in row)
        assert right <= sheet.X_POEM + avail + 0.01
    # source-backed pieces still map to the original line after layout
    for row in rows:
        for placed in row:
            if placed.src_start is not None:
                assert line[placed.src_start:placed.src_end] == placed.text
    # a mark under a word maps to that word's placed range
    row = rows[0]
    target = next(p for p in row if p.text == "live")
    span = page._mark_span_on_row(row, target.src_start, target.src_end)
    assert span is not None
    assert span[0] == pytest.approx(target.x)
    assert span[1] == pytest.approx(target.x + target.width, abs=0.1)
    assert page._mark_span_on_row(row, 9999, 10000) is None


# ───────────────────────────── annotations ─────────────────────────────


def test_collect_annotations_labels_hints_and_plain_text():
    diags = [
        gp.Diagnostic(
            "warning", "rhyme:ambiguous", "optional end rhyme may be intended",
            friendly="Lines 1 and 3 may stay unrhymed (ABCB) or rhyme exactly "
                     "(ABAB); “love” and “prove” only share the final consonants "
                     "(slant rhyme), not the vowel sound.",
            helps=("lines 5 and 7 may stay unrhymed (ABCB) or rhyme exactly (ABAB)",),
            lineno=7,
        ),
        gp.Diagnostic(
            "warning", "meter:stress", "unexpected metrical pattern",
            friendly="The beats fall against the meter (this line reads as "
                     "trochaic); common meter wants iambic feet: light, then strong.",
            helps=("scansion: GREA ter THAN the SAND in.the SEA",),
            lineno=5,
        ),
        gp.Diagnostic(
            "error", "spelling", "possible misspelling of `recieved`",
            friendly="Possible misspelling: “recieved”.",
            helps=("did you mean `received` or `relieved`?",),
            lineno=7,
        ),
        gp.Diagnostic(
            "warning", "spelling::elision", "elided form `suff'rings`",
            friendly="“suff'rings” is a poetic elision (dropped letters marked by "
                     "the apostrophe), not a misspelling.",
            lineno=3,
        ),
        gp.Diagnostic(
            "error", "length", "found 3 4-line stanzas; expected 22–24",
            friendly="The poem has 3 4-line stanzas; the assignment asks for 22 to 24.",
            lineno=0,
        ),
    ]
    anns = sheet.collect_annotations(diags)
    assert [a.lineno for a in anns] == [0, 3, 5, 7, 7]
    assert [(a.label, a.severity) for a in anns] == [
        ("Length", "error"),
        ("Elision", "warning"),
        ("Meter", "warning"),
        ("Rhyme", "warning"),
        ("Spelling", "error"),
    ]
    by_label = {a.label: a for a in anns}
    assert by_label["Meter"].hint == ""   # scansion hint is shown by the strip
    assert by_label["Rhyme"].hint == ""   # terminal hint cites file line numbers
    assert by_label["Elision"].hint == ""
    assert by_label["Spelling"].hint == "Did you mean “received” or “relieved”?"
    assert by_label["Spelling"].text == "Possible misspelling: “recieved”."
    assert by_label["Rhyme"].text == diags[0].friendly  # friendly wins over message
    for ann in anns:
        for field in (ann.text, ann.hint):
            assert "`" not in field
            assert not CODE_FRAME.search(field)


def test_collect_marks_underlines_flagged_words_only():
    lines = [
        gp.PoemLine(1, "No comfort I recieved.", 1, 1),
        gp.PoemLine(2, "When blessings I should reap.", 1, 2),
    ]
    lines_by_no = {ln.lineno: ln for ln in lines}
    diagnostics = [
        gp.Diagnostic(
            "warning", "meter:incorrect", "line does not fit the meter",
            spans=(gp.Span(1, 0, len(lines[0].text), "x"),), lineno=1,
        ),
        gp.Diagnostic(
            "error", "spelling", "possible misspelling of `recieved`",
            spans=(gp.Span(1, 13, 21, "misspelled word"),), lineno=1,
        ),
        gp.Diagnostic(
            "warning", "rhyme:incorrect", "x",
            spans=(
                gp.Span(2, 24, 28, "first rhyme word", primary=False),
                gp.Span(2, 24, 28, "does not rhyme", primary=True),
            ), lineno=2,
        ),
    ]
    marks = sheet.collect_marks(diagnostics, lines_by_no)
    assert marks[1] == [(13, 21, "error")]  # whole-line meter span skipped
    assert marks[2] == [(24, 28, "warning")]


# ───────────────────────────── summary rows ─────────────────────────────


def test_summary_rows_singular_and_skipped_language():
    poem = _poem(["I walk along the quiet way", "And watch the morning sky",
                  "The birds are singing all the day", "And clouds go drifting by"])
    length = gp.LengthResult(True, "PASS — 1 4-line stanza", [])
    ok_meter = [gp.MeterLine("ok") for _ in range(4)]
    ok_rhyme = [gp.RhymeGroup("ok", [])]
    rows = sheet.summary_rows(
        poem, length, ok_meter, ok_rhyme, None, forms.find_form("common-meter")
    )
    assert rows == [
        ("Stanzas", "1 stanza of 4 lines — matches the assignment."),
        ("Meter", "All 4 lines fit the common meter pattern."),
        ("Rhyme", "The stanza rhymes as required."),
        ("Spelling", "Not checked."),
        ("Grammar", "Not checked."),
    ]


def test_summary_rows_counts_and_agreement():
    stanzas = [
        [gp.PoemLine((bi - 1) * 4 + pi, "x", bi, pi) for pi in range(1, 5)]
        for bi in range(1, 24)
    ]
    poem = gp.Poem(Path("poem.txt"), stanzas)
    meter = (
        [gp.MeterLine("ok")] * 57
        + [gp.MeterLine("ambiguous")] * 14
        + [gp.MeterLine("stress")] * 21
    )
    rhyme = (
        [gp.RhymeGroup("ok", [])] * 12
        + [gp.RhymeGroup("ambiguous", [])] * 7
        + [gp.RhymeGroup("near-miss", [])] * 3
        + [gp.RhymeGroup("incorrect", [])]
    )
    length = gp.LengthResult(True, "PASS — 23 4-line stanzas", [])
    common = forms.find_form("common-meter")
    rows = dict(sheet.summary_rows(poem, length, meter, rhyme, [], common))
    assert rows["Stanzas"] == "23 stanzas of 4 lines — matches the assignment."
    assert rows["Meter"] == (
        "Of 92 lines (common meter), 57 have perfect meter, 14 depend on pronunciation, "
        "and 21 have inaccurate stress patterns for the meter."
    )
    assert rows["Rhyme"] == (
        "Of 23 stanzas, 12 rhyme cleanly, 7 may need to be double-checked, 3 have "
        "slant rhymes, and 1 does not rhyme."
    )
    assert rows["Spelling"] == "No misspellings found."
    assert rows["Grammar"] == "No problems found."

    language = [
        gp.Diagnostic("error", "spelling", "x", friendly="Possible misspelling: “recieved”."),
        gp.Diagnostic("warning", "spelling::elision", "x"),
        gp.Diagnostic("warning", "grammar", "x"),
    ]
    rows = dict(sheet.summary_rows(poem, length, meter, rhyme, language, common))
    assert rows["Spelling"] == (
        "1 possible misspelling; 1 poetic elision (not spelling errors)."
    )
    assert rows["Grammar"] == "1 warning to review."

    failed = gp.LengthResult(False, "FAIL", [])
    rows = dict(sheet.summary_rows(
        poem, failed, [gp.MeterLine("ok")], [], [], common
    ))
    assert rows["Stanzas"] == (
        "23 stanzas of 4 lines; the assignment asks for 22–24 four-line stanzas "
        "or 11–12 eight-line stanzas."
    )
    assert rows["Rhyme"] == "No rhyme groups were found to check."

    ballad = forms.find_form("ballad-meter")
    ballad_rows = dict(sheet.summary_rows(
        poem, length, [gp.MeterLine("ok")] * 4, [], [], ballad
    ))
    assert ballad_rows["Meter"] == "All 4 lines fit the ballad meter pattern."
    ballad_partial = dict(sheet.summary_rows(
        poem, length, [gp.MeterLine("ok")] * 3 + [gp.MeterLine("near-miss")],
        [], [], ballad,
    ))
    assert ballad_partial["Meter"].startswith(
        "Of 4 lines (ballad meter), 3 have perfect meter, and 1 may be a syllable or two off"
    )


def test_summary_rows_use_form_title():
    poem = _poem(["I walk along the quiet way", "And watch the morning sky",
                  "The birds are singing all the day", "And clouds go drifting by"])
    length = gp.LengthResult(True, "PASS — 1 4-line stanza", [])
    rows = dict(sheet.summary_rows(
        poem, length, [gp.MeterLine("ok")] * 4, [gp.RhymeGroup("ok", [])], None,
        forms.find_form("common-meter")))
    assert rows["Meter"] == "All 4 lines fit the common meter pattern."
    assert rows["Stanzas"] == "1 stanza of 4 lines — matches the assignment."


def test_summary_rows_stanza_requirement_from_form(tmp_path):
    stanzas = [
        [gp.PoemLine((bi - 1) * 4 + pi, "x", bi, pi) for pi in range(1, 5)]
        for bi in range(1, 24)
    ]
    poem = gp.Poem(Path("poem.txt"), stanzas)
    form_path = tmp_path / "f.yaml"
    form_path.write_text("name: f\ntitle: F\nstanza:\n  4: [2, 3]\n", encoding="utf-8")
    form = forms.find_form(str(form_path))
    rows = dict(sheet.summary_rows(
        poem, gp.LengthResult(False, "FAIL", []), [], [], [], form
    ))
    assert rows["Stanzas"] == (
        "23 stanzas of 4 lines; the assignment asks for 2–3 four-line stanzas."
    )


def test_summary_rows_rhyme_group_label_uses_block_size():
    stanzas = [[gp.PoemLine(i + 1, "x", 1, i + 1) for i in range(8)]]
    poem = gp.Poem(Path("poem.txt"), stanzas)
    rows = dict(sheet.summary_rows(
        poem, gp.LengthResult(True, "PASS", []), [],
        [gp.RhymeGroup("ok", [])] * 2, [], forms.find_form("common-meter"),
    ))
    assert rows["Rhyme"] == "All 2 4-line groups rhyme as required."


# ───────────────────────────── CLI / PDF ─────────────────────────────


def test_sheet_flag_writes_pdf_without_code_diagnostics(tmp_path, capsys):
    poem_path = tmp_path / "poem.txt"
    poem_path.write_text(
        "---\ntitle: Morning Walk\nauthor: Test Student\n---\n\n"
        "I walk along the quiet way\n"
        "And watch the morning sky\n"
        "The birds are singing all the day\n"
        "And clouds go drifting by\n",
        encoding="utf-8",
    )
    pdf_path = tmp_path / "sheet.pdf"
    code = gp.main([str(poem_path), "--no-language-tool", "--sheet", str(pdf_path)])
    assert code == 0
    out = capsys.readouterr().out
    assert "error[length]" in out  # terminal report still prints
    data = pdf_path.read_bytes()
    assert data.startswith(b"%PDF")
    assert len(data) > 2000


def test_sheet_written_even_with_language_tool(tmp_path, capsys):
    poem_path = tmp_path / "poem.txt"
    poem_path.write_text(
        "Are my suff'rings indeed.\nNo comfort I recieved.\n"
        "The morning light is soft and gray.\nAnd fills the quiet street\n",
        encoding="utf-8",
    )
    pdf_path = tmp_path / "sheet.pdf"
    code = gp.main([str(poem_path), "--sheet", str(pdf_path)])
    assert code == 0
    capsys.readouterr()
    data = pdf_path.read_bytes()
    assert data.startswith(b"%PDF")
    assert len(data) > 2000


def test_summary_rows_beat_form_uses_beat_wording():
    stanzas = [[gp.PoemLine(i + 1, "x", 1, i + 1) for i in range(5)]]
    poem = gp.Poem(Path("poem.txt"), stanzas)
    meter = [gp.MeterLine("ok")] * 3 + [gp.MeterLine("near-miss")] * 2
    rows = dict(sheet.summary_rows(
        poem, gp.LengthResult(True, "PASS — 1 5-line stanza", []),
        meter, [gp.RhymeGroup("ok", [])], [], forms.find_form("limerick"),
    ))
    assert rows["Meter"] == (
        "Of 5 lines (limerick), 3 have perfect meter, and 2 may have a beat or two off."
    )


# ───────────────────────────── filtered sheets ─────────────────────────────


def _filter_inputs():
    poem = _poem(["I walk along the quiet way", "And watch the morning sky",
                  "The birds are singing all the day", "And clouds go drifting by"])
    length_diag = gp.Diagnostic(
        "error", "length", "wrong shape", friendly="Wrong shape.", lineno=0
    )
    meter_diag = gp.Diagnostic(
        "warning", "meter:near-miss", "7 syllables",
        friendly="This line has 7 syllables; the meter wants 8 here.", lineno=1,
        spans=(gp.Span(1, 2, 6, "stress"),),
    )
    spelling = gp.Diagnostic(
        "warning", "spelling::elision", "elision", friendly="Elision.", lineno=2
    )
    grammar = gp.Diagnostic(
        "error", "grammar", "grammar issue", friendly="Check this sentence.", lineno=3
    )
    length = gp.LengthResult(False, "FAIL", [length_diag])
    meter = [
        gp.MeterLine("near-miss", meter_diag),
        gp.MeterLine("ok"),
        gp.MeterLine("ok"),
        gp.MeterLine("ok"),
    ]
    rhyme = [gp.RhymeGroup("ok", [])]
    language = [spelling, grammar]
    return poem, length, meter, rhyme, language, forms.find_form("common-meter")


def test_build_sheet_content_unfiltered_matches_everything():
    poem, length, meter, rhyme, language, form = _filter_inputs()
    content = sheet.build_sheet_content(poem, length, meter, rhyme, language, form)
    assert len(content.annotations) == 4
    assert content.marks == {1: [(2, 6, "warning")]}
    assert content.show_no_problems is False
    rows = dict(content.summary)
    assert rows["Stanzas"] == (
        "1 stanza of 4 lines; the assignment asks for 22–24 four-line stanzas "
        "or 11–12 eight-line stanzas."
    )
    assert rows["Meter"] == (
        "Of 4 lines (common meter), 3 have perfect meter, "
        "and 1 may be a syllable or two off."
    )
    assert rows["Spelling"] == (
        "No misspellings found; 1 poetic elision (not spelling errors)."
    )
    assert rows["Grammar"] == "1 error to review."


def test_build_sheet_content_treats_removed_findings_as_absent():
    poem, length, meter, rhyme, language, form = _filter_inputs()
    all_diags = sheet.collect_sheet_diagnostics(length, meter, rhyme, language)
    grammar = language[1]
    content = sheet.build_sheet_content(
        poem, length, meter, rhyme, language, form,
        kept={sheet.finding_key(grammar)},
    )
    assert [a.label for a in content.annotations] == ["Grammar"]
    assert content.marks == {}
    rows = dict(content.summary)
    assert rows["Stanzas"] == (
        "1 stanza of 4 lines, 1 dropped as a false positive."
    )
    assert rows["Meter"] == (
        "All 4 lines fit the common meter pattern, 1 dropped as a false positive."
    )
    assert rows["Rhyme"] == "The stanza rhymes as required."
    assert rows["Spelling"] == (
        "No misspellings found, 1 dropped as a false positive."
    )
    assert rows["Grammar"] == "1 error to review."

    empty = sheet.build_sheet_content(
        poem, length, meter, rhyme, language, form, kept=set()
    )
    assert empty.annotations == []
    assert empty.marks == {}
    assert empty.show_no_problems is False
    empty_rows = dict(empty.summary)
    assert empty_rows["Stanzas"] == (
        "1 stanza of 4 lines, 1 dropped as a false positive."
    )
    assert empty_rows["Grammar"] == (
        "No problems found, 1 dropped as a false positive."
    )

    # A poem with no findings at all still says so when everything is kept.
    clean = sheet.build_sheet_content(
        poem, gp.LengthResult(True, "PASS", []),
        [gp.MeterLine("ok")] * 4, [gp.RhymeGroup("ok", [])], [], form,
        kept=set(),
    )
    assert clean.show_no_problems is True
    assert len(all_diags) == 4


def test_write_sheet_with_kept_subset_writes_pdf(tmp_path):
    poem, length, meter, rhyme, language, form = _filter_inputs()
    out = tmp_path / "sheet.pdf"
    sheet.write_sheet(
        out, path=Path("poem.txt"), poem=poem, length=length, meter=meter,
        rhyme=rhyme, language_diagnostics=language, notes=[], form=form,
        kept=set(),
    )
    data = out.read_bytes()
    assert data.startswith(b"%PDF")
    assert len(data) > 2000


def test_summary_rows_dropped_clause_counts_per_category_and_ignores_stale():
    poem, length, meter, rhyme, language, form = _filter_inputs()
    length_diag = length.diagnostics[0]
    meter_diag = meter[0].diagnostic
    assert meter_diag is not None
    grammar_error = language[1]
    grammar_warning = gp.Diagnostic(
        "warning", "grammar", "another grammar issue",
        friendly="Check this phrase.", lineno=4,
    )
    language = [language[0], grammar_error, grammar_warning]
    removed = {
        sheet.finding_key(length_diag),
        sheet.finding_key(meter_diag),
        sheet.finding_key(grammar_warning),
        (999, "warning", "grammar", "stale", "", (), (), (), None, None),
    }
    rows = dict(sheet.summary_rows(
        poem, length, meter, rhyme, language, form, removed
    ))
    assert rows["Stanzas"] == (
        "1 stanza of 4 lines, 1 dropped as a false positive."
    )
    assert rows["Meter"] == (
        "All 4 lines fit the common meter pattern, 1 dropped as a false positive."
    )
    assert rows["Rhyme"] == "The stanza rhymes as required."
    assert rows["Spelling"] == (
        "No misspellings found; 1 poetic elision (not spelling errors)."
    )
    assert rows["Grammar"] == (
        "1 error to review, 1 dropped as a false positive."
    )

    # Several dropped findings in one category use the same wording with a count.
    removed_many = {sheet.finding_key(d) for d in length.diagnostics}
    removed_many.add(sheet.finding_key(language[0]))
    assert len(length.diagnostics) == 1
    many = dict(sheet.summary_rows(
        poem, length, meter, rhyme, language, form, removed_many
    ))
    assert many["Stanzas"] == (
        "1 stanza of 4 lines, 1 dropped as a false positive."
    )
    assert many["Spelling"] == (
        "No misspellings found, 1 dropped as a false positive."
    )


def test_summary_rows_disabled_checks_read_not_checked():
    poem, length, meter, rhyme, language, form = _filter_inputs()
    removed = {sheet.finding_key(language[1])}
    rows = dict(sheet.summary_rows(
        poem, length, meter, rhyme, language, form, removed,
        checks={"length": False, "meter": False, "rhyme": False,
                "spelling": False, "grammar": False},
    ))
    assert rows == {
        "Stanzas": "Not checked.",
        "Meter": "Not checked.",
        "Rhyme": "Not checked.",
        "Spelling": "Not checked.",
        "Grammar": "Not checked.",
    }
    partial = dict(sheet.summary_rows(
        poem, length, meter, rhyme, language, form, removed,
        checks={"length": True, "meter": False, "rhyme": True,
                "spelling": False, "grammar": True},
    ))
    assert partial["Stanzas"].startswith("1 stanza of 4 lines")
    assert partial["Meter"] == "Not checked."
    assert partial["Rhyme"] == "The stanza rhymes as required."
    assert partial["Spelling"] == "Not checked."
    assert partial["Grammar"] == (
        "No problems found, 1 dropped as a false positive."
    )


def test_build_sheet_content_disabled_checks_do_not_claim_success():
    poem, length, meter, rhyme, language, form = _filter_inputs()
    clean = sheet.build_sheet_content(
        poem, gp.LengthResult(True, "PASS", []),
        [gp.MeterLine("ok")] * 4, [gp.RhymeGroup("ok", [])], [], form,
        kept=set(),
        checks={"length": False, "meter": False, "rhyme": False,
                "spelling": False, "grammar": False},
    )
    assert clean.annotations == [] and clean.marks == {}
    assert clean.show_no_problems is False
    assert dict(clean.summary)["Grammar"] == "Not checked."


def test_sheet_pdf_bytes_matches_write_sheet(tmp_path):
    poem, length, meter, rhyme, language, form = _filter_inputs()
    kwargs = dict(
        path=Path("poem.txt"), poem=poem, length=length, meter=meter,
        rhyme=rhyme, language_diagnostics=language, notes=[], form=form,
        kept={sheet.finding_key(language[1])},
        checks={"length": True, "meter": True, "rhyme": True,
                "spelling": True, "grammar": True},
    )
    direct = sheet.sheet_pdf_bytes(**kwargs)
    out = tmp_path / "sheet.pdf"
    sheet.write_sheet(
        out, path=Path("poem.txt"), poem=poem, length=length, meter=meter,
        rhyme=rhyme, language_diagnostics=language, notes=[], form=form,
        kept={sheet.finding_key(language[1])},
    )
    on_disk = out.read_bytes()
    assert direct.startswith(b"%PDF") and on_disk.startswith(b"%PDF")
    assert len(direct) == len(on_disk)
    norm = lambda data: re.sub(rb"D:\d{14}", b"D:00000000000000", data)
    assert norm(direct) == norm(on_disk)
    assert direct.count(b"/Type /Page") == on_disk.count(b"/Type /Page")
