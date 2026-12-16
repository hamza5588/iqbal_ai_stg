"""PDF chat: numbered questions, evidence labels, lost answers."""
from datetime import datetime, timedelta

import pytest

from app.utils.question_lookup import find_question_chunks, requested_question_numbers

rs = pytest.importorskip("app.utils.rag_service")

@pytest.mark.parametrize("text,expected", [
    ("show me the question no 10", [10]),
    ("Q10", [10]),
    ("q.10 please", [10]),
    ("Question #10?", [10]),
    ("question number 10", [10]),
    ("sawal no 10 dikhao", [10]),
    ("سوال نمبر 10", [10]),
    ("show the 10th question", [10]),
    ("questions 3, 5 and 7", [3, 5, 7]),
    ("how many questions are present", []),
    ("make 10 questions", []),
    ("page 10", []),
    ("how did you get 2x in the question", []),
    ("question 10x", []),
    ("", []),
])
def test_requested_question_numbers(text, expected):
    assert requested_question_numbers(text) == expected


CHUNKS = [
    {"text": "Unit 2\nQ1. First?\nA. 1\nQ2. Second?\nA. 2", "page": 1, "source": "d", "chunk_index": 0},
    {"text": "Q9. Product?\nA. 10\n\nQ10. The decimal form of 2/15 is ___\nA. 0.13", "page": 2, "source": "d", "chunk_index": 1},
    {"text": "B. 0.1515\nQ11. Distributive, 81 x 450?\nA. 1", "page": 3, "source": "d", "chunk_index": 2},
    {"text": "Answer Key\n| 10 | C |", "page": 5, "source": "d", "chunk_index": 3},
]


def test_question_is_found_with_the_chunk_its_options_continue_in():
    assert [c["page"] for c in find_question_chunks(CHUNKS, 10)] == [2, 3]
    assert [c["page"] for c in find_question_chunks(CHUNKS, 1)] == [1]
    assert find_question_chunks(CHUNKS, 40) == []


def test_plain_numbered_lines_are_used_only_without_labelled_questions():
    plain = [{"text": "1. One?\n2. Two?\n3.5 metres", "page": 1}, {"text": "12. Twelve?", "page": 2}]
    assert [c["page"] for c in find_question_chunks(plain, 2)] == [1, 2]
    assert find_question_chunks(plain, 3) == []


@pytest.mark.parametrize("raw,clean", [
    ("There are 20 MCQs.【Evidence 2†page=1】", "There are 20 MCQs. (Source: p. 1)"),
    ("There are 20 MCQs.【Evidence 9†page=1】", "There are 20 MCQs."),
    ("It is 5 【3†source】 here", "It is 5 here"),
    ("See [Evidence 2 | Page 1 | Chunk 3 | Source a.pdf] now", "See (Source: p. 1) now"),
    ("Scores [1, 2] (page 3)", "Scores [1, 2] (page 3)"),
])
def test_evidence_labels_never_reach_the_reader(raw, clean):
    assert rs.rewrite_evidence_citations(raw, {"2": "1"}) == clean


def test_last_turn_route_returns_only_the_owners_saved_answer(tmp_path, monkeypatch):
    from flask import Flask
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.models.database_models import Base, ChatHistory, Conversation, RAGThread, User
    from app.routes import rag_routes

    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(
        engine, tables=[m.__table__ for m in (User, Conversation, ChatHistory, RAGThread)]
    )
    db = sessionmaker(bind=engine)()
    thread = "user_7_conv_3_1_a"
    db.add(Conversation(id=3, user_id=7, title="t"))
    db.add(RAGThread(thread_id=thread, user_id=7, name="t"))
    asked = datetime.utcnow() - timedelta(seconds=90)
    db.add(ChatHistory(id=1, conversation_id=3, role="user", message="Q10", created_at=asked))
    db.add(ChatHistory(id=2, conversation_id=3, role="bot", message="Answer", created_at=asked))
    db.commit()
    monkeypatch.setattr(rag_routes, "get_db", lambda: db)
    monkeypatch.setattr(rag_routes, "is_chat_locked", lambda key: True)
    view = rag_routes.chat_last_turn
    while hasattr(view, "__wrapped__"):
        view = view.__wrapped__

    app = Flask(__name__)
    app.secret_key = "x"

    def get(user_id):
        with app.test_request_context():
            from flask import session
            session["user_id"] = user_id
            return app.make_response(view(thread))

    body = get(7).get_json()
    assert body["in_progress"] is True
    assert (body["turn"]["question"], body["turn"]["message"]) == ("Q10", "Answer")
    assert 85 < body["turn"]["age_seconds"] < 120
    assert body["turn"]["conversation_id"] == 3
    assert get(8).status_code == 404


def test_a_completed_save_is_not_left_unanswered_in_the_history():
    from langchain_core.messages import AIMessage, HumanMessage

    from app.utils.chat_context_planner import _HANDLED_MARKER, _turn_to_history_lines

    saved = AIMessage(content="Lesson finalized.", additional_kwargs={"iqbal_lesson_write": True})
    lines = _turn_to_history_lines([HumanMessage(content="save this lesson"), saved])
    assert [m.content for m in lines] == ["save this lesson", _HANDLED_MARKER]
    plain = _turn_to_history_lines([HumanMessage(content="Q5"), AIMessage(content="Answer")])
    assert [m.content for m in plain] == ["Q5", "Answer"]


def test_scanned_bank_is_read_with_ocr_and_marked_for_checking():
    import pymupdf

    from app.services.quiz.target_bank_extractor import extract_bank
    from app.utils.pdf_ocr import ocr_available

    if not ocr_available():
        pytest.skip("tesseract is not installed")
    text = "".join(
        f"Q{n}. Which number is written as {n} tens?\nDomain: Numbers    |    Topic: Place Value\n"
        f"A. {n}0\nB. {n}1\nC. {n}2\nD. {n}3\n\n" for n in (4, 5, 6)
    )
    digital = pymupdf.open()
    digital.new_page().insert_text((60, 80), text, fontsize=13)
    scan = pymupdf.open()
    image = digital[0].get_pixmap(dpi=200).tobytes("png")
    page = scan.new_page()
    page.insert_image(page.rect, stream=image)
    bank = extract_bank(scan.tobytes())
    assert bank.pdf_type == "scanned"
    assert [q.number for q in bank.questions] == [4, 5, 6]
    assert all(len(q.options) == 4 and "read_by_ocr" in q.flags for q in bank.questions)
    assert not any("read_by_ocr" in q.flags for q in extract_bank(digital.tobytes()).questions)
