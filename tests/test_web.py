from __future__ import annotations

import contextlib
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn

import forms
import grade_poem as gp
import poem_web
import sheet

POEM = """---
title: Test Poem
author: A Student
form: common-meter
---

I walk along the quiet way
And watch the morning sky
No comfort I recieved
The heavens gate stands wide
"""

SPECS = [
    (2, "TEST_GRAMMAR", "GRAMMAR", "And", "Test grammar note.", ("But",)),
    (3, "MORFOLOGIK_RULE_EN_US", "TYPOS", "recieved",
     "Possible spelling mistake found.", ("received",)),
    (1, "EN_COMPOUNDS", "STYLE", "quiet", "Compound note.", ()),
]


def build_collection(poem: gp.Poem, specs) -> gp.LanguageCollection:
    _text, spans = gp.join_for_language(poem)
    by_no = {sp.line.lineno: sp for sp in spans}
    pass1 = {}
    for lineno, rule, category, needle, message, replacements in specs:
        sp = by_no[poem.lines[lineno - 1].lineno]
        off = sp.line.text.index(needle)
        length = len(needle)
        match = SimpleNamespace(
            rule_id=rule, category=category, message=message,
            replacements=list(replacements),
        )
        raw = gp.RawMatch(match, sp, off, length, False)
        pass1[(lineno, rule, off, length)] = raw
    return gp.LanguageCollection(pass1, dict(pass1))


def _make_fake_collect(holder):
    def fake_collect(poem, lang="en-US"):
        holder["calls"] += 1
        return build_collection(poem, holder["specs"])
    return fake_collect


@contextlib.contextmanager
def serve(root: Path):
    app = poem_web.create_app(root)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    port = sock.getsockname()[1]
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    assert server.started, "uvicorn did not start"
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


def http(method: str, url: str, data=None):
    body = None
    req = urllib.request.Request(url, method=method)
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, data=body, timeout=60) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def get_state(base: str, filename: str = "student.md") -> dict:
    status, _, body = http("GET", base + "/api/poem/" + filename)
    assert status == 200, (status, body[:300])
    return json.loads(body)


def put_settings_raw(base: str, settings: dict, filename: str = "student.md"):
    return http("PUT", base + "/api/poem/" + filename + "/settings", settings)


def put_settings(base: str, settings: dict, filename: str = "student.md") -> dict:
    status, _, body = put_settings_raw(base, settings, filename)
    assert status == 200, (status, body[:500])
    return json.loads(body)


@pytest.fixture
def fake_language(monkeypatch):
    holder = {"specs": list(SPECS), "calls": 0}
    monkeypatch.setattr(gp, "collect_language", _make_fake_collect(holder))
    return holder


@pytest.fixture
def web(tmp_path, fake_language):
    root = tmp_path / "poems"
    root.mkdir()
    poem = root / "student.md"
    poem.write_text(POEM, encoding="utf-8")
    with serve(root) as base:
        yield base, root, poem


# ───────────────────────────── sidecar unit ─────────────────────────────


def test_sidecar_round_trip_and_atomic_write(tmp_path):
    path = tmp_path / "poem.grader.json"
    settings, error = poem_web.load_sidecar(path)
    assert error is None
    assert settings.to_doc() == {"version": 1}
    assert settings.checks == {key: True for key in poem_web.CHECK_KEYS}

    s = poem_web.Settings(
        form="ballad-meter",
        overrides={"meter": {"tolerance": 1}},
        checks={
            "length": True, "meter": True, "rhyme": True,
            "spelling": True, "grammar": False,
        },
        ignored_rules=["EN_COMPOUNDS"],
        enabled_rules=["COMMA_PARENTHESIS_WHITESPACE"],
        ignored_words=["leviathon"],
        removed=["abc123"],
    )
    poem_web.write_sidecar(path, s)
    assert [p.name for p in tmp_path.iterdir()] == ["poem.grader.json"]
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc == {
        "version": 1,
        "form": "ballad-meter",
        "overrides": {"meter": {"tolerance": 1}},
        "checks": {
            "length": True, "meter": True, "rhyme": True,
            "spelling": True, "grammar": False,
        },
        "ignored_rules": ["EN_COMPOUNDS"],
        "enabled_rules": ["COMMA_PARENTHESIS_WHITESPACE"],
        "ignored_words": ["leviathon"],
        "removed": ["abc123"],
    }
    loaded, error = poem_web.load_sidecar(path)
    assert error is None
    assert loaded.to_doc() == doc

    normalized = poem_web._parse_settings({
        "version": 1,
        "ignored_words": ["Blest", "blest", " ", "Recieved"],
        "checks": {"meter": False},
    })
    # default ignored words are never stored; extras are kept normalized
    assert normalized.ignored_words == ["recieved"]
    assert normalized.checks["meter"] is False
    assert normalized.checks["length"] is True


