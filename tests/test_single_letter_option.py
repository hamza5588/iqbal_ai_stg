"""A real one-letter answer (Q13 "D. a") must not be mistaken for a missing option."""
from __future__ import annotations

import json
import os

os.environ.setdefault("SKIP_EXTRA_STARTUP", "true")
os.environ.setdefault("SKIP_DB_INIT", "true")
os.environ.setdefault("ENV", "local")

import pytest

from app.services.lms.exceptions import LMSValidationError
from app.services.lms.mcq_utils import options_to_json, validate_mcq
from app.services.quiz import display_format_qa as qa
from app.services.quiz.mcq_converter import mcq_to_question_fields
from app.services.quiz.models import MCQQuestion

Q13 = ["$\\sqrt{a}$", "$\\frac{1}{\\sqrt{a}}$", "$\\frac{1}{a}$", "a"]


def _mcq(texts, **kw):
    return MCQQuestion(
        question_text="If a > 0, then √a / a = ?",
        options=[{"label": lab, "text": t} for lab, t in zip("ABCD", texts)],
        correct_option_label="B",
        conversion_confidence=0.9,
        **{"preserve_option_order": True, **kw},
    )


def _review(monkeypatch, texts):
    reply = qa.DisplayReviewedBatch(
        questions=[
            qa.DisplayReviewedQuestion(
                index=0,
                question_text="If a > 0, then √a / a = ?",
                options=[{"label": lab, "text": t} for lab, t in zip("ABCD", texts)],
            )
        ]
    )
    monkeypatch.setattr("app.utils.llm_factory.get_chat_model", lambda **_: None)
    monkeypatch.setattr(qa, "invoke_structured", lambda *_: reply)


@pytest.mark.parametrize("letter", ["a", "$a$"])
def test_q13_survives_review_and_save(monkeypatch, letter):
    _review(monkeypatch, Q13)  # the reviewer strips the dollars: "$a$" -> "a"
    mcq = qa.review_mcqs_for_display([_mcq([*Q13[:3], letter])])[0]
    fields = mcq_to_question_fields(mcq)
    saved = json.loads(options_to_json(fields["options"], fields["correct_option_index"]))
    assert saved[3]["text"] == "$a$"
    assert fields["correct_option_index"] == 1


def test_reviewer_reply_of_labels_keeps_paper_text(monkeypatch):
    _review(monkeypatch, ["A", "B", "C", "D"])
    mcq = qa.review_mcqs_for_display([_mcq(["12", "15", "18", "20"])])[0]
    assert [o.text for o in mcq.options] == ["12", "15", "18", "20"]


def test_letter_answer_survives_shuffle():
    for _ in range(20):
        fields = mcq_to_question_fields(_mcq(Q13, preserve_option_order=False))
        options_to_json(fields["options"], fields["correct_option_index"])


def test_teacher_typed_letter_is_accepted():
    validate_mcq(["2a", "a^2", "1", "a"], 3)
    assert json.loads(options_to_json(["2a", "a^2", "1", "a"], 3))[3]["text"] == "$a$"


@pytest.mark.parametrize(
    "texts", [["A", "B", "C", "D"], ["b", "a", "d", "c"], ["12", "15", "18", "D"], ["12", "B.", "18", "20"]]
)
def test_missing_option_text_is_still_rejected(texts):
    with pytest.raises(LMSValidationError):
        validate_mcq(texts, 0)
    with pytest.raises(ValueError):
        _mcq(texts)


def test_failed_save_removes_its_questions(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.models.lms_models import AssessmentQuestion, Question, QuestionFigure
    from app.services.quiz import pipeline

    engine = create_engine("sqlite://")
    for model in (Question, AssessmentQuestion, QuestionFigure):
        model.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    rows = [
        Question(created_by=1, question_text=f"q{i}", options_json="[]", correct_option_index=0)
        for i in range(3)
    ]
    db.add_all(rows)
    db.commit()
    keep, *drop = [r.id for r in rows]
    monkeypatch.setattr(pipeline, "get_db", lambda: db)
    pipeline._discard_saved_questions(drop)
    assert [q.id for q in db.query(Question)] == [keep]
