from __future__ import annotations

import json
from pathlib import Path

import pytest

import forms
import grade_poem as gp

CLEAN_Q = [
    "I walk along the quiet way",
    "And watch the morning sky",
    "The birds are singing all the day",
    "And clouds go drifting by",
]

CLEAN_Q2 = [
    "The river runs across the land",
    "And winds through all the town",
    "It makes the valley green and bright",
    "And turns the blue to brown",
]

CLEAN_Q3 = [
    "The morning light is soft and gray.",
    "And fills the quiet street",
    "The birds begin to sing and play",
    "Their songs are clear and sweet",
]


@pytest.fixture(scope="session")
def pros():
    return gp.load_prosodic()


def make_poem(lines: list[str], stanza_size: int = 4) -> gp.Poem:
    stanzas = []
    for bi, start in enumerate(range(0, len(lines), stanza_size), start=1):
        chunk = lines[start:start + stanza_size]
        stanzas.append([
            gp.PoemLine(start + pi, text, bi, pi)
            for pi, text in enumerate(chunk, start=1)
        ])
    return gp.Poem(Path("poem.txt"), stanzas)


def run_meter_rhyme(
    pros, lines: list[str], stanza_size: int = 4, form: forms.Form | None = None
):
    poem = make_poem(lines, stanza_size)
    plines = gp.parse_prosodic(pros, lines)
    meter = gp.grade_meter(
        plines, poem.lines, form or forms.find_form("common-meter")
    )
    rhyme = gp.grade_rhyme(poem, plines, form or forms.find_form("common-meter"))
    return poem, plines, meter, rhyme


def full_text(d: gp.Diagnostic) -> str:
    parts = [d.message]
    parts += [sp.label for sp in d.spans]
    parts += list(d.notes)
    parts += list(d.helps)
    return " ".join(parts)


# ───────────────────────────── reading / frontmatter ─────────────────────────────


def test_frontmatter_stripped_and_title_author_read(tmp_path):
    path = tmp_path / "poem.txt"
    path.write_text(
        "---\ntitle: Morning Walk\nauthor: Test Student\n---\n\n"
        + "\n".join(CLEAN_Q) + "\n",
        encoding="utf-8",
    )
    poem = gp.read_poem(path)
    assert poem.title == "Morning Walk"
    assert poem.author == "Test Student"
    assert len(poem.stanzas) == 1
    assert len(poem.lines) == 4
    assert poem.lines[0].lineno == 6
    assert poem.lines[0].stanza == 1 and poem.lines[0].stanza_line == 1
    assert poem.lines[3].lineno == 9 and poem.lines[3].stanza_line == 4


def test_frontmatter_reads_form_and_overrides(tmp_path):
    path = tmp_path / "poem.txt"
    path.write_text(
        "---\nform: sonnet\noverrides:\n  meter:\n    tolerance: 1\n---\n\n"
        + "\n".join(CLEAN_Q) + "\n",
        encoding="utf-8",
    )
    poem = gp.read_poem(path)
    assert poem.form == "sonnet"
    assert poem.overrides == {"meter": {"tolerance": 1}}


def test_frontmatter_reads_meter_and_resolves_legacy_form(tmp_path):
    path = tmp_path / "poem.txt"
    path.write_text(
        "---\ntitle: Ballad\nmeter: Ballad meter (think 12/8 time signature)\n---\n\n"
        + "\n".join(CLEAN_Q) + "\n",
        encoding="utf-8",
    )
    poem = gp.read_poem(path)
    assert poem.meter == "Ballad meter (think 12/8 time signature)"
    assert forms.resolve_form(None, poem.form, poem.meter).name == "ballad-meter"

    declared_common = gp.Poem(path, poem.stanzas, meter="Common Meter")
    assert forms.resolve_form(None, None, declared_common.meter).name == "common-meter"
    undeclared = gp.Poem(path, poem.stanzas)
    assert forms.resolve_form(None, None, undeclared.meter).name == "common-meter"


def test_invalid_yaml_frontmatter_skipped_with_note(tmp_path):
    path = tmp_path / "poem.txt"
    path.write_text("---\ntitle: [unclosed\n---\n\n" + "\n".join(CLEAN_Q), encoding="utf-8")
    poem = gp.read_poem(path)
    assert poem.stanzas and len(poem.lines) == 4
    assert poem.notes and "not valid YAML" in poem.notes[0]
    assert poem.lines[0].lineno == 5


def test_non_mapping_frontmatter_skipped_with_note(tmp_path):
    path = tmp_path / "poem.txt"
    path.write_text("---\n- one\n- two\n---\n" + "\n".join(CLEAN_Q), encoding="utf-8")
    poem = gp.read_poem(path)
    assert len(poem.lines) == 4
    assert poem.notes and "not a YAML mapping" in poem.notes[0]


def test_markdown_headers_and_italic_notes_skipped(tmp_path):
    path = tmp_path / "poem.txt"
    path.write_text(
        "---\ntitle: T\n---\n\n# Title\n\n## I. Job\n\n"
        + "\n".join(CLEAN_Q) + "\n\n*(editorial note)*\n\n"
        + "\n".join(CLEAN_Q2) + "\n",
        encoding="utf-8",
    )
    poem = gp.read_poem(path)
    assert [len(s) for s in poem.stanzas] == [4, 4]
    assert poem.lines[0].text == CLEAN_Q[0]


def test_stanza_splitting_and_file_line_numbers(tmp_path):
    path = tmp_path / "poem.txt"
    path.write_text(
        "line one\nline two\n\n\nline three\nline four\nline five\n",
        encoding="utf-8",
    )
    poem = gp.read_poem(path)
    assert [len(s) for s in poem.stanzas] == [2, 3]
    assert [(ln.lineno, ln.stanza, ln.stanza_line) for ln in poem.lines] == [
        (1, 1, 1), (2, 1, 2), (5, 2, 1), (6, 2, 2), (7, 2, 3),
    ]


# ───────────────────────────── length ─────────────────────────────