@pytest.mark.parametrize("doc", [
    "not json",
    "[1, 2]",
    json.dumps({"version": 2}),
    json.dumps({"checks": {"length": True}}),
    json.dumps({"version": 1, "checks": {"length": "yes"}}),
    json.dumps({"version": 1, "checks": {"bogus": True}}),
    json.dumps({"version": 1, "ignored_words": "blest"}),
    json.dumps({"version": 1, "overrides": []}),
    json.dumps({"version": 1, "extra": 1}),
])
def test_load_sidecar_rejects_malformed(tmp_path, doc):
    path = tmp_path / "x.grader.json"
    path.write_text(doc, encoding="utf-8")
    settings, error = poem_web.load_sidecar(path)
    assert error and str(path) in error
    assert settings.to_doc() == {"version": 1}


def test_form_precedence_and_frontmatter_override_merge(tmp_path):
    p1 = tmp_path / "a.md"
    p1.write_text("---\nform: haiku\nmeter: Ballad meter\n---\n\nOne\n", encoding="utf-8")
    p2 = tmp_path / "b.md"
    p2.write_text(
        "---\nmeter: Ballad meter (think 12/8 time signature)\n---\n\nOne\n",
        encoding="utf-8",
    )
    p3 = tmp_path / "c.md"
    p3.write_text("One\n", encoding="utf-8")
    assert poem_web._inherited_form(gp.read_poem(p1)) == ("haiku", "frontmatter")
    assert poem_web._inherited_form(gp.read_poem(p2)) == ("ballad-meter", "legacy")
    assert poem_web._inherited_form(gp.read_poem(p3)) == ("common-meter", "default")

    p4 = tmp_path / "d.md"
    p4.write_text(
        "---\nform: common-meter\noverrides:\n  meter:\n    tolerance: 1\n"
        "    slack: 1\n---\n\nOne\n",
        encoding="utf-8",
    )
    poem = gp.read_poem(p4)
    settings = poem_web.Settings(overrides={"meter": {"tolerance": 0}})
    merged = forms.merge_overrides(poem.overrides, settings.overrides)
    assert merged["meter"]["tolerance"] == 0 and merged["meter"]["slack"] == 1
    sources = poem_web._override_sources(poem, settings)
    assert sources["meter"]["tolerance"] == "sidecar"
    assert sources["meter"]["slack"] == "frontmatter"
    nested = poem_web._override_sources(
        poem, poem_web.Settings(overrides={"meter": {"short_line": {"every": 4}}})
    )
    assert nested["meter"]["short_line"]["every"] == "sidecar"
    poem_web._validate_settings_for_poem(poem, settings)
    with pytest.raises(forms.FormError):
        poem_web._validate_settings_for_poem(
            poem, poem_web.Settings(form="/etc/passwd.yaml")
        )

    custom = tmp_path / "custom.yaml"
    custom.write_text(
        "name: custom\ntitle: Custom\nstanza:\n  1: [1, 5]\n", encoding="utf-8"
    )
    p5 = tmp_path / "e.md"
    p5.write_text(f"---\nform: {custom}\n---\n\nOne\n", encoding="utf-8")
    poem5 = gp.read_poem(p5)
    poem_web._validate_settings_for_poem(
        poem5, poem_web.Settings(form=str(custom))
    )
    assert forms.find_form(poem5.form).name == "custom"


