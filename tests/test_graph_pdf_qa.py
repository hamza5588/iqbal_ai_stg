"""Fixes from the graph-PDF QA of 19-12-2026: chapter outlines, textbook uploads, refusals."""
import pytest

from app.services.lms.ai_guided_practice_topics import collect_candidates
from app.services.quiz.assessment_doc_validation import AssessmentDocValidationError, assert_looks_like_mcq_paper


# -- practice topics: a printed chapter outline is not where the sections are ---------------

def test_sections_are_found_on_their_own_pages_not_in_the_chapter_outline():
    body = "Some text about motion that explains the idea in detail.\n" * 5
    pages = {
        1: "Chapter Outline\n2.1 Relative Motion\n2.2 Speed and Velocity\n2.3 Position vs. Time Graphs\n2.4 Velocity vs. Time Graphs\n",
        2: "2.1 Relative Motion\n" + body,
        5: "2.2 Speed and Velocity\n" + body,
        9: "2.3 Position vs. Time Graphs\n" + body,
        12: "2.4 Velocity vs. Time Graphs\n" + body,
    }
    found = {c["title"]: c["page"] for c in collect_candidates(pages, [], [])}
    assert found["2.3 Position vs. Time Graphs"] == 9
    assert found["2.4 Velocity vs. Time Graphs"] == 12


def test_a_heading_printed_once_keeps_its_page():
    pages = {1: "2.1 Relative Motion\n2.2 Speed\n", 3: "Body text only.\n"}
    found = {c["title"]: c["page"] for c in collect_candidates(pages, [], [])}
    assert found == {"2.1 Relative Motion": 1, "2.2 Speed": 1}


# -- quiz upload: a textbook is turned away at once -----------------------------------------

def _pdf(pages):
    import pymupdf

    doc = pymupdf.open()
    for text in pages:
        doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 560, 800), text, fontsize=9)
    return doc.tobytes()


def test_a_textbook_without_options_is_rejected_at_once():
    prose = ("The position of an object changes with time. A graph of position against time shows "
             "how fast it moves; its slope is the velocity. ") * 12
    with pytest.raises(AssessmentDocValidationError) as err:
        assert_looks_like_mcq_paper(_pdf([prose] * 4))
    assert err.value.reason == "NOT_MCQ_PAPER"
    assert "A-D options" in str(err.value)


def test_an_mcq_paper_passes():
    q = "1. What is the slope of y = 2x + 1?\nA) 1\nB) 2\nC) 3\nD) 0.5\n\n" * 6
    assert_looks_like_mcq_paper(_pdf([q + "Some extra words to make the page long enough. " * 10] * 3))


@pytest.mark.parametrize("pages", [
    [""] * 3,  # scanned: no text layer
    ["کتاب کا متن " * 300] * 3,  # Urdu: options are labelled differently
])
def test_papers_it_cannot_judge_go_on_to_the_extraction(pages):
    assert_looks_like_mcq_paper(_pdf(pages))


# -- chat: "not in the document" while the evidence is about the question ----------------

REFUSAL = "The answer is not present in the document. Would you like me to answer from my own knowledge base?"


def test_a_refusal_with_matching_evidence_is_rechecked():
    from app.utils.rag_service import _refusal_despite_matching_evidence

    evidence = ("2.4 Velocity vs. Time Graphs. The slope of a velocity-time graph is the acceleration; "
                "the distance travelled is the area under the graph. A car starts from rest ...")
    query = ("A car starts from rest and accelerates at 2 m/s^2 for 10 s. Draw its velocity-time graph "
             "and find the distance from the area.")
    assert _refusal_despite_matching_evidence(REFUSAL, query, evidence)


@pytest.mark.parametrize("reply, query, evidence", [
    (REFUSAL, "Who won the football world cup in 2018?", "2.4 Velocity vs. Time Graphs. The slope ..."),
    (REFUSAL, "velocity time distance acceleration", ""),
    ("The distance is 100 m (p. 22).", "velocity time distance acceleration", "velocity time distance acceleration"),
])
def test_other_replies_are_left_alone(reply, query, evidence):
    from app.utils.rag_service import _refusal_despite_matching_evidence

    assert not _refusal_despite_matching_evidence(reply, query, evidence)


