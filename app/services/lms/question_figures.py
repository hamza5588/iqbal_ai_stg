"""Graphs and diagrams that belong to quiz questions (table ``question_figures``)."""
from __future__ import annotations

import uuid
from typing import Iterable, List, Optional

from app.models.lms_models import Question, QuestionFigure
from app.services.lms.exceptions import LMSNotFoundError
from app.utils.db import get_db


def save_figures(question_id: int, figures: Iterable) -> int:
    """Store pictures cut out by ``figure_extractor`` with their question."""
    db = get_db()
    count = 0
    for order, figure in enumerate(figures or []):
        db.add(
            QuestionFigure(
                question_id=question_id,
                public_key=uuid.uuid4().hex,
                sort_order=order,
                source_page=figure.page,
                width=figure.width,
                height=figure.height,
                png=figure.png,
            )
        )
        count += 1
    if count:
        db.commit()
    return count


def figures_payload(question: Question) -> List[dict]:
    """What the browser needs to show a question's pictures; the bytes are fetched by address."""
    return [
        {
            "id": f.id,
            "url": f"/api/lms/question-figures/{f.public_key}.png",
            "width": f.width,
            "height": f.height,
        }
        for f in question.figures
    ]


def figure_png(public_key: str) -> Optional[bytes]:
    row = get_db().query(QuestionFigure).filter(QuestionFigure.public_key == public_key).first()
    return bytes(row.png) if row else None


def delete_figure(question_id: int, figure_id: int) -> None:
    db = get_db()
    row = (
        db.query(QuestionFigure)
        .filter(QuestionFigure.id == figure_id, QuestionFigure.question_id == question_id)
        .first()
    )
    if not row:
        raise LMSNotFoundError("Picture not found")
    db.delete(row)
    db.commit()