def test_finding_id_stable_and_distinct():
    a = gp.Diagnostic(
        "error", "spelling", "possible misspelling", friendly="Possible.", lineno=1
    )
    b = gp.Diagnostic(
        "error", "spelling", "possible misspelling", friendly="Possible.", lineno=1
    )
    c = gp.Diagnostic(
        "error", "spelling", "possible misspelling", friendly="Possible.", lineno=2
    )
    d = gp.Diagnostic(
        "error", "spelling", "possible misspelling", friendly="Possible.",
        lineno=1, spans=(gp.Span(1, 0, 3, "x"),),
    )
    assert sheet.finding_id(a) == sheet.finding_id(b)
    assert sheet.finding_id(a) != sheet.finding_id(c)
    assert sheet.finding_id(a) != sheet.finding_id(d)
    assert len(sheet.finding_id(a)) == 64


def test_language_split_derive_filter_and_ignore_words():
    lines = [
        "I walk along the quiet way",
        "And watch the morning sky",
        "No comfort I recieved",
        "The heavens gate stands wide",
    ]
    poem = gp.Poem(
        Path("poem.md"),
        [[gp.PoemLine(i + 1, t, 1, i + 1) for i, t in enumerate(lines)]],
    )
    collection = build_collection(poem, list(SPECS))
    candidates = gp.derive_language_candidates(poem, collection)
    rules = [c.rule for c in candidates]
    for rule in ("MORFOLOGIK_RULE_EN_US", "TEST_GRAMMAR",
                 "POSSESSIVE_APOSTROPHE", "EN_COMPOUNDS"):
        assert rule in rules
    assert all(c.family in ("spelling", "grammar") for c in candidates)

    all_diags = gp.filter_language_candidates(candidates, frozenset())
    assert len(all_diags) == len(candidates)
    assert {d.code for d in all_diags} == {"spelling", "grammar"}

    default_diags = gp.filter_language_candidates(
        candidates, gp.DEFAULT_IGNORE_RULES
    )
    assert len(default_diags) == len(candidates) - 1

    no_spelling = gp.filter_language_candidates(
        candidates, gp.DEFAULT_IGNORE_RULES, spelling=False
    )
    assert all(d.code == "grammar" for d in no_spelling)
    no_grammar = gp.filter_language_candidates(
        candidates, gp.DEFAULT_IGNORE_RULES, grammar=False
    )
    assert all(d.code in ("spelling", "spelling::elision") for d in no_grammar)

    reenabled = gp.filter_language_candidates(
        candidates, gp.DEFAULT_IGNORE_RULES - {"EN_COMPOUNDS"}
    )
    assert len(reenabled) == len(candidates)

    ignored = gp.derive_language_candidates(
        poem, collection, frozenset({"recieved"})
    )
    assert not any(c.rule == "MORFOLOGIK_RULE_EN_US" for c in ignored)


# ───────────────────────────── HTTP API ─────────────────────────────


def test_pages_list_static_and_empty_root(web, tmp_path):
    base, root, _poem = web
    status, _, body = http("GET", base + "/")
    assert status == 200
    text = body.decode()
    assert "student.md" in text and "Test Poem" in text and "A Student" in text
    assert "/poem/student.md" in text
    (root / "student.grader.json").write_text('{"version": 1}', encoding="utf-8")
    status, _, body = http("GET", base + "/")
    assert "student.grader.json" not in body.decode()
    status, _, body = http("GET", base + "/poem/student.md")
    assert status == 200 and "app.js" in body.decode()
    status, headers, _ = http("GET", base + "/static/app.js")
    assert status == 200 and "javascript" in headers.get("content-type", "")
    status, headers, _ = http("GET", base + "/static/app.css")
    assert status == 200 and "text/css" in headers.get("content-type", "")
    empty = tmp_path / "empty"
    empty.mkdir()
    with serve(empty) as base2:
        status, _, body = http("GET", base2 + "/")
        assert status == 200 and "No poems found." in body.decode()