def test_length_accepts_all_allowed_shapes():
    form = forms.find_form("common-meter")
    for size, counts in ((4, (22, 23, 24)), (8, (11, 12))):
        for count in counts:
            lines = CLEAN_Q * (count * size // 4)
            result = gp.grade_length(make_poem(lines, size), form)
            assert result.passed, (size, count, result.summary)
            assert not result.diagnostics


def test_length_rejects_wrong_counts_mixed_and_bad_blocks():
    form = forms.find_form("common-meter")
    for count in (21, 25):
        result = gp.grade_length(make_poem(CLEAN_Q * count, 4), form)
        assert not result.passed
        assert any("expected 22–24" in d.message for d in result.diagnostics)
    for count in (10, 13):
        result = gp.grade_length(make_poem(CLEAN_Q * (count * 2), 8), form)
        assert not result.passed
        assert any("expected 11–12" in d.message for d in result.diagnostics)
    mixed = make_poem(CLEAN_Q * 3, 4)
    mixed.stanzas.append(mixed.stanzas[0] + mixed.stanzas[0])
    result = gp.grade_length(mixed, form)
    assert not result.passed
    assert any("mixed stanza lengths" in d.message for d in result.diagnostics)
    bad = gp.Poem(Path("x"), [
        [gp.PoemLine(i + 1, text, 1, i + 1) for i, text in enumerate(CLEAN_Q + ["extra line"])],
        [gp.PoemLine(i + 6, text, 2, i + 1) for i, text in enumerate(CLEAN_Q)],
    ])
    result = gp.grade_length(bad, form)
    assert not result.passed
    block_diag = next(d for d in result.diagnostics if "5 lines" in d.message)
    assert block_diag.lineno == 1 and block_diag.stanza == 1
    assert block_diag.spans[0].label == "stanza has 5 lines"
    empty = gp.grade_length(gp.Poem(Path("x"), []), form)
    assert not empty.passed and empty.diagnostics[0].code == "length"


def test_length_uses_form_stanza_counts():
    form = forms.find_form("common-meter")
    assert gp.grade_length(make_poem(CLEAN_Q * 23), form).passed
    assert not gp.grade_length(make_poem(CLEAN_Q * 21), form).passed
    assert not gp.grade_length(make_poem(CLEAN_Q * 25), form).passed
    assert gp.grade_length(make_poem(CLEAN_Q * 24, 8), form).passed   # 12 eight-line stanzas
    assert not gp.grade_length(make_poem(CLEAN_Q * 6, 8), form).passed


def test_length_rejects_stanza_length_not_in_form():
    form = forms.find_form("haiku")
    result = gp.grade_length(make_poem(CLEAN_Q, 4), form)
    assert not result.passed
    assert any("3" in d.message for d in result.diagnostics)


def test_length_reports_mixed_lengths_from_form():
    form = forms.find_form("common-meter")
    poem = make_poem(CLEAN_Q * 2)
    poem.stanzas.append(make_poem(CLEAN_Q * 2, 8).stanzas[0])   # one 8-line stanza
    result = gp.grade_length(poem, form)
    assert not result.passed
    assert any("mixed stanza lengths" in d.message for d in result.diagnostics)


def test_length_requirement_text_from_form():
    form = forms.find_form("common-meter")
    assert forms.stanza_requirement_text(form) == (
        "22–24 four-line stanzas or 11–12 eight-line stanzas"
    )
    assert forms.stanza_requirement_text(form, digits=True) == (
        "22–24 4-line stanzas or 11–12 8-line stanzas"
    )


# ───────────────────────────── rhyme logic (pure) ─────────────────────────────


def test_classify_rimes():
    assert gp.classify_rimes("eɪ", "eɪ")[0] == "perfect"
    assert gp.classify_rimes("eɪt", "eɪn")[0] == "assonance"
    assert gp.classify_rimes("aɪt", "aɪd")[0] == "assonance"
    assert gp.classify_rimes("ʌv", "uv")[0] == "slant"
    assert gp.classify_rimes("ɔn", "oʊn")[0] == "slant"
    assert gp.classify_rimes("o", "eɪ")[0] is None
    assert gp.classify_rimes("", "eɪ")[0] is None


def test_rime_of_starts_at_stressed_vowel():
    assert gp.rime_of(["'striːt"]) == "it"
    assert gp.rime_of(["'weɪ"]) == "eɪ"
    assert gp.rime_of(["ə", "'wɛɪ"]) == "ɛɪ"
    assert gp.rime_of(["ə", "'ɡɛn"]) == "ɛn"


def test_rime_of_folds_affricate_ligatures():
    # the dictionary spells "ch"/"j" as ligatures; espeak guesses use digraphs
    assert gp.rime_of(["'spiːʧ"]) == gp.rime_of(["'siːtʃ"]) == "itʃ"
    assert gp.rime_of(["'ʤʌʤ"]) == gp.rime_of(["'dʒʌdʒ"]) == "ʌdʒ"


def test_rime_of_ignores_a_reduced_prefix_carrying_primary_stress():
    # Prosodic marks the reduced prefix of "upright" as primary-stressed in one
    # entry; the rhyme still starts at the full vowel of "right"
    assert gp.rime_of(["ə", "'praɪt"]) == "aɪt"
    assert gp.rime_of(["'ə", "`praɪt"]) == "aɪt"
    # a genuine change of reading is still reported
    assert gp.rime_of(["'kɑn", "tɛnt"]) == "ɑntɛnt"
    assert gp.rime_of(["kən", "'tɛnt"]) == "ɛnt"


def _ending(word: str, *rimes: str, guessed: bool = False) -> gp.Ending:
    return gp.Ending(word, tuple(rimes), guessed)


def test_judge_rhyme_pair_verdicts():
    day, play = _ending("day", "eɪ"), _ending("play", "eɪ")
    late, lane = _ending("late", "eɪt"), _ending("lane", "eɪn")
    love, prove = _ending("love", "ʌv"), _ending("prove", "uv")
    sky, home = _ending("sky", "aɪ"), _ending("home", "oʊm")

    assert gp.judge_rhyme_pair(day, play, required=True).verdict == "ok"
    near = gp.judge_rhyme_pair(late, lane, required=True)
    assert near.verdict == "near-miss" and near.kind == "assonance"
    assert gp.judge_rhyme_pair(love, prove, required=True).kind == "slant"
    assert gp.judge_rhyme_pair(sky, home, required=True).verdict == "incorrect"

    assert gp.judge_rhyme_pair(sky, home, required=False).verdict == "ok"
    optional = gp.judge_rhyme_pair(love, prove, required=False)
    assert optional.verdict == "ambiguous" and "ABAB or ABCB" in optional.message

    same = gp.judge_rhyme_pair(day, _ending("day", "eɪ"), required=True)
    assert same.verdict == "near-miss" and same.kind == "identical"
    assert "same end word" in same.message

    guessed = gp.judge_rhyme_pair(_ending("zib", "ɪb", guessed=True), _ending("bib", "ɪb"), True)
    assert guessed.verdict == "ambiguous" and guessed.kind == "guessed"
    assert "guessed" in guessed.message

    mixed = gp.judge_rhyme_pair(_ending("in", "ɪn"), _ending("been", "ɪn", "ən"), True)
    assert mixed.verdict == "ambiguous" and mixed.kind == "mixed"
    assert "variants" in mixed.message

    variants = gp.judge_rhyme_pair(_ending("cut", "ʌt"), _ending("minute", "ɪnət", "ut"), True)
    assert variants.verdict == "ambiguous" and variants.kind == "variants"
    assert "variants" in variants.message

    assert gp.judge_rhyme_pair(None, play, required=True).verdict == "incorrect"
    assert gp.judge_rhyme_pair(None, play, required=False).verdict == "ok"


# ───────────────────────────── meter / rhyme integration ─────────────────────────────


def test_clean_quatrains_pass_meter_and_rhyme(pros):
    _, _, meter, rhyme = run_meter_rhyme(pros, CLEAN_Q + CLEAN_Q2)
    assert [m.verdict for m in meter] == ["ok"] * 8
    assert all(m.diagnostic is None for m in meter)
    assert [q.verdict for q in rhyme] == ["ok", "ok"]
    assert all(not q.diagnostics for q in rhyme)


def test_meter_syllable_severities(pros):
    lines = ["I walk along the quiet", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting by"]
    _, _, meter, _ = run_meter_rhyme(pros, lines)
    first = meter[0]
    d = first.diagnostic
    assert first.verdict == "near-miss"
    assert d.code == "meter:near-miss" and d.severity == "warning"
    assert d.message == "syllable count is off"
    text = full_text(d)
    assert "expected 8" in text and "off by 1" in text
    assert d.spans[0].start == 0 and d.spans[0].end == len(lines[0])
    assert d.spans[0].label == "7 syllables; expected 8"

    lines = ["I walk along", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting by"]
    _, _, meter, _ = run_meter_rhyme(pros, lines)
    first = meter[0]
    d = first.diagnostic
    assert first.verdict == "incorrect"
    assert d.code == "meter:incorrect" and d.severity == "error"
    assert d.message == "line does not fit the meter"
    assert "off by 4" in full_text(d)


def test_meter_stress_is_warning_only(pros):
    lines = ["I walk along the quiet way", "Still the wicked prosper.",
             "The birds are singing all the day", "And clouds go drifting by"]
    _, _, meter, _ = run_meter_rhyme(pros, lines)
    first = meter[1]
    d = first.diagnostic
    assert first.verdict == "stress"
    assert d.code == "meter:stress" and d.severity == "warning"
    assert d.message == "unexpected metrical pattern"
    assert d.spans[0].label == "reads as trochaic"
    assert "stanza 1, line 2" in d.notes
    assert "6 syllables" in d.notes
    assert "feet: trochee | trochee | trochee" in d.notes
    assert not any("stress score" in n for n in d.notes)
    assert first.scansion is not None
    assert [f.label for f in first.scansion.feet] == ["trochee"] * 3
    assert any(h.startswith("scansion: ") for h in d.helps)
    assert all(m.verdict == "ok" for i, m in enumerate(meter) if i != 1)


def test_stress_uses_word_stresses_not_parse_labels(pros):
    line = "Still the wicked prosper."
    plines = gp.parse_prosodic(pros, [line])
    sc = gp.scansion_of(plines[0], line)
    flags = [s.stressed for f in sc.feet for s in f.syllables]
    expected = [
        s.stress in ("P", "S")
        for wt in plines[0].wordtokens
        if not wt.is_punc and wt.has_wordform
        for s in wt.wordform.syllables
    ]
    assert flags == expected == [True, False] * 3


def test_meter_targets_come_from_form(pros):
    form = forms.find_form("haiku")
    lines = ["The morning light shines", "The morning light is shining", "The sun is shining"]
    poem = make_poem(lines, 3)
    plines = gp.parse_prosodic(pros, lines)
    meter = gp.grade_meter(plines, poem.lines, form)
    assert [m.verdict for m in meter] == ["ok", "ok", "ok"]


def test_meter_targets_cycle_within_stanza():
    form = forms.find_form("common-meter")
    assert form.syllable_target(1) == 8
    assert form.syllable_target(2) == 6
    assert form.syllable_target(5) == 8
    assert form.syllable_target(8) == 6


def test_meter_slack_and_tolerance_from_form(pros):
    lines = ["I walk along the quiet", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting by"]
    poem = make_poem(lines)
    plines = gp.parse_prosodic(pros, lines)
    common = gp.grade_meter(plines, poem.lines, forms.find_form("common-meter"))
    ballad = gp.grade_meter(plines, poem.lines, forms.find_form("ballad-meter"))
    assert common[0].verdict == "near-miss"   # off by 1 warns
    assert ballad[0].verdict == "ok"          # off by 1 is free


def test_meter_iambic_flag_controls_stress_warning(pros):
    lines = ["I walk along the quiet way", "Still the wicked prosper.",
             "The birds are singing all the day", "And clouds go drifting by"]
    poem = make_poem(lines)
    plines = gp.parse_prosodic(pros, lines)
    common = gp.grade_meter(plines, poem.lines, forms.find_form("common-meter"))
    ballad = gp.grade_meter(plines, poem.lines, forms.find_form("ballad-meter"))
    assert common[1].verdict == "stress"
    assert ballad[1].verdict == "ok"


def test_meter_short_line_rule_from_form(pros):
    # a 4-syllable last line is accepted only when the form allows it
    lines = ["I walk along the quiet way", "And watch the morning sky",
             "The birds are singing all the day", "The sun is bright"]
    poem = make_poem(lines)
    plines = gp.parse_prosodic(pros, lines)
    common = gp.grade_meter(plines, poem.lines, forms.find_form("common-meter"))
    ballad = gp.grade_meter(plines, poem.lines, forms.find_form("ballad-meter"))
    assert common[3].verdict == "near-miss"
    assert ballad[3].verdict == "ok"


def test_ballad_meter_leniency_and_severities(pros):
    common_form = forms.find_form("common-meter")
    ballad_form = forms.find_form("ballad-meter")
    # two syllables off: warning in ballad too
    lines = ["And clouds go drifting by", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting by"]
    _, plines, _, _ = run_meter_rhyme(pros, lines)
    poem = make_poem(lines)
    two_off = gp.grade_meter(plines, poem.lines, ballad_form)[0]
    assert two_off.verdict == "near-miss"
    assert two_off.diagnostic.code == "meter:near-miss"
    assert two_off.diagnostic.severity == "warning"

    # three or more syllables off: error unaffected by ballad license
    lines = ["The morning light shines", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting by"]
    _, plines, _, _ = run_meter_rhyme(pros, lines)
    poem = make_poem(lines)
    three_off = gp.grade_meter(plines, poem.lines, ballad_form)[0]
    assert three_off.verdict == "incorrect"
    assert three_off.diagnostic.code == "meter:incorrect"
    assert three_off.diagnostic.severity == "error"
    common = gp.grade_meter(plines, poem.lines, common_form)[0]
    assert common.verdict == "incorrect"


def test_beats_mode_counts_stressed_syllables(pros):
    form = forms.find_form("limerick")
    lines = ["There once was a lady who wore",
             "A hat with a feather on it",
             "She looked so fine",
             "She danced the whole night",
             "And the ladies were all surprised"]
    poem = make_poem(lines, 5)
    plines = gp.parse_prosodic(pros, lines)
    meter = gp.grade_meter(plines, poem.lines, form)
    # every line is within the form's one-beat tolerance
    assert [m.verdict for m in meter] == ["ok"] * 5
    assert all(m.diagnostic is None for m in meter)


def test_beats_mode_skips_syllable_check(pros):
    form = forms.find_form("limerick")
    # a 13-syllable line must not be reported as a syllable-count problem
    lines = ["There once was a lady who wore a very fine hat",
             "A hat with a feather on it",
             "She looked so fine",
             "She danced the whole night",
             "And the ladies were all surprised"]
    poem = make_poem(lines, 5)
    plines = gp.parse_prosodic(pros, lines)
    meter = gp.grade_meter(plines, poem.lines, form)
    assert meter[0].diagnostic is not None
    assert meter[0].diagnostic.code == "meter:beats"
    assert "syllables" not in meter[0].diagnostic.message


def test_meter_ambiguous_alternative_pronunciation_and_guessed_word(pros):
    lines = ["The fire burns bright upon the hill", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting by"]
    _, _, meter, _ = run_meter_rhyme(pros, lines)
    first = meter[0]
    d = first.diagnostic
    assert first.verdict == "ambiguous"
    assert d.code == "meter:ambiguous" and d.severity == "warning"
    assert d.message == "syllable count is uncertain"
    assert "alternative pronunciations" in full_text(d) and "fire" in full_text(d)

    lines = ["The blorptastic dragon is here", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting by"]
    _, _, meter, _ = run_meter_rhyme(pros, lines)
    first = meter[0]
    d = first.diagnostic
    assert first.verdict == "ambiguous"
    assert d.code == "meter:ambiguous"
    assert d.message == "pronunciation depends on an estimated word"
    assert "`blorptastic`" in full_text(d)


def test_meter_unparseable_long_line_is_an_error(pros):
    lines = [
        "The extraordinary philanthropic organization enthusiastically celebrates",
        "And watch the morning sky", "The birds are singing all the day",
        "And clouds go drifting by",
    ]
    _, _, meter, _ = run_meter_rhyme(pros, lines)
    first = meter[0]
    d = first.diagnostic
    assert first.verdict == "incorrect"
    assert d.code == "meter:incorrect" and d.severity == "error"
    assert "could not be parsed" in d.message


def test_rhyme_verdicts_with_real_pronunciations(pros):
    cases = [
        (["I walk along the quiet way", "And watch the morning late",
          "The birds are singing all the day", "And clouds go drifting lane"],
         "near-miss", "rhyme:near-miss", "warning", "assonance"),
        (["I walk along the quiet way", "And watch the morning love",
          "The birds are singing all the day", "And clouds go drifting prove"],
         "near-miss", "rhyme:near-miss", "warning", "slant"),
        (["I walk along the quiet way", "And watch the morning sky",
          "The birds are singing all the day", "And clouds go drifting home"],
         "incorrect", "rhyme:incorrect", "error", "does not rhyme with `sky`"),
        (["I walk along the quiet way", "And watch the morning sky",
          "The birds are singing all the day", "And clouds go drifting sky"],
         "near-miss", "rhyme:near-miss", "warning", "same end word"),
        (["I walk along the quiet way", "And watch the morning in",
          "The birds are singing all the day", "And clouds have always been"],
         "ambiguous", "rhyme:ambiguous", "warning", "variants"),
        (["I walk along the quiet way", "And watch the morning zib",
          "The birds are singing all the day", "And clouds go drifting bib"],
         "ambiguous", "rhyme:ambiguous", "warning", "guessed"),
    ]
    for lines, verdict, code, severity, needle in cases:
        _, _, _, rhyme = run_meter_rhyme(pros, lines)
        q = rhyme[0]
        assert q.verdict == verdict, (lines, q)
        d = next(x for x in q.diagnostics if x.code == code)
        assert d.severity == severity
        assert needle in full_text(d), (lines, d)
        assert d.lineno == 4 and d.stanza == 1 and d.stanza_line == 4
        assert len(d.spans) == 2
        primary = next(sp for sp in d.spans if sp.primary)
        secondary = next(sp for sp in d.spans if not sp.primary)
        assert primary.lineno == 4 and secondary.lineno == 2
        assert secondary.label == "first rhyme word"
        assert lines[3][primary.start:primary.end] == lines[3].split()[-1]
        assert lines[1][secondary.start:secondary.end] == lines[1].split()[-1]


def test_rhyme_optional_pair_slant_is_ambiguous_warning(pros):
    lines = ["I walk along the quiet love", "And watch the morning sky",
             "The birds are singing all the prove", "And clouds go drifting by"]
    _, _, _, rhyme = run_meter_rhyme(pros, lines)
    q = rhyme[0]
    assert q.verdict == "ambiguous"
    assert len(q.diagnostics) == 1
    d = q.diagnostics[0]
    assert d.code == "rhyme:ambiguous" and d.severity == "warning"
    assert d.lineno == 3 and d.message == "optional end rhyme may be intended"
    primary = next(sp for sp in d.spans if sp.primary)
    secondary = next(sp for sp in d.spans if not sp.primary)
    assert primary.lineno == 3 and secondary.lineno == 1
    assert "ABAB or ABCB" in d.notes[-1]
    assert any("ABCB" in h and "ABAB" in h for h in d.helps)


def test_rhyme_with_a_guessed_pronunciation_matches_dictionary_spelling(pros):
    # "beseech" is outside Prosodic's dictionary, so its IPA is generated by
    # espeak (tʃ) while "speech" comes from the dictionary (ʧ)
    lines = ["You speak with arrogance and scoff,", "But quit your pompous speech!",
             "By your own lips you are cut off,", "Turn to God and beseech!"]
    _, _, _, rhyme = run_meter_rhyme(pros, lines)
    assert rhyme[0].verdict == "ok"
    assert rhyme[0].diagnostics == []


def test_rhyme_pair_with_a_stress_shifted_reading_is_not_ambiguous(pros):
    lines = ["Job, dost thou claim to be upright?", "But can any man be?",
             "God dwells in heaven bathed in light,", "Is the same said of thee?"]
    _, _, _, rhyme = run_meter_rhyme(pros, lines)
    assert rhyme[0].verdict == "ok"
    assert rhyme[0].diagnostics == []


def test_rhyme_required_pair_must_rhyme(pros):
    lines = ["I walk along the quiet way", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting home"]
    poem = make_poem(lines)
    plines = gp.parse_prosodic(pros, lines)
    rhyme = gp.grade_rhyme(poem, plines, forms.find_form("common-meter"))
    assert rhyme[0].verdict == "incorrect"
    assert any(d.code == "rhyme:incorrect" for d in rhyme[0].diagnostics)


def test_rhyme_advisory_pair_near_rhyme_warns(pros):
    lines = ["I walk along the quiet love", "And watch the morning sky",
             "The birds are singing all the prove", "And clouds go drifting by"]
    poem = make_poem(lines)
    plines = gp.parse_prosodic(pros, lines)
    rhyme = gp.grade_rhyme(poem, plines, forms.find_form("common-meter"))
    assert any(d.code == "rhyme:ambiguous" for d in rhyme[0].diagnostics)


def test_rhyme_advisory_message_names_schemes(pros):
    lines = ["I walk along the quiet love", "And watch the morning sky",
             "The birds are singing all the prove", "And clouds go drifting by"]
    poem = make_poem(lines)
    plines = gp.parse_prosodic(pros, lines)
    rhyme = gp.grade_rhyme(poem, plines, forms.find_form("common-meter"))
    diag = next(d for d in rhyme[0].diagnostics if d.code == "rhyme:ambiguous")
    assert "ABCB" in diag.friendly and "ABAB" in diag.friendly


def test_rhyme_blocks_split_long_stanzas(pros):
    lines = CLEAN_Q + CLEAN_Q2
    poem = make_poem(lines, 8)
    plines = gp.parse_prosodic(pros, lines)
    rhyme = gp.grade_rhyme(poem, plines, forms.find_form("common-meter"))
    assert len(rhyme) == 2      # two 4-line blocks in one 8-line stanza
    assert rhyme[0].verdict == "ok" and rhyme[1].verdict == "ok"


def test_rhyme_skips_stanza_length_not_in_form(pros):
    lines = CLEAN_Q
    poem = make_poem(lines, 4)
    plines = gp.parse_prosodic(pros, lines)
    rhyme = gp.grade_rhyme(poem, plines, forms.find_form("haiku"))
    assert rhyme == []


def test_rhyme_optional_pair_no_rhyme_passes_abcb(pros):
    _, _, _, rhyme = run_meter_rhyme(pros, CLEAN_Q2)
    assert rhyme[0].verdict == "ok" and not rhyme[0].diagnostics


def test_eight_line_block_is_graded_as_two_quatrains(pros):
    _, _, meter, rhyme = run_meter_rhyme(pros, CLEAN_Q + CLEAN_Q2, stanza_size=8)
    assert [m.verdict for m in meter] == ["ok"] * 8
    assert [q.verdict for q in rhyme] == ["ok", "ok"]
    assert rhyme[0].diagnostics == [] and rhyme[1].diagnostics == []

    bad_second = CLEAN_Q + [
        "I walk along the quiet way", "And watch the morning sky",
        "The birds are singing all the day", "And clouds go drifting home",
    ]
    _, _, _, rhyme = run_meter_rhyme(pros, bad_second, stanza_size=8)
    assert [q.verdict for q in rhyme] == ["ok", "incorrect"]
    assert rhyme[1].diagnostics[0].code == "rhyme:incorrect"
    assert rhyme[1].diagnostics[0].lineno == 8 and rhyme[1].diagnostics[0].stanza == 1


def test_prosodic_rime_regressions_street_sweet_way_day(pros):
    texts = ["the street", "the sweet", "the way", "the day", "the hill", "the will"]
    plines = gp.parse_prosodic(pros, texts)
    ends = [gp.ending_of(pl) for pl in plines]
    assert gp.judge_rhyme_pair(ends[0], ends[1], required=True).verdict == "ok"
    assert gp.judge_rhyme_pair(ends[2], ends[3], required=True).verdict == "ok"
    assert gp.judge_rhyme_pair(ends[4], ends[5], required=True).verdict == "ok"


# ───────────────────────────── language ─────────────────────────────


def _language_poem() -> gp.Poem:
    stanzas = [CLEAN_Q, [
        "I walk along the quiet way.",
        "and watch the morning sky",
        "The burds are singing all the day",
        "And clouds go drifting by",
    ], [
        "I walk along the quiet way",
        "And watch the morning sky",
        "Teh birds are singing all the day",
        "And we was going home",
    ], CLEAN_Q3]
    out = []
    lineno = 1
    for bi, st in enumerate(stanzas, start=1):
        lines = []
        for pi, text in enumerate(st, start=1):
            lines.append(gp.PoemLine(lineno, text, bi, pi))
            lineno += 1
        out.append(lines)
    return gp.Poem(Path("poem.txt"), out)


def test_language_findings_line_start_and_classification():
    poem = _language_poem()
    diagnostics = gp.check_language(poem, "en-US", gp.DEFAULT_IGNORE_RULES)
    by_line = {}
    for d in diagnostics:
        by_line.setdefault(d.lineno, []).append(d)

    assert not any(ln in by_line for ln in (1, 2, 3, 4, 13, 14, 15, 16))
    assert [(d.code, d.severity) for d in by_line[6]] == [("grammar", "warning")]
    d6 = by_line[6][0]
    assert "UPPERCASE_SENTENCE_START" in d6.notes
    assert d6.spans[0].start == 0 and d6.spans[0].end == 3
    assert [(d.code, d.severity) for d in by_line[7]] == [("spelling", "error")]
    d7 = by_line[7][0]
    assert "burds" in d7.message and "MORFOLOGIK_RULE_EN_US" in d7.notes
    assert d7.spans[0].label == "misspelled word"
    assert d7.helps and "did you mean" in d7.helps[0]
    assert [(d.code, d.severity) for d in by_line[11]] == [("spelling", "error")]
    assert "Teh" in by_line[11][0].message
    assert [(d.code, d.severity) for d in by_line[12]] == [("grammar", "error")]
    assert "PERS_PRONOUN_AGREEMENT" in by_line[12][0].notes


def test_curated_literary_words_pass_and_misspellings_still_flag():
    lines = [
        "Scrooge, Dalila, Agonistes,",
        "Demodokos and Hephaistos,",
        "Telemachos, Antinoös, Xenios,",
        "Ut-Napishtim, Bildad, Eliphaz,",
        "Zophar, Naamathite, Elihu,",
        "knowest thinkest layeth rebuketh",
        "erst maketh judgement blest",
        "And recieved enscribe Leviathon.",
    ]
    poem = gp.Poem(
        Path("x"), [[gp.PoemLine(i + 1, t, 1, i + 1) for i, t in enumerate(lines)]]
    )
    diagnostics = gp.check_language(poem, "en-US", gp.DEFAULT_IGNORE_RULES)
    spellings = [d.message for d in diagnostics if d.code == "spelling"]
    assert spellings == [
        "possible misspelling of `recieved`",
        "possible misspelling of `enscribe`",
        "possible misspelling of `Leviathon`",
    ]
    assert not any(d.lineno != 8 for d in diagnostics)


def test_reviewed_pronunciations_are_known_words():
    for word in gp.REVIEWED_PRONUNCIATIONS:
        assert gp.is_known_word(word), word
    assert not gp.is_known_word("blorptastic")
    for misspelling in ("recieved", "enscribe", "leviathon"):
        assert misspelling not in gp.DEFAULT_IGNORE_WORDS
        assert misspelling not in gp.REVIEWED_PRONUNCIATIONS
    for elision in ("suff'rings", "send'st", "giv'st", "dissolv'd", "surcharg'd"):
        assert elision not in gp.DEFAULT_IGNORE_WORDS
        assert elision in gp.REVIEWED_PRONUNCIATIONS


def test_language_ignore_rule():
    poem = _language_poem()
    ignore = gp.DEFAULT_IGNORE_RULES | {"MORFOLOGIK_RULE_EN_US"}
    diagnostics = gp.check_language(poem, "en-US", ignore)
    assert not any(d.code == "spelling" for d in diagnostics)
    assert any(d.code == "grammar" and d.severity == "error" for d in diagnostics)


def test_language_elisions_and_ignored_words():
    lines = [
        "Are my suff'rings indeed.",
        "Thou send'st the widow from thy door,",
        "Thou giv'st the needy nothing more,",
        "Bildad, the second, in earnest",
        "Bildad's words are hard to hear",
        "Thou thinkest thyself the wiser?",
        "Leviathon rises from the deep",
        "Recieved's the word he wrote",
        "No comfort I recieved.",
    ]
    poem = gp.Poem(Path("x"), [[gp.PoemLine(i + 1, t, 1, i + 1) for i, t in enumerate(lines)]])
    diagnostics = gp.check_language(poem, "en-US", gp.DEFAULT_IGNORE_RULES)

    elisions = [d for d in diagnostics if d.code == "spelling::elision"]
    assert [(d.lineno, d.message) for d in elisions] == [
        (1, "elided form `suff'rings`"),
        (2, "elided form `send'st`"),
        (3, "elided form `giv'st`"),
    ]
    for d, word in zip(elisions, ["suff'rings", "send'st", "giv'st"]):
        assert d.severity == "warning"
        start, end = d.spans[0].start, d.spans[0].end
        assert lines[d.lineno - 1][start:end] == word
        assert d.spans[0].label == "poetic elision"
        assert "not counted as a spelling error" in d.notes[-1]

    spellings = [(d.lineno, d.message) for d in diagnostics if d.code == "spelling"]
    assert spellings == [
        (7, "possible misspelling of `Leviathon`"),
        (8, "possible misspelling of `Recieved`"),  # possessive does not qualify as elision
        (9, "possible misspelling of `recieved`"),
    ]
    assert not any(d.lineno in (4, 5, 6) for d in diagnostics)

    with_flag = gp.check_language(
        poem, "en-US", gp.DEFAULT_IGNORE_RULES, frozenset({"leviathon"})
    )
    flagged_lines = {d.lineno for d in with_flag if d.code == "spelling"}
    assert flagged_lines == {8, 9}


def test_language_ignore_word_via_cli(tmp_path, capsys):
    poem_path = tmp_path / "poem.txt"
    poem_path.write_text(
        "Leviathon rises from the deep\nAnd all the ships go down\n"
        "The sailors watch and weep\nAnd all the sailors drown\n",
        encoding="utf-8",
    )
    code = gp.main([str(poem_path), "--ignore-word", "Leviathon", "--no-language-tool"])
    assert code == 0
    out = capsys.readouterr().out
    assert "possible misspelling of `Leviathon`" not in out

    code = gp.main([str(poem_path), "--ignore-word", "Leviathon"])
    assert code == 0
    out = capsys.readouterr().out
    assert "possible misspelling of `Leviathon`" not in out
    assert "= spelling: 0 errors" in out


# ───────────────────────────── renderer / summary / CLI ─────────────────────────────


def test_render_rust_style_diagnostic():
    poem = gp.Poem(Path("poem.txt"), [[gp.PoemLine(1, "No comfort I recieved.", 1, 1)]])
    d = gp.Diagnostic(
        "error", "spelling", "possible misspelling of `recieved`",
        spans=(gp.Span(1, 13, 21, "misspelled word"),),
        notes=("stanza 1, line 1", "MORFOLOGIK_RULE_EN_US"),
        helps=("did you mean `received` or `relieved`?",),
        lineno=1, stanza=1, stanza_line=1,
    )
    report = gp.render_report(
        Path("poem.txt"), poem, [d], ["length: FAIL — found 1 4-line stanza"], []
    )
    expected = (
        "error[spelling]: possible misspelling of `recieved`\n"
        "  --> poem.txt:1:14\n"
        "   |\n"
        " 1 | No comfort I recieved.\n"
        "   |              ^^^^^^^^ misspelled word\n"
        "   |\n"
        "   = note: stanza 1, line 1\n"
        "   = note: MORFOLOGIK_RULE_EN_US\n"
        "   = help: did you mean `received` or `relieved`?\n"
        "\n"
        "error: 1 problem found (1 error, 0 warnings)\n"
        "   = file: poem.txt\n"
        "   = length: FAIL — found 1 4-line stanza\n"
    )
    assert report == expected


def test_render_multiline_rhyme_spans_and_whole_line_arrow(pros):
    lines = ["I walk along the quiet way", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting home"]
    poem, _, _, rhyme = run_meter_rhyme(pros, lines)
    diagnostics = rhyme[0].diagnostics
    report = gp.render_report(Path("poem.txt"), poem, diagnostics, ["rhyme: 1 quatrain"], [])
    assert "error[rhyme:incorrect]: required end rhyme does not match\n  --> poem.txt:4\n" in report
    assert " 2 | And watch the morning sky\n" in report
    assert "--- first rhyme word\n" in report
    assert " 4 | And clouds go drifting home\n" in report
    assert "^^^^ does not rhyme with `sky`\n" in report
    assert "= help: lines 2 and 4 must rhyme\n" in report
    assert "= note: stanza 1, line 4\n" in report
    assert report.index(" 2 |") < report.index(" 4 |")


def test_summary_counts_and_report_stream(pros):
    lines = (
        ["I walk along the quiet", "And watch the morning sky",
         "The birds are singing all the day", "And clouds go drifting home"]
        + CLEAN_Q * 2
    )
    poem, _, meter, rhyme = run_meter_rhyme(pros, lines)
    length = gp.grade_length(poem, forms.find_form("common-meter"))
    diagnostics = list(length.diagnostics)
    diagnostics += [m.diagnostic for m in meter if m.diagnostic]
    diagnostics += [d for q in rhyme for d in q.diagnostics]
    summary, detail_lines = gp.build_summary(length, meter, rhyme, [])
    assert summary["form"] == {"name": "common-meter", "title": "Common meter"}
    assert summary["meter"] == {
        "lines": 12, "ok": 11, "ambiguous": 0, "near_miss": 1,
        "incorrect": 0, "stress_warnings": 0,
    }
    assert summary["rhyme"]["groups"] == 3
    assert summary["rhyme"]["incorrect"] == 1 and summary["rhyme"]["ok"] == 2
    assert summary["spelling"] == {"errors": 0, "elision_warnings": 0}
    assert summary["grammar"] == {"errors": 0, "warnings": 0}
    assert detail_lines[0] == "form: common-meter — Common meter"
    assert "meter (common-meter): 12 lines — 11 ok, 1 partial (0 ambiguous, 1 near-miss), 0 complete" in detail_lines
    assert "rhyme: 3 rhyme groups — 2 ok, 0 partial (0 ambiguous, 0 near-miss), 1 complete" in detail_lines

    report = gp.render_report(Path("poem.txt"), poem, diagnostics, detail_lines, ["a note"])
    assert "note: a note" in report
    assert "warning[meter:near-miss]: syllable count is off" in report
    assert "error[rhyme:incorrect]: required end rhyme does not match" in report
    assert "error[length]: found 3 4-line stanzas; expected 22–24" in report
    assert "error: 3 problems found (2 errors, 1 warning)" in report
    assert "   = length: FAIL" in report
    assert "   = spelling: 0 errors" in report
    # Diagnostics are interleaved in file order: poem-wide length first, then line findings.
    assert report.index("error[length]") < report.index("warning[meter:near-miss]")
    assert report.index("warning[meter:near-miss]") < report.index("error[rhyme:incorrect]")


def test_main_without_language_tool_writes_report_and_json(tmp_path, capsys):
    lines = (
        ["I walk along the quiet", "And watch the morning sky",
         "The birds are singing all the day", "And clouds go drifting home"]
        + CLEAN_Q * 21
    )
    poem_path = tmp_path / "poem.txt"
    poem_path.write_text(
        "---\ntitle: Test Poem\nauthor: A Student\n---\n\n" + "\n\n".join(
            "\n".join(lines[i:i + 4]) for i in range(0, len(lines), 4)
        ) + "\n",
        encoding="utf-8",
    )
    report_path = tmp_path / "report.txt"
    json_path = tmp_path / "report.json"
    code = gp.main([
        str(poem_path), "--no-language-tool", "-o", str(report_path),
        "--json", str(json_path),
    ])
    assert code == 0
    out = capsys.readouterr().out
    assert out == report_path.read_text(encoding="utf-8")
    assert "Test Poem — A Student" in out
    assert "warning[meter:near-miss]: syllable count is off" in out
    assert "error[rhyme:incorrect]: required end rhyme does not match" in out
    assert "error: 2 problems found (1 error, 1 warning)" in out
    assert "= form: common-meter — Common meter" in out
    assert "= length: PASS — 22 4-line stanzas" in out
    assert "= spelling: skipped (--no-language-tool)" in out
    assert "= grammar: skipped (--no-language-tool)" in out

    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["title"] == "Test Poem" and data["author"] == "A Student"
    assert data["summary"]["length"]["passed"] is True
    assert data["summary"]["form"] == {"name": "common-meter", "title": "Common meter"}
    assert data["summary"]["meter"]["near_miss"] == 1
    assert data["summary"]["rhyme"]["incorrect"] == 1
    assert data["summary"]["spelling"] == {"skipped": True}
    by_code = {d["code"]: d for d in data["diagnostics"]}
    assert by_code["meter:near-miss"]["severity"] == "warning"
    assert by_code["meter:near-miss"]["stanza"] == 1
    assert by_code["meter:near-miss"]["stanza_line"] == 1
    assert by_code["meter:near-miss"]["spans"][0]["label"] == "7 syllables; expected 8"
    assert by_code["rhyme:incorrect"]["severity"] == "error"
    assert by_code["rhyme:incorrect"]["lineno"] == 9
    assert len(by_code["rhyme:incorrect"]["spans"]) == 2
    assert "findings" not in data


def test_main_form_option_auto_and_override(tmp_path, capsys):
    poem_path = tmp_path / "poem.txt"
    poem_path.write_text(
        "---\ntitle: Ballad Test\nmeter: Ballad meter (think 12/8 time signature)\n---\n\n"
        "I walk along the quiet\n"
        "And watch the morning sky\n"
        "The birds are singing all the day\n"
        "And clouds go drifting by\n",
        encoding="utf-8",
    )
    json_path = tmp_path / "report.json"
    code = gp.main([
        str(poem_path), "--no-language-tool", "--json", str(json_path),
    ])
    assert code == 0
    out = capsys.readouterr().out
    assert "warning[meter:" not in out
    assert "= form: ballad-meter — Ballad meter" in out
    assert "= meter (ballad-meter): 4 lines — 4 ok" in out
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["summary"]["form"]["name"] == "ballad-meter"
    assert data["summary"]["meter"]["near_miss"] == 0
    assert data["summary"]["meter"]["incorrect"] == 0

    code = gp.main([
        str(poem_path), "--no-language-tool", "--form", "common-meter",
        "--json", str(json_path),
    ])
    assert code == 0
    out = capsys.readouterr().out
    assert "= form: common-meter — Common meter" in out
    assert "= meter (common-meter): 4 lines — 3 ok, 1 partial (0 ambiguous, 1 near-miss)" in out
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["summary"]["form"]["name"] == "common-meter"
    assert data["summary"]["meter"]["near_miss"] == 1


def test_cli_form_overrides_frontmatter(tmp_path, capsys):
    poem_path = tmp_path / "poem.txt"
    poem_path.write_text(
        "---\nform: haiku\n---\n\n" + "\n".join(CLEAN_Q) + "\n",
        encoding="utf-8",
    )
    code = gp.main([str(poem_path), "--no-language-tool", "--form", "sonnet"])
    assert code == 0
    out = capsys.readouterr().out
    assert "= form: sonnet — Shakespearean sonnet" in out
    assert "= form: haiku" not in out
    assert "error[length]" in out

    code = gp.main([str(poem_path), "--no-language-tool"])
    assert code == 0
    out = capsys.readouterr().out
    assert "= form: haiku — Haiku" in out


def test_cli_form_accepts_a_path(tmp_path, capsys):
    form_path = tmp_path / "my-form.yaml"
    form_path.write_text(
        "name: mine\ntitle: Mine\nstanza:\n  4: [1, 1]\n", encoding="utf-8"
    )
    poem_path = tmp_path / "poem.txt"
    poem_path.write_text("\n".join(CLEAN_Q) + "\n", encoding="utf-8")
    code = gp.main([
        str(poem_path), "--no-language-tool", "--form", str(form_path),
    ])
    assert code == 0
    out = capsys.readouterr().out
    assert "= form: mine — Mine" in out
    assert "= length: PASS — 1 4-line stanza" in out
    assert "no problems found" in out


def test_unknown_form_cli_is_an_error(tmp_path, capsys):
    poem_path = tmp_path / "poem.txt"
    poem_path.write_text("\n".join(CLEAN_Q) + "\n", encoding="utf-8")
    code = gp.main([str(poem_path), "--form", "no-such-form"])
    assert code == 2
    err = capsys.readouterr().err
    assert "unknown form" in err and "no-such-form" in err


def test_legacy_meter_frontmatter_grades_as_ballad(tmp_path, capsys):
    poem_path = tmp_path / "poem.txt"
    poem_path.write_text(
        "---\nmeter: Ballad meter (think 12/8 time signature)\n---\n\n"
        "I walk along the quiet\n"
        "And watch the morning sky\n"
        "The birds are singing all the day\n"
        "And clouds go drifting by\n",
        encoding="utf-8",
    )
    code = gp.main([str(poem_path), "--no-language-tool"])
    assert code == 0
    out = capsys.readouterr().out
    assert "= form: ballad-meter — Ballad meter" in out
    assert "= meter (ballad-meter): 4 lines — 4 ok" in out


def test_main_with_language_tool_and_invalid_frontmatter(tmp_path, capsys):
    poem_path = tmp_path / "poem.txt"
    poem_path.write_text(
        "---\ntitle: [broken\n---\n\n" + "\n\n".join(
            "\n".join(CLEAN_Q3) for _ in range(22)
        ) + "\n",
        encoding="utf-8",
    )
    json_path = tmp_path / "report.json"
    code = gp.main([str(poem_path), "--json", str(json_path)])
    assert code == 0
    out = capsys.readouterr().out
    assert "note: Frontmatter is not valid YAML" in out
    assert "no problems found" in out
    assert "= length: PASS — 22 4-line stanzas" in out
    assert "= spelling: 0 errors" in out
    assert "= grammar: 0 errors, 0 warnings" in out
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["summary"]["length"]["passed"] is True
    assert data["summary"]["spelling"] == {"errors": 0, "elision_warnings": 0}
    assert data["summary"]["grammar"] == {"errors": 0, "warnings": 0}
    assert data["diagnostics"] == []


def test_list_forms_flag_lists_templates(capsys):
    code = gp.main(["--list-forms"])
    assert code == 0
    out = capsys.readouterr().out
    for name in (
        "common-meter", "ballad-meter", "sonnet", "haiku", "limerick", "couplet",
    ):
        assert name in out


def test_default_form_reproduces_current_assignment(tmp_path, capsys):
    # 23 four-line stanzas of the clean fixture -> no findings, exactly as before
    poem_path = tmp_path / "poem.txt"
    poem_path.write_text(
        "---\ntitle: Test Poem\n---\n\n"
        + "\n\n".join("\n".join(CLEAN_Q) for _ in range(23)) + "\n",
        encoding="utf-8")
    code = gp.main([str(poem_path), "--no-language-tool"])
    assert code == 0
    out = capsys.readouterr().out
    assert "no problems found" in out
    assert "= form: common-meter — Common meter" in out
    assert "= meter (common-meter): 92 lines — 92 ok" in out
    assert "= rhyme: 23 rhyme groups" in out


def test_meter_beat_note_kept_when_syllable_finding_fires(pros, tmp_path):
    form_path = tmp_path / "both.yaml"
    form_path.write_text(
        "name: both\ntitle: Both\nstanza:\n  4: [1, 1]\n"
        "meter:\n  syllables: [8, 6, 8, 6]\n  tolerance: 0\n"
        "  beats: [4, 3, 4, 3]\n  beat_tolerance: 0\n"
        'rhyme:\n  schemes: ["ABAB", "ABCB"]\n',
        encoding="utf-8",
    )
    form = forms.find_form(str(form_path))
    lines = ["I walk along the quiet", "And watch the morning sky",
             "The birds are singing all the day", "And clouds go drifting by"]
    poem = make_poem(lines)
    plines = gp.parse_prosodic(pros, lines)
    meter = gp.grade_meter(plines, poem.lines, form)
    first = meter[0]
    assert first.diagnostic is not None
    assert first.diagnostic.code == "meter:incorrect"
    assert "strong beats" in " ".join(first.diagnostic.notes)
    # a clean syllable line with the wrong beat count reports the beat warning
    third = meter[2]
    assert third.diagnostic is not None and third.diagnostic.code == "meter:beats"


def test_meter_unparseable_line_in_beat_form_has_no_syllable_target(pros):
    form = forms.find_form("limerick")
    lines = [
        "The extraordinary philanthropic organization enthusiastically celebrates",
        "A hat with a feather on it",
        "She looked so fine",
        "She danced the whole night",
        "And the ladies were all surprised",
    ]
    poem = make_poem(lines, 5)
    plines = gp.parse_prosodic(pros, lines)
    meter = gp.grade_meter(plines, poem.lines, form)
    d = meter[0].diagnostic
    assert d is not None and d.code == "meter:incorrect"
    assert "expected None" not in " ".join(d.notes)


def test_review_without_sheet_is_an_error(tmp_path, capsys):
    poem_path = tmp_path / "poem.txt"
    poem_path.write_text("\n".join(CLEAN_Q) + "\n", encoding="utf-8")
    code = gp.main([str(poem_path), "--no-language-tool", "--review"])
    assert code == 2
    err = capsys.readouterr().err
    assert "--review requires --sheet" in err


def test_review_needs_an_interactive_terminal(tmp_path, capsys):
    poem_path = tmp_path / "poem.txt"
    poem_path.write_text("I walk along the quiet\n" + "\n".join(CLEAN_Q[1:]) + "\n",
                         encoding="utf-8")
    pdf_path = tmp_path / "sheet.pdf"
    code = gp.main(
        [str(poem_path), "--no-language-tool", "--sheet", str(pdf_path), "--review"]
    )
    assert code == 2
    err = capsys.readouterr().err
    assert "interactive terminal" in err
    assert not pdf_path.exists()


def test_review_writes_sheet_with_selected_findings(tmp_path, capsys, monkeypatch):
    import review
    import sys

    poem_path = tmp_path / "poem.txt"
    poem_path.write_text(
        "I walk along the quiet\n" + "\n".join(CLEAN_Q[1:]) + "\n", encoding="utf-8"
    )
    pdf_path = tmp_path / "sheet.pdf"
    seen = {}

    def fake_review(items):
        seen["items"] = items
        return {items[0].key}

    monkeypatch.setattr(review, "run_review", fake_review)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    code = gp.main(
        [str(poem_path), "--no-language-tool", "--sheet", str(pdf_path), "--review"]
    )
    assert code == 0
    assert pdf_path.read_bytes().startswith(b"%PDF")
    assert [i.label for i in seen["items"]] == ["Length", "Meter"]
    capsys.readouterr()


def test_review_cancel_writes_no_sheet(tmp_path, capsys, monkeypatch):
    import review
    import sys

    poem_path = tmp_path / "poem.txt"
    poem_path.write_text(
        "I walk along the quiet\n" + "\n".join(CLEAN_Q[1:]) + "\n", encoding="utf-8"
    )
    pdf_path = tmp_path / "sheet.pdf"
    monkeypatch.setattr(review, "run_review", lambda items: None)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    code = gp.main(
        [str(poem_path), "--no-language-tool", "--sheet", str(pdf_path), "--review"]
    )
    assert code == 0
    assert not pdf_path.exists()
    capsys.readouterr()