def test_the_verifier_fails_a_refusal_the_evidence_contradicts():
    from app.utils.rag_service import ANSWER_QUALITY_EVAL_PROMPT

    assert "not in the document" in ANSWER_QUALITY_EVAL_PROMPT and "FAILS when the evidence covers" in ANSWER_QUALITY_EVAL_PROMPT


def test_organiser_title_without_index_skips_contents_page(monkeypatch):
    from types import SimpleNamespace as NS
    from app.services.lms import ai_guided_practice_topics as T

    pages = {
        1: "Chapter Outline 2.1 Relative Motion 2.2 Speed and Velocity 2.3 Position vs. Time Graphs 2.4 Velocity vs. Time Graphs",
        2: "2.1 Relative Motion text", 10: "2.2 Speed and Velocity text",
        15: "2.3 Position vs. Time Graphs text", 21: "2.4 Velocity vs. Time Graphs text",
    }
    cands = [{"title": "2.1 Relative Motion", "page": 2, "source": "text"},
             {"title": "2.2 Speed and Velocity", "page": 10, "source": "text"},
             {"title": "2.4 Velocity vs. Time Graphs", "page": 21, "source": "text"}]
    sub = lambda t, i=None: NS(title=t, candidate_index=i, page=1, subtopics=[])
    result = NS(main_topics=[NS(title="2.1 Relative Motion", candidate_index=0, page=2, subtopics=[
        sub("2.3 Position vs. Time Graphs"), sub("2.4 Velocity vs. Time Graphs", 1)])])
    import app.services.quiz.retry_utils as R, app.utils.groq_rate_limit as G, app.utils.llm_factory as F
    monkeypatch.setattr(F, "get_chat_model", lambda **k: None)
    monkeypatch.setattr(G, "invoke_with_groq_rate_limit", lambda fn, **k: result)
    mains = T._llm_organise(cands, pages, "x.pdf")
    got = {s["title"]: s["page"] for s in mains[0]["subtopics"]}
    assert got == {"2.3 Position vs. Time Graphs": 15, "2.4 Velocity vs. Time Graphs": 21}


def test_last_topic_cap_keeps_subtopic_headings():
    from app.services.lms import ai_guided_practice_topics as T

    mains = [{"title": "Intro", "page": 1, "subtopics": []},
             {"title": "Motion", "page": 2, "subtopics": [
                 {"title": "2.1 A", "page": 2, "kind": "heading"},
                 {"title": "2.3 Graphs", "page": 15, "kind": "heading"},
                 {"title": "2.4 Velocity Graphs", "page": 21, "kind": "heading"}]}]
    final, _ = T._finalise(mains, 26)
    for s in final[1]["subtopics"]:
        assert s["page_end"] >= s["page_start"]
    assert final[1]["subtopics"][-1]["page_start"] == 21


def test_figure_questions_get_graph_rules():
    from app.utils.graph_blocks import GRAPH_PROMPT, visual_question

    assert visual_question("Identify the four voltage curves in the opening graph.")
    assert visual_question("What does Figure 2.16 show?")
    assert visual_question("Explain the position vs. time relation")
    assert not visual_question("What is Newton's second law?")
    assert "without being asked" in GRAPH_PROMPT


def test_repeated_table_rules_are_dropped():
    from app.utils.chat_response_cleaning import clean_user_reply, drop_extra_table_rules

    text = "Intro\n\n| A | B |\n|---|---|\n| 1 | x |\n| --- | --- |\n| 2 | y |\n|---|---|\n| 3 | z |\n\n---\nEnd"
    assert drop_extra_table_rules(text) == "Intro\n\n| A | B |\n|---|---|\n| 1 | x |\n| 2 | y |\n| 3 | z |\n\n---\nEnd"
    assert clean_user_reply("| A |\n|---|\n| 1 |\n|---|\n| 2 |").count("---") == 1