def test_state_payload_loads_poem_scansion_findings_rules_and_summary(web, fake_language):
    base, _root, _poem = web
    state = get_state(base)
    assert state["title"] == "Test Poem" and state["author"] == "A Student"
    assert state["form"]["name"] == "common-meter"
    assert state["form"]["source"] == "frontmatter"
    assert {t["name"] for t in state["templates"]} >= {
        "common-meter", "haiku", "sonnet",
    }
    lines = [ln for st in state["poem"]["stanzas"] for ln in st["lines"]]
    assert len(lines) == 4
    assert lines[2]["text"] == "No comfort I recieved"
    assert state["language"]["status"] == "ok", state["language"]
    assert any(p["style"] == "stress" for ln in lines for p in ln["pieces"])
    assert any(p["style"] == "bar" for ln in lines for p in ln["pieces"])
    assert any(ann["label"] == "Spelling" for ann in lines[2]["annotations"])

    diags = state["diagnostics"]
    spelling = next(d for d in diags if d["code"] == "spelling")
    assert spelling["rule"] == "MORFOLOGIK_RULE_EN_US"
    assert spelling["included"] is True and spelling["label"] == "Spelling"
    assert len(spelling["id"]) == 64
    assert spelling["source"][0]["spans"] == [[13, 21]]
    assert "recieved" in spelling["text"]
    possessive = [d for d in diags if d["rule"] == "POSSESSIVE_APOSTROPHE"]
    assert len(possessive) == 1
    assert possessive[0]["code"] == "grammar" and possessive[0]["included"] is True
    grammar = next(d for d in diags if d["rule"] == "TEST_GRAMMAR")
    assert grammar["code"] == "grammar" and grammar["severity"] == "error"

    rules = {r["rule"]: r for r in state["rules"]}
    for rule in ("MORFOLOGIK_RULE_EN_US", "TEST_GRAMMAR",
                 "POSSESSIVE_APOSTROPHE", "EN_COMPOUNDS"):
        assert rule in rules
    assert rules["MORFOLOGIK_RULE_EN_US"]["count"] == 1
    assert rules["EN_COMPOUNDS"]["default_ignored"] is True
    assert rules["EN_COMPOUNDS"]["ignored"] is True
    assert not any(d["rule"] == "EN_COMPOUNDS" for d in diags)

    rows = {r["label"]: r["text"] for r in state["summary"]}
    assert set(rows) == {"Stanzas", "Meter", "Rhyme", "Spelling", "Grammar"}
    assert rows["Spelling"] == "1 possible misspelling."
    assert state["language"]["status"] == "ok"
    assert state["settings"]["checks"] == {
        key: True for key in ("length", "meter", "rhyme", "spelling", "grammar")
    }
    assert "blest" in state["words"]["default"]
    assert state["words"]["extra"] == []
    assert fake_language["calls"] == 1


