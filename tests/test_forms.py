from __future__ import annotations

from pathlib import Path

import pytest

import forms as gp_forms

YAML = """\
name: sample
title: Sample form
description: A sample for the tests.
stanza:
  4: [22, 24]
  8: [11, 12]
meter:
  syllables: [8, 6]
  slack: 0
  tolerance: 2
  iambic: true
rhyme:
  schemes: ["ABAB", "ABCB"]
"""


def _write(tmp_path: Path, text: str, name: str = "f.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_form_loads_yaml_fields(tmp_path):
    form = gp_forms.load_form(_write(tmp_path, YAML))
    assert form.name == "sample"
    assert form.title == "Sample form"
    assert form.description == "A sample for the tests."
    assert form.stanza_counts == ((4, 22, 24), (8, 11, 12))
    assert form.syllables == (8, 6)
    assert form.slack == 0 and form.tolerance == 2
    assert form.iambic is True
    assert form.advice == "sample form uses iambs: da-DUM."
    assert form.rhyme_schemes == ("ABAB", "ABCB")
    assert form.rhyme_block_size == 4


def test_form_rejects_unknown_top_level_key(tmp_path):
    path = _write(tmp_path, YAML.replace("meter:", "mter:"))
    with pytest.raises(gp_forms.FormError) as exc:
        gp_forms.load_form(path)
    assert "mter" in str(exc.value)


def test_form_rejects_unknown_section_key(tmp_path):
    path = _write(tmp_path, YAML.replace("slack: 0", "slak: 0"))
    with pytest.raises(gp_forms.FormError) as exc:
        gp_forms.load_form(path)
    assert "slak" in str(exc.value)


def test_form_rejects_bad_syllable_target(tmp_path):
    path = _write(tmp_path, YAML.replace("syllables: [8, 6]", 'syllables: ["eight"]'))
    with pytest.raises(gp_forms.FormError) as exc:
        gp_forms.load_form(path)
    assert "syllables" in str(exc.value)


def test_form_rejects_rhyme_schemes_of_different_lengths(tmp_path):
    path = _write(tmp_path, YAML.replace('schemes: ["ABAB", "ABCB"]', 'schemes: ["ABAB", "ABC"]'))
    with pytest.raises(gp_forms.FormError) as exc:
        gp_forms.load_form(path)
    assert "schemes" in str(exc.value)


def test_form_rejects_invalid_yaml(tmp_path):
    with pytest.raises(gp_forms.FormError):
        gp_forms.load_form(_write(tmp_path, "name: [unclosed\n"))


def test_form_syllable_target_cycles(tmp_path):
    form = gp_forms.load_form(_write(tmp_path, YAML))
    assert [form.syllable_target(i) for i in range(1, 7)] == [8, 6, 8, 6, 8, 6]
    assert form.beat_target(1) is None


def test_form_stanza_count_range(tmp_path):
    form = gp_forms.load_form(_write(tmp_path, YAML))
    assert form.stanza_count_range(4) == (22, 24)
    assert form.stanza_count_range(8) == (11, 12)
    assert form.stanza_count_range(3) is None


def test_form_short_line_ok(tmp_path):
    text = YAML.replace("  iambic: true\n", "  iambic: true\n  short_line:\n    every: 4\n    syllables: [4, 5]\n")
    form = gp_forms.load_form(_write(tmp_path, text))
    assert form.short_line_ok(4, [4]) is True
    assert form.short_line_ok(4, [5]) is True
    assert form.short_line_ok(4, [8]) is False
    assert form.short_line_ok(3, [4]) is False
    plain = gp_forms.load_form(_write(tmp_path, YAML, "plain.yaml"))
    assert plain.short_line_ok(4, [4]) is False


def test_form_overrides_merge_section_keys():
    raw = {"meter": {"syllables": [8, 6], "slack": 0, "tolerance": 2, "iambic": True}}
    merged = gp_forms.merge_overrides(raw, {"meter": {"tolerance": 1}})
    assert merged["meter"] == {"syllables": [8, 6], "slack": 0, "tolerance": 1, "iambic": True}
    unchanged = gp_forms.merge_overrides(raw, {})
    assert unchanged == raw


def test_form_load_form_applies_overrides(tmp_path):
    form = gp_forms.load_form(_write(tmp_path, YAML), {"meter": {"tolerance": 1}})
    assert form.tolerance == 1
    assert form.syllables == (8, 6)
    assert form.slack == 0


def test_form_find_form_by_path(tmp_path):
    path = _write(tmp_path, YAML, "custom.yaml")
    form = gp_forms.find_form(str(path))
    assert form.name == "sample"


def test_form_find_form_missing_lists_templates():
    with pytest.raises(gp_forms.FormError) as exc:
        gp_forms.find_form("no-such-form")
    assert "no-such-form" in str(exc.value)


def test_stanza_requirement_text(tmp_path):
    form = gp_forms.load_form(_write(tmp_path, YAML))
    assert gp_forms.stanza_requirement_text(form) == (
        "22–24 four-line stanzas or 11–12 eight-line stanzas"
    )
    assert gp_forms.stanza_requirement_text(form, digits=True) == (
        "22–24 4-line stanzas or 11–12 8-line stanzas"
    )


BUILTIN = ["common-meter", "ballad-meter", "sonnet", "haiku", "limerick", "couplet"]


@pytest.mark.parametrize("name", BUILTIN)
def test_builtin_form_loads(name):
    form = gp_forms.find_form(name)
    assert form.name == name
    assert form.title
    assert form.stanza_counts


def test_legacy_meter_frontmatter_maps_to_ballad_form():
    assert gp_forms.resolve_form(
        None, None, "Ballad meter (think 12/8 time signature)"
    ).name == "ballad-meter"
    assert gp_forms.resolve_form(None, None, "Common Meter").name == "common-meter"
    assert gp_forms.resolve_form(None, None, None).name == "common-meter"
    assert gp_forms.resolve_form("sonnet", "haiku", "Ballad meter").name == "sonnet"
    assert gp_forms.resolve_form(None, "haiku", "Ballad meter").name == "haiku"


def test_rhyme_scheme_pairs_required_and_advisory():
    assert gp_forms.rhyme_scheme_pairs(("ABAB", "ABCB")) == (
        ((0, 2), "advisory"), ((1, 3), "required"),
    )
    assert gp_forms.rhyme_scheme_pairs(("AABBA",)) == (
        ((0, 1), "required"), ((0, 4), "required"), ((2, 3), "required"),
    )
    assert gp_forms.rhyme_scheme_pairs(("AA",)) == (((0, 1), "required"),)
    assert gp_forms.rhyme_scheme_pairs(()) == ()


def test_advisory_scheme_names():
    assert gp_forms.advisory_scheme_names(("ABAB", "ABCB"), 0, 2) == ("ABCB", "ABAB")
    assert gp_forms.advisory_scheme_names(("ABAB", "ABCB"), 1, 3) == ("", "ABAB")


def test_form_rejects_stanza_length_that_does_not_fit_rhyme_block(tmp_path):
    text = 'name: bad\nstanza:\n  4: [1, 1]\nrhyme:\n  schemes: ["AABBA"]\n'
    path = _write(tmp_path, text)
    with pytest.raises(gp_forms.FormError) as exc:
        gp_forms.load_form(path)
    assert "stanza" in str(exc.value) and "schemes" in str(exc.value)


def test_form_rejects_non_bool_iambic(tmp_path):
    path = _write(tmp_path, YAML.replace("iambic: true", 'iambic: "false"'))
    with pytest.raises(gp_forms.FormError) as exc:
        gp_forms.load_form(path)
    assert "iambic" in str(exc.value)


def test_form_rejects_non_list_schemes(tmp_path):
    path = _write(
        tmp_path, YAML.replace('schemes: ["ABAB", "ABCB"]', "schemes: false")
    )
    with pytest.raises(gp_forms.FormError) as exc:
        gp_forms.load_form(path)
    assert "schemes" in str(exc.value)


@pytest.mark.parametrize("field", ["name", "title", "description"])
def test_form_rejects_non_string_text_fields(tmp_path, field):
    lines = [ln for ln in YAML.splitlines() if not ln.startswith(f"{field}:")]
    lines.append(f"{field}: [a, b]")
    path = _write(tmp_path, "\n".join(lines) + "\n")
    with pytest.raises(gp_forms.FormError) as exc:
        gp_forms.load_form(path)
    assert field in str(exc.value)
