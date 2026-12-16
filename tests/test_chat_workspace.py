"""Pure-logic tests for app/utils/chat_workspace.py (no database)."""
from types import SimpleNamespace

from app.utils import chat_workspace as ws_mod


def _ws_with(*texts):
    ws = ws_mod.empty_workspace()
    for text in texts:
        ws_mod.add_lesson(ws, text)
    return ws


def test_parse_malformed_returns_empty():
    for raw in (None, "", "not json", "[]", '{"lessons": 5}'):
        ws = ws_mod.parse_workspace(raw)
        assert ws["lessons"] == [] and ws["active"] is None


def test_round_trip_and_bad_items_dropped():
    ws = _ws_with("# Quadratic Equations\nbody")
    raw = ws_mod.dump_workspace(ws)
    data = ws_mod.parse_workspace(raw)
    assert data["lessons"][0]["id"] == "L1"
    assert data["lessons"][0]["title"] == "Quadratic Equations"
    assert data["active"] == "L1"
    broken = '{"lessons": [{"id": "L1", "versions": []}, {"id": 3}], "active": "L9"}'
    data = ws_mod.parse_workspace(broken)
    assert data["lessons"] == [] and data["active"] is None


def test_new_lessons_get_increasing_ids_and_become_active():
    ws = _ws_with("# A\nx", "# B\ny")
    assert [l["id"] for l in ws["lessons"]] == ["L1", "L2"]
    assert ws["active"] == "L2"
    assert ws["focus"] == {"kind": "lesson", "id": "L2"}


def test_record_write_edit_adds_version_and_new_opens_lesson():
    ws = ws_mod.empty_workspace()
    first = ws_mod.record_lesson_write(ws, "# Roots\nv1", new_lesson=True, source={"type": "topic"})
    ws_mod.record_lesson_write(ws, "# Roots\nv2", new_lesson=False)
    assert first["head"] == 1 and len(first["versions"]) == 2
    assert first["source"] == {"type": "topic"}
    second = ws_mod.record_lesson_write(ws, "# Other\nz", new_lesson=True)
    assert second["id"] == "L2" and ws["active"] == "L2"
    assert ws_mod.lesson_text(ws_mod.lesson_by_id(ws, "L1")) == "# Roots\nv2"


def test_unchanged_edit_adds_no_version():
    ws = _ws_with("# A\nx")
    ws_mod.record_lesson_write(ws, "# A\nx", new_lesson=False)
    assert len(ws["lessons"][0]["versions"]) == 1


def test_undo_redo_and_branching_after_undo():
    ws = _ws_with("# A\nv1")
    lesson = ws["lessons"][0]
    ws_mod.add_version(lesson, "# A\nv2")
    ws_mod.add_version(lesson, "# A\nv3")
    _, outcome = ws_mod.step_version(ws, None, -1)
    assert outcome == "ok" and ws_mod.lesson_text(lesson) == "# A\nv2"
    _, outcome = ws_mod.step_version(ws, None, +1)
    assert outcome == "ok" and ws_mod.lesson_text(lesson) == "# A\nv3"
    _, outcome = ws_mod.step_version(ws, None, +1)
    assert outcome == "at_newest"
    ws_mod.step_version(ws, None, -1)
    ws_mod.step_version(ws, None, -1)
    _, outcome = ws_mod.step_version(ws, None, -1)
    assert outcome == "at_oldest"
    ws_mod.add_version(lesson, "# A\nbranch")   # an edit after undo drops the undone versions
    assert [v["text"] for v in lesson["versions"]] == ["# A\nv1", "# A\nbranch"]
    _, outcome = ws_mod.step_version(ws_mod.empty_workspace(), None, -1)
    assert outcome == "no_lesson"


def test_version_cap(monkeypatch):
    monkeypatch.setattr(ws_mod, "MAX_VERSIONS", 3)
    ws = _ws_with("v0")
    lesson = ws["lessons"][0]
    for n in range(1, 6):
        ws_mod.add_version(lesson, f"v{n}")
    assert [v["text"] for v in lesson["versions"]] == ["v3", "v4", "v5"]
    assert lesson["head"] == 2