def test_rule_and_finding_toggles_use_cache(web, fake_language):
    base, _root, _poem = web
    state = get_state(base)
    length_id = next(d["id"] for d in state["diagnostics"] if d["code"] == "length")

    settings = dict(state["settings"])
    settings["ignored_rules"] = ["MORFOLOGIK_RULE_EN_US"]
    state = put_settings(base, settings)
    assert not any(d["rule"] == "MORFOLOGIK_RULE_EN_US" for d in state["diagnostics"])
    rule = {r["rule"]: r for r in state["rules"]}["MORFOLOGIK_RULE_EN_US"]
    assert rule["ignored"] is True
    assert fake_language["calls"] == 1
    assert {r["label"]: r["text"] for r in state["summary"]}["Spelling"] == (
        "No misspellings found."
    )

    settings = dict(state["settings"])
    settings["ignored_rules"] = []
    settings["enabled_rules"] = ["EN_COMPOUNDS"]
    state = put_settings(base, settings)
    assert len([d for d in state["diagnostics"] if d["rule"] == "EN_COMPOUNDS"]) == 1
    entry = {r["rule"]: r for r in state["rules"]}["EN_COMPOUNDS"]
    assert entry["ignored"] is False and entry["enabled"] is True
    assert entry["re_enabled"] is True
    assert fake_language["calls"] == 1

    settings = dict(state["settings"])
    settings["enabled_rules"] = []
    settings["ignored_rules"] = ["TEST_GRAMMAR"]
    settings["checks"] = dict(settings["checks"])
    settings["checks"]["grammar"] = False
    state = put_settings(base, settings)
    assert not any(d["code"] == "grammar" for d in state["diagnostics"])
    assert not any(d["rule"] == "TEST_GRAMMAR" for d in state["diagnostics"])
    rows = {r["label"]: r["text"] for r in state["summary"]}
    assert rows["Grammar"] == "Not checked."
    rules = {r["rule"]: r for r in state["rules"]}
    assert rules["POSSESSIVE_APOSTROPHE"]["check_off"] is True
    assert rules["POSSESSIVE_APOSTROPHE"]["ignored"] is False
    assert fake_language["calls"] == 1

    settings = dict(state["settings"])
    settings["removed"] = [length_id]
    state = put_settings(base, settings)
    dropped = next(d for d in state["diagnostics"] if d["id"] == length_id)
    assert dropped["included"] is False
    assert all(ann["label"] != "Length" for ann in state["poem"]["structure"])
    rows = {r["label"]: r["text"] for r in state["summary"]}
    assert rows["Stanzas"].endswith(", 1 dropped as a false positive.")
    assert "asks for" not in rows["Stanzas"]

    settings = dict(state["settings"])
    settings["removed"] = []
    state = put_settings(base, settings)
    assert next(d for d in state["diagnostics"] if d["id"] == length_id)["included"] is True
    assert fake_language["calls"] == 1


def test_settings_form_switching_override_validation_and_reset(web):
    base, root, _poem = web
    state = get_state(base)
    sidecar = root / "student.grader.json"

    settings = dict(state["settings"])
    settings["form"] = "sonnet"
    state = put_settings(base, settings)
    assert state["form"]["name"] == "sonnet" and state["form"]["source"] == "sidecar"
    doc = json.loads(sidecar.read_text(encoding="utf-8"))
    assert doc["version"] == 1 and doc["form"] == "sonnet"
    assert "overrides" not in doc and "checks" not in doc

    settings = dict(state["settings"])
    settings["form"] = None
    state = put_settings(base, settings)
    assert state["form"]["source"] == "frontmatter"
    assert "form" not in json.loads(sidecar.read_text(encoding="utf-8"))

    before = sidecar.read_text(encoding="utf-8")
    settings = dict(state["settings"])
    settings["form"] = "/tmp/evil.yaml"
    status, _, body = put_settings_raw(base, settings)
    assert status == 400 and "not allowed" in json.loads(body)["detail"]
    assert sidecar.read_text(encoding="utf-8") == before

    settings = dict(state["settings"])
    settings["overrides"] = {"meter": {"tolerance": 0}}
    state = put_settings(base, settings)
    assert state["effective"]["overrides"]["meter"]["tolerance"] == 0
    assert state["effective"]["override_sources"]["meter"]["tolerance"] == "sidecar"
    assert "meter.tolerance" in state["control_fields"]
    assert state["form"]["fields"]["meter"]["tolerance"] == 0

    before = sidecar.read_text(encoding="utf-8")
    settings = dict(state["settings"])
    settings["overrides"] = {"meter": {"slack": -1}}
    status, _, body = put_settings_raw(base, settings)
    assert status == 400 and "slack" in json.loads(body)["detail"]
    assert sidecar.read_text(encoding="utf-8") == before
    current = get_state(base)
    assert current["effective"]["overrides"]["meter"]["tolerance"] == 0

    settings = dict(current["settings"])
    settings["overrides"] = {}
    state = put_settings(base, settings)
    assert state["form"]["fields"]["meter"]["tolerance"] == 2
    assert "tolerance" not in state["effective"]["overrides"].get("meter", {})
    assert "overrides" not in json.loads(sidecar.read_text(encoding="utf-8"))

    settings = dict(state["settings"])
    settings["overrides"] = {"rhyme": {"schemes": ["AA"]}}
    state = put_settings(base, settings)
    assert state["effective"]["overrides"]["rhyme"]["schemes"] == ["AA"]
    before = sidecar.read_text(encoding="utf-8")
    settings = dict(state["settings"])
    settings["form"] = "haiku"
    status, _, _body = put_settings_raw(base, settings)
    assert status == 400
    assert "haiku" not in sidecar.read_text(encoding="utf-8")
    assert sidecar.read_text(encoding="utf-8") == before
    assert get_state(base)["form"]["name"] == "common-meter"


