from __future__ import annotations

import asyncio
from pathlib import Path

import grade_poem as gp
import review
import sheet


def _poem() -> gp.Poem:
    return gp.Poem(Path("poem.txt"), [[
        gp.PoemLine(1, "Line one", 1, 1),
        gp.PoemLine(2, "Line two", 1, 2),
    ]])


def _diags() -> list[gp.Diagnostic]:
    return [
        gp.Diagnostic(
            "error", "length", "wrong shape", friendly="Wrong shape.", lineno=0
        ),
        gp.Diagnostic(
            "warning", "meter:near-miss", "7 syllables",
            friendly="This line has 7 syllables; the meter wants 8 here.", lineno=1,
        ),
        gp.Diagnostic(
            "warning", "spelling", "possible misspelling",
            friendly="Possible misspelling: “recieved”.", lineno=2,
        ),
        gp.Diagnostic(
            "error", "grammar", "grammar issue", friendly="Check this sentence.",
            lineno=2,
        ),
    ]


# ───────────────────────────── items ─────────────────────────────


def test_build_items_matches_sheet_wording_and_locations():
    items = review.build_items(_diags(), _poem())
    assert len(items) == 4
    assert [i.label for i in items] == ["Length", "Meter", "Spelling", "Grammar"]
    assert [i.location for i in items] == [
        "Whole poem", "Stanza 1, line 1", "Stanza 1, line 2", "Stanza 1, line 2",
    ]
    assert [i.severity for i in items] == [
        "error", "warning", "warning", "error",
    ]
    assert items[1].text == (
        "This line has 7 syllables; the meter wants 8 here."
    )
    anns = sheet.collect_annotations(_diags())
    assert [i.text for i in items] == [a.text for a in anns]


def test_identical_warnings_on_different_lines_get_different_keys():
    diags = [
        gp.Diagnostic("warning", "meter:near-miss", "x", friendly="Short line.", lineno=1),
        gp.Diagnostic("warning", "meter:near-miss", "x", friendly="Short line.", lineno=2),
    ]
    items = review.build_items(diags, _poem())
    assert items[0].key != items[1].key
    state = review.ReviewState(items)
    state.toggle(0)
    assert [i.key for i in state.kept_items] == [items[1].key]


# ───────────────────────────── state ─────────────────────────────


def test_state_toggle_and_movement():
    state = review.ReviewState(review.build_items(_diags(), _poem()))
    assert len(state.kept) == 4
    state.toggle()
    assert len(state.kept) == 3
    assert len(state.kept_items) == 3
    state.toggle()
    assert len(state.kept) == 4

    state.move(-5)
    assert state.cursor == 0
    state.move(2)
    assert state.cursor == 2
    state.move(99)
    assert state.cursor == 3
    state.move_to(1)
    assert state.cursor == 1
    state.move_to(99)
    assert state.cursor == 3


def test_state_keep_presets():
    state = review.ReviewState(review.build_items(_diags(), _poem()))
    state.keep_errors()
    assert [i.label for i in state.kept_items] == ["Length", "Grammar"]
    state.keep_warnings()
    assert [i.label for i in state.kept_items] == ["Meter", "Spelling"]
    state.keep_none()
    assert state.kept == set()
    assert state.kept_items == []
    state.keep_all()
    assert len(state.kept) == 4


def test_state_handles_empty_items():
    state = review.ReviewState([])
    state.toggle()
    state.move(1)
    assert state.cursor == 0
    assert state.kept == set()


def test_filter_diagnostics_keeps_only_selected():
    diags = _diags()
    items = review.build_items(diags, _poem())
    kept = {items[1].key, items[3].key}
    kept_diags = review.filter_diagnostics(diags, kept)
    assert [d.code for d in kept_diags] == ["meter:near-miss", "grammar"]


# ───────────────────────────── Textual app ─────────────────────────────


def _press(keys: list[str]) -> set[tuple] | None:
    items = review.build_items(_diags(), _poem())
    app = review.ReviewApp(items)

    async def go():
        async with app.run_test() as pilot:
            await pilot.pause()
            for key in keys:
                await pilot.press(key)
                await pilot.pause()
        return app.return_value

    return asyncio.run(go())


def test_app_confirms_with_all_findings():
    items = review.build_items(_diags(), _poem())
    assert _press(["s"]) == {i.key for i in items}


def test_app_space_toggles_current_row():
    items = review.build_items(_diags(), _poem())
    result = _press(["space", "s"])
    assert result == {i.key for i in items[1:]}


def test_app_arrow_and_jk_move_cursor():
    items = review.build_items(_diags(), _poem())
    result = _press(["j", "space", "k", "k", "space", "s"])
    assert result == {i.key for i in items[2:]}


def test_app_presets_and_cancel():
    items = review.build_items(_diags(), _poem())
    assert _press(["n", "s"]) == set()
    assert _press(["e", "s"]) == {items[0].key, items[3].key}
    assert _press(["w", "s"]) == {items[1].key, items[2].key}
    assert _press(["q"]) is None
    assert _press(["escape"]) is None