def test_resolve_lesson_ref_variants():
    ws = _ws_with("# Quadratic Equations\nx", "# Nature of the Roots\ny", "# Linear Graphs\nz")
    assert ws_mod.resolve_lesson_ref(ws, "L2")["id"] == "L2"
    assert ws_mod.resolve_lesson_ref(ws, "2")["id"] == "L2"
    assert ws_mod.resolve_lesson_ref(ws, "lesson 3")["id"] == "L3"
    assert ws_mod.resolve_lesson_ref(ws, "the first lesson")["id"] == "L1"
    assert ws_mod.resolve_lesson_ref(ws, "pehla lesson")["id"] == "L1"
    assert ws_mod.resolve_lesson_ref(ws, "quadratic wala lesson")["id"] == "L1"
    assert ws_mod.resolve_lesson_ref(ws, "roots")["id"] == "L2"
    assert ws_mod.resolve_lesson_ref(ws, "latest")["id"] == "L3"
    assert ws_mod.resolve_lesson_ref(ws, "L9") is None
    assert ws_mod.resolve_lesson_ref(ws, None) is None


def test_sync_with_thread_bootstraps_and_tracks_outside_edits():
    ws = ws_mod.empty_workspace()
    assert ws_mod.sync_with_thread(ws, "# Old lesson\nbody", "Old lesson", finalized=True)
    assert ws["lessons"][0]["status"] == "saved" and ws["active"] == "L1"
    assert not ws_mod.sync_with_thread(ws, "# Old lesson\nbody", "Old lesson", finalized=True)
    assert ws_mod.sync_with_thread(ws, "# Old lesson\nedited in My Lessons", finalized=True)
    assert len(ws["lessons"][0]["versions"]) == 2
    assert not ws_mod.sync_with_thread(ws, "", finalized=False)


def test_cited_pages():
    text = "Use x (Source: p. 12). Then (Source: pp. 451-452) and p.416; also (Source: p. 3, 5)."
    assert ws_mod.cited_pages(text) == [3, 5, 12, 416, 451, 452]
    assert ws_mod.cited_pages("nothing here") == []
    assert ws_mod.cited_pages("(Source: pp. 1-500)") == [1]   # an absurd range is not expanded


def test_card_lists_ids_and_marks_active_and_last_answer():
    ws = _ws_with("# Quadratic Equations\nx", "# Roots\ny")
    answers = ws_mod.answer_summaries([
        SimpleNamespace(number=1, title="summary of the pdf", text="..."),
        SimpleNamespace(number=2, title="formulas in the pdf", text="a (Source: p. 237)"),
    ])
    card = ws_mod.build_card(ws, answers, document="Math IX.pdf", num_pages=520)
    assert "Math IX.pdf, 520 pages" in card
    assert 'L2 "Roots" (version 1 of 1, draft) <- active' in card
    assert 'A2 "formulas in the pdf" (cites p. 237) (newest answer)' in card
    assert "Currently discussed: L2" in card
    empty = ws_mod.build_card(ws_mod.empty_workspace(), [])
    assert "Lessons: none yet" in empty and "Earlier answers: none yet" in empty


def test_lesson_focus_correction():
    fix = ws_mod.lesson_focus_correction
    kwargs = dict(target="prior_answer", referenced_answers=[6], lesson_in_focus=True, active_lesson_id="L2")
    assert fix("make 5 MCQs from this", **kwargs) == {
        "target": "lesson", "referenced_lesson": "L2", "referenced_answers": [],
    }
    assert fix("is ka quiz bana do", **kwargs)["referenced_lesson"] == "L2"
    # The teacher names an answer: keep the router's choice.
    assert fix("make 5 MCQs from the previous answer", **kwargs) is None
    assert fix("A6 se quiz banao", **kwargs) is None
    # No pointing word, the focus is not a lesson, or the router chose something else.
    assert fix("make 5 MCQs", **kwargs) is None
    assert fix("make 5 MCQs from this", **{**kwargs, "lesson_in_focus": False}) is None
    assert fix("make 5 MCQs from this", **{**kwargs, "target": "topic"}) is None


def test_card_marks_last_answer_only_when_it_is_in_focus():
    ws = _ws_with("# Roots\ny")
    answers = [{"n": 3, "title": "formulas", "pages": []}]
    assert "<- last answer" not in ws_mod.build_card(ws, answers)       # focus is the lesson
    ws_mod.set_focus(ws, "answer", 3)
    card = ws_mod.build_card(ws, answers)
    assert '"formulas" <- last answer' in card and "Currently discussed: A3" in card


def test_find_answers():
    answers = [SimpleNamespace(number=n, title=str(n), text="t") for n in (1, 2, 3)]
    assert [a.number for a in ws_mod.find_answers(answers, [3, 1, 9])] == [3, 1]