def test_stanza_override_set_reset_and_precedence(web):
    base, root, _poem = web
    sidecar = root / "student.grader.json"
    state = get_state(base)
    assert state["form"]["fields"]["stanza"] == [
        {"size": 4, "min": 22, "max": 24},
        {"size": 8, "min": 11, "max": 12},
    ]
    settings = dict(state["settings"])
    settings["overrides"] = {"stanza": {"4": [1, 1]}}
    state = put_settings(base, settings)
    stanza = next(
        s for s in state["form"]["fields"]["stanza"] if s["size"] == 4
    )
    assert stanza == {"size": 4, "min": 1, "max": 1}
    assert state["effective"]["override_sources"]["stanza"]["4"] == "sidecar"
    assert "stanza" in state["control_fields"]
    rows = {r["label"]: r["text"] for r in state["summary"]}
    assert rows["Stanzas"] == "1 stanza of 4 lines — matches the assignment."
    assert not any(d["code"] == "length" for d in state["diagnostics"])
    doc = json.loads(sidecar.read_text(encoding="utf-8"))
    assert doc["overrides"] == {"stanza": {"4": [1, 1]}}

    settings = dict(state["settings"])
    settings["overrides"] = {}
    state = put_settings(base, settings)
    stanza = next(
        s for s in state["form"]["fields"]["stanza"] if s["size"] == 4
    )
    assert stanza == {"size": 4, "min": 22, "max": 24}
    assert any(d["code"] == "length" for d in state["diagnostics"])

    # frontmatter override shows through after the sidecar value is reset
    (root / "front.md").write_text(
        "---\nform: common-meter\noverrides:\n  stanza:\n    4: [1, 1]\n---\n\n"
        "I walk along the quiet way\nAnd watch the morning sky\n"
        "No comfort I recieved\nThe heavens gate stands wide\n",
        encoding="utf-8",
    )
    front = get_state(base, "front.md")
    assert next(
        s for s in front["form"]["fields"]["stanza"] if s["size"] == 4
    ) == {"size": 4, "min": 1, "max": 1}
    assert front["effective"]["override_sources"]["stanza"]["4"] == "frontmatter"
    settings = dict(front["settings"])
    settings["overrides"] = {"stanza": {"4": [2, 2]}}
    front = put_settings(base, settings, "front.md")
    assert next(
        s for s in front["form"]["fields"]["stanza"] if s["size"] == 4
    ) == {"size": 4, "min": 2, "max": 2}
    assert front["effective"]["override_sources"]["stanza"]["4"] == "sidecar"
    settings = dict(front["settings"])
    settings["overrides"] = {}
    front = put_settings(base, settings, "front.md")
    assert next(
        s for s in front["form"]["fields"]["stanza"] if s["size"] == 4
    ) == {"size": 4, "min": 1, "max": 1}
    assert front["effective"]["override_sources"]["stanza"]["4"] == "frontmatter"


