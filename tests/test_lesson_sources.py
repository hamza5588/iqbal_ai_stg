"""Tests for app/utils/lesson_sources.py: each lesson source picks the right material."""
from types import SimpleNamespace

from app.utils import lesson_sources as ls


def _answers():
    return [
        SimpleNamespace(number=1, title="summarize the pdf", text="The book covers logic."),
        SimpleNamespace(
            number=2, title="formulas in the pdf",
            text="Quadratic formula x = (-b ± √(b²-4ac))/2a (Source: p. 237) and more (Source: p. 444).",
        ),
    ]


class _Calls:
    def __init__(self):
        self.pages, self.searches, self.topics, self.defaults = [], [], [], []


def _deps(calls, **overrides):
    def read_pages(pages, max_chars):
        calls.pages.append(list(pages))
        return "\n".join(f"### Page {p}\ntext of page {p}" for p in pages)

    def search(query):
        calls.searches.append(query)
        return f"passages for {query}"

    def teach(topic):
        calls.topics.append(topic)
        return {}

    def default(query):
        calls.defaults.append(query)
        return f"old prefetch for {query}"

    base = dict(
        answers=_answers(), read_pages=read_pages, teach_topic=teach, search=search,
        default_prefetch=default, whole_document=lambda: "outline and overview passages",
        lesson_text=lambda ref: ("Quadratic Equations", "# Quadratic Equations\nfull lesson"),
        num_pages=520, user_message="create the lessom from it",
    )
    base.update(overrides)
    return ls.LessonSourceDeps(**base)


def test_prior_answer_uses_the_referenced_answer_and_its_pages_without_searching():
    calls = _Calls()
    ev = ls.build_lesson_evidence(ls.LessonPlan(target="prior_answer", answers=[2]), _deps(calls))
    assert ev.closed and ev.branch == "lesson:prior_answer"
    assert "formulas in the pdf" in ev.blob and "summarize the pdf" not in ev.blob
    assert calls.pages == [[237, 444]] and calls.searches == [] and calls.defaults == []
    assert set(ev.tools) == {"update_lesson_tool", "get_page_tool"}


def test_prior_answer_without_numbers_takes_the_last_answer():
    calls = _Calls()
    ev = ls.build_lesson_evidence(ls.LessonPlan(target="prior_answer"), _deps(calls))
    assert "Answer A2" in ev.blob and "Answer A1" not in ev.blob


def test_prior_answer_with_no_answers_falls_back_to_document_search():
    calls = _Calls()
    ev = ls.build_lesson_evidence(
        ls.LessonPlan(target="prior_answer", request="lesson on formulas"), _deps(calls, answers=[]),
    )
    assert not ev.closed and ev.branch == "lecture_evidence"
    assert calls.defaults == ["lesson on formulas"]


def test_conversation_uses_all_answers():
    calls = _Calls()
    ev = ls.build_lesson_evidence(ls.LessonPlan(target="conversation"), _deps(calls))
    assert ev.closed and "Answer A1" in ev.blob and "Answer A2" in ev.blob


def test_pasted_text_needs_real_text():
    calls = _Calls()
    long_text = "Photosynthesis notes. " * 10
    ev = ls.build_lesson_evidence(ls.LessonPlan(target="pasted_text"), _deps(calls, user_message=long_text))
    assert ev.closed and ev.tools == ("update_lesson_tool",) and "Photosynthesis notes" in ev.blob
    ev = ls.build_lesson_evidence(ls.LessonPlan(target="pasted_text"), _deps(calls, user_message="make lesson"))
    assert ev.branch == "lecture_evidence"


def test_page_range_is_read_directly_and_capped(monkeypatch):
    monkeypatch.setenv("RAG_LESSON_MAX_PAGES", "5")
    calls = _Calls()
    ev = ls.build_lesson_evidence(ls.LessonPlan(target="pages", page_start=20, page_end=35), _deps(calls))
    assert ev.closed and calls.pages == [[20, 21, 22, 23, 24]] and calls.searches == []
    assert "pages 20-24" in ev.blob and "25-35" in ev.blob   # tells the teacher what is left


def test_page_beyond_document_is_reported_not_invented():
    calls = _Calls()
    ev = ls.build_lesson_evidence(ls.LessonPlan(target="pages", page_start=900, page_end=905), _deps(calls))
    assert ev.branch == "lesson:pages_missing" and "520 pages" in ev.blob and calls.pages == []


def test_page_range_clamped_to_document_end():
    calls = _Calls()
    ls.build_lesson_evidence(ls.LessonPlan(target="pages", page_start=518, page_end=530), _deps(calls))
    assert calls.pages == [[518, 519, 520]]


def test_topic_uses_matched_sections():
    calls = _Calls()
    result = {
        "matched_sections": [
            {"heading": "Quadratic Equations", "page_start": 40, "page_end": 44, "content": ["sec text"]},
        ],
        "additional_sections_not_included": [{"heading": "Roots"}],
    }
    ev = ls.build_lesson_evidence(
        ls.LessonPlan(target="topic", topic="quadratic"), _deps(calls, teach_topic=lambda t: result),
    )
    assert not ev.closed and ev.branch == "lesson:topic_sections"
    assert "Quadratic Equations (pp. 40-44)" in ev.blob and "Roots" in ev.blob
    assert calls.searches == []


def test_topic_without_headings_searches_once():
    calls = _Calls()
    ev = ls.build_lesson_evidence(ls.LessonPlan(target="topic", topic="photosynthesis"), _deps(calls))
    assert ev.branch == "lesson:topic_search" and calls.searches == ["photosynthesis"]


def test_whole_document_asks_for_an_overview_and_a_series():
    calls = _Calls()
    ev = ls.build_lesson_evidence(ls.LessonPlan(target="whole_document"), _deps(calls))
    assert ev.branch == "lesson:whole_document" and "follow-up lessons" in ev.blob


def test_lesson_target_uses_the_existing_lesson():
    calls = _Calls()
    ev = ls.build_lesson_evidence(ls.LessonPlan(target="lesson", lesson_ref="L1"), _deps(calls))
    assert ev.closed and "full lesson" in ev.blob and calls.searches == []


def test_document_target_keeps_old_prefetch_with_rewritten_request():
    calls = _Calls()
    ev = ls.build_lesson_evidence(
        ls.LessonPlan(target="document", request="lesson on logical foundations"), _deps(calls),
    )
    assert calls.defaults == ["lesson on logical foundations"] and not ev.closed


def test_plan_from_dict_drops_bad_values():
    plan = ls.LessonPlan.from_dict({"target": "nonsense", "answers": ["2", "x", 3], "page_start": "5"})
    assert plan.target == "document" and plan.answers == [2, 3] and plan.page_start is None
    assert ls.LessonPlan.from_dict(plan.to_dict()) == plan


def test_write_directive_carries_requirements():
    text = ls.lesson_write_directive(ls.LessonPlan(requirements="grade 9, 40 minutes"), closed=True)
    assert "grade 9, 40 minutes" in text and "update_lesson_tool" in text
    assert "Do not search the document" in text


def test_options_reply_offers_answers_topics_and_pages():
    reply = ls.options_reply(
        [{"n": 1, "title": "summary"}, {"n": 2, "title": "formulas"}],
        ["Quadratic Equations", "Logic"], num_pages=520, language="english",
    )
    assert 'A2: "formulas"' in reply and "Quadratic Equations" in reply and "520 pages" in reply
    roman = ls.options_reply([], [], num_pages=None, language="roman_urdu")
    assert "Kis cheez ka lesson" in roman