def test_invalid_form_state_and_legacy_precedence(tmp_path, fake_language):
    root = tmp_path / "poems"
    root.mkdir()
    (root / "bad.md").write_text(
        "---\ntitle: Bad\nform: no-such-form\n---\n\nOne line\n", encoding="utf-8"
    )
    (root / "legacy.md").write_text(
        "---\nmeter: Ballad meter (think 12/8 time signature)\n---\n\n"
        "I walk along the quiet\nAnd watch the morning sky\n"
        "The birds are singing all the day\nAnd clouds go drifting by\n",
        encoding="utf-8",
    )
    with serve(root) as base:
        status, _, body = http("GET", base + "/api/poem/bad.md")
        assert status == 200
        state = json.loads(body)
        assert "no-such-form" in state["form_error"]
        assert state["diagnostics"] == [] and state["summary"] == []
        assert state["form"] is None
        assert any(t["name"] == "haiku" for t in state["templates"])
        assert state["poem"]["stanzas"][0]["lines"][0]["text"] == "One line"
        status, _, body = http("GET", base + "/api/poem/bad.md/sheet.pdf")
        assert status == 409 and "no-such-form" in json.loads(body)["detail"]

        settings = state["settings"]
        settings["form"] = "haiku"
        state = put_settings(base, settings, "bad.md")
        assert state["form"]["name"] == "haiku"
        assert state["form"]["source"] == "sidecar"
        assert state["form_error"] is None and state["diagnostics"]

        state = get_state(base, "legacy.md")
        assert state["form"]["name"] == "ballad-meter"
        assert state["form"]["source"] == "legacy"
        assert state["inherited_form"]["source"] == "legacy"

        sidecar = root / "legacy.grader.json"
        sidecar.write_text(json.dumps({
            "version": 1, "overrides": {"meter": {"tolerance": -1}},
        }), encoding="utf-8")
        status, _, body = http("GET", base + "/api/poem/legacy.md")
        assert status == 200
        state = json.loads(body)
        assert state["form_error"] and "tolerance" in state["form_error"]
        assert state["diagnostics"] == [] and state["summary"] == []
        assert "meter.tolerance" in state["control_fields"]
        settings = state["settings"]
        settings["overrides"] = {}
        state = put_settings(base, settings, "legacy.md")
        assert state["form_error"] is None and state["diagnostics"]
        assert "overrides" not in json.loads(sidecar.read_text(encoding="utf-8"))


def test_check_families_suppress_findings_and_summary_rows(web):
    base, _root, _poem = web
    state = get_state(base)
    settings = dict(state["settings"])
    settings["checks"] = {
        "length": False, "meter": False, "rhyme": False,
        "spelling": False, "grammar": False,
    }
    state = put_settings(base, settings)
    assert state["diagnostics"] == []
    assert state["poem"]["structure"] == []
    lines = [ln for st in state["poem"]["stanzas"] for ln in st["lines"]]
    assert all(not ln["annotations"] for ln in lines)
    assert any(
        p["style"] in ("stress", "bar") for ln in lines for p in ln["pieces"]
    )
    assert {r["label"]: r["text"] for r in state["summary"]} == {
        label: "Not checked."
        for label in ("Stanzas", "Meter", "Rhyme", "Spelling", "Grammar")
    }
    assert state["rules"] and all(r["check_off"] for r in state["rules"])

    settings = dict(state["settings"])
    settings["checks"] = {
        "length": False, "meter": False, "rhyme": False,
        "spelling": True, "grammar": False,
    }
    state = put_settings(base, settings)
    assert {d["code"] for d in state["diagnostics"]} == {"spelling"}
    rows = {r["label"]: r["text"] for r in state["summary"]}
    assert rows["Spelling"] == "1 possible misspelling."
    assert rows["Grammar"] == "Not checked."
    status, _, body = http("GET", base + "/api/poem/student.md/sheet.pdf")
    assert status == 200 and body.startswith(b"%PDF")


def test_sheet_pdf_headers_and_stale_removed_ids(web):
    base, _root, _poem = web
    status, headers, body = http("GET", base + "/api/poem/student.md/sheet.pdf")
    assert status == 200
    assert headers.get("content-type", "").startswith("application/pdf")
    assert headers.get("content-disposition", "").startswith("inline;")
    assert headers.get("cache-control") == "no-store"
    assert body.startswith(b"%PDF")
    status, headers, _ = http(
        "GET", base + "/api/poem/student.md/sheet.pdf?download=1"
    )
    assert status == 200
    assert headers.get("content-disposition", "").startswith("attachment;")

    state = get_state(base)
    length_id = next(d["id"] for d in state["diagnostics"] if d["code"] == "length")
    settings = dict(state["settings"])
    settings["removed"] = [length_id, "stale-id"]
    state = put_settings(base, settings)
    assert all(
        d["included"] is True for d in state["diagnostics"] if d["id"] != length_id
    )
    rows = {r["label"]: r["text"] for r in state["summary"]}
    assert rows["Stanzas"].count("dropped as a false positive") == 1
    assert rows["Spelling"].endswith(".") and "dropped" not in rows["Spelling"]
    status, _, body = http("GET", base + "/api/poem/student.md/sheet.pdf")
    assert status == 200 and body.startswith(b"%PDF")


def test_malformed_sidecar_is_read_only_and_not_overwritten(web):
    base, root, _poem = web
    sidecar = root / "student.grader.json"
    original = b"{ not json"
    sidecar.write_bytes(original)
    status, _, body = http("GET", base + "/api/poem/student.md")
    assert status == 200
    state = json.loads(body)
    assert state["sidecar_error"] and str(sidecar) in state["sidecar_error"]
    assert state["read_only"] is True
    assert state["diagnostics"] == [] and state["summary"] == []
    status, _, _body = put_settings_raw(base, state["settings"])
    assert status == 409
    # an invalid body is still refused with 409 while the sidecar is malformed
    status, _, _ = http("PUT", base + "/api/poem/student.md/settings", [])
    assert status == 409
    assert sidecar.read_bytes() == original
    status, _, body = http("GET", base + "/api/poem/student.md/sheet.pdf")
    assert status == 409
    assert str(sidecar) in json.loads(body)["detail"]
    sidecar.unlink()
    state = get_state(base)
    assert state["sidecar_error"] is None and state["diagnostics"]


def test_language_unavailable_still_loads_other_checks(tmp_path, monkeypatch):
    def boom(poem, lang="en-US"):
        raise RuntimeError("LanguageTool offline")

    monkeypatch.setattr(gp, "collect_language", boom)
    root = tmp_path / "poems"
    root.mkdir()
    (root / "student.md").write_text(POEM, encoding="utf-8")
    with serve(root) as base:
        status, _, body = http("GET", base + "/api/poem/student.md")
        assert status == 200
        state = json.loads(body)
        assert state["language"]["status"] == "unavailable"
        assert "LanguageTool offline" in state["language"]["error"]
        assert state["rules"] == []
        assert any(
            note.startswith("Spelling/grammar check failed")
            for note in state["notes"]
        )
        assert not any(
            d["code"] in ("spelling", "grammar") for d in state["diagnostics"]
        )
        assert state["diagnostics"]
        rows = {r["label"]: r["text"] for r in state["summary"]}
        assert rows["Spelling"] == "Not checked."
        assert rows["Grammar"] == "Not checked."
        status, _, body = http("GET", base + "/api/poem/student.md/sheet.pdf")
        assert status == 200 and body.startswith(b"%PDF")


def test_path_traversal_missing_and_non_poem_names(web, tmp_path):
    base, root, _poem = web
    (tmp_path / "secret.md").write_text("secret", encoding="utf-8")
    for url in [
        "/api/poem/secret.md",
        "/api/poem/missing.md",
        "/api/poem/%2e%2e%2fsecret.md",
        "/api/poem/student.grader.json",
        "/api/poem/..%2f..%2fsecret.md",
        "/poem/..%2fsecret.md",
        "/poem/%2e%2e%2fsecret.md",
        "/poem/missing.md",
        "/poem/student.grader.json",
    ]:
        status, _, _ = http("GET", base + url)
        assert status == 404, url
    status, _, _ = http("PUT", base + "/api/poem/missing.md/settings", {})
    assert status == 404
    status, _, _ = http("GET", base + "/api/poem/missing.md/sheet.pdf")
    assert status == 404
    (root / "student.grader.json").write_text('{"version": 1}', encoding="utf-8")
    state = get_state(base)
    assert state["sidecar_error"] is None
    status, _, _ = http("GET", base + "/api/poem/student.grader.json")
    assert status == 404
