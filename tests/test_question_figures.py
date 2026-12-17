"""Graphs and diagrams printed in a quiz PDF reach their own question, and only that one."""
import os
import tempfile

if "iqbalai_local.db" in os.environ.get("DATABASE_URL", "iqbalai_local.db"):
    os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "figures.db").replace("\\", "/")

import pymupdf  # noqa: E402
import pytest  # noqa: E402

from app.services.quiz import figure_extractor as fx  # noqa: E402
from app.services.quiz import hybrid_mcq_extractor as hx  # noqa: E402
from app.services.quiz import hybrid_vision_pipeline as vision  # noqa: E402

STEMS = {
    1: "The graph of f is shown. What are its roots?",
    2: "What is the discriminant of the equation?",
    3: "Which of the following is the graph of the parabola?",
}


def _parabola(page, x, y, size=100):
    page.draw_line((x, y + size / 2), (x + size, y + size / 2))
    page.draw_line((x + size / 2, y), (x + size / 2, y + size))
    page.draw_polyline([(x + i, y + (i - size / 2) ** 2 / 30) for i in range(0, size + 1, 5)], color=(0, 0, 1))


def _quiz_pdf():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 60), "Q1. " + STEMS[1])
    _parabola(page, 70, 80)
    for i, text in enumerate(["A) 1 and 2", "B) 3 and 4", "C) 5 and 6", "D) none"]):
        page.insert_text((60, 210 + 16 * i), text)
    page.insert_text((50, 300), "Q2. " + STEMS[2])
    page.draw_rect((50, 310, 400, 380))  # a frame around text is not a figure
    page.insert_text((60, 330), "Remember that the discriminant tells the nature of roots")
    page.insert_text((60, 350), "Write your answer in the box and show all working here")
    for i, text in enumerate(["A) 1", "B) 25", "C) 49", "D) 7"]):
        page.insert_text((60, 400 + 16 * i), text)
    page = doc.new_page()
    page.insert_text((50, 60), "Q3. " + STEMS[3])
    for i, letter in enumerate("ABCD"):
        x, y = 70 + (i % 2) * 200, 80 + (i // 2) * 130
        page.insert_text((x - 18, y + 10), letter + ")")
        _parabola(page, x, y)
    page.insert_text((50, 420), "Answer Key")
    for i, row in enumerate(["1. A", "2. B", "3. C"]):
        page.insert_text((50, 440 + 16 * i), row)
    _parabola(page, 300, 450)  # after the key: belongs to no question
    return doc.tobytes()


def test_each_figure_goes_to_its_question():
    warnings = []
    figures = fx.extract_question_figures(_quiz_pdf(), STEMS, warnings)
    assert sorted(figures) == [1, 3]
    assert len(figures[1]) == 1 and not figures[1][0].holds_options and figures[1][0].page == 1
    assert len(figures[3]) == 1 and figures[3][0].holds_options and figures[3][0].page == 2
    assert figures[1][0].png.startswith(b"\x89PNG")
    assert warnings == []


def test_unmatched_figure_is_asked_about_not_guessed(monkeypatch):
    doc = pymupdf.open()
    _parabola(doc.new_page(), 70, 80)
    asked = []
    monkeypatch.setattr(fx, "_match_boxes", lambda page, rects, numbers: asked.append(len(rects)) or [
        fx._MarkedPicture(box=1, is_picture=True, question_no=99, options_are_pictures=False)
    ])
    assert fx.extract_question_figures(doc.tobytes(), STEMS) == {}
    assert asked == [1]


def test_scanned_page_uses_ink_position_and_model_naming(monkeypatch):
    source = pymupdf.open(stream=_quiz_pdf(), filetype="pdf")
    scan = pymupdf.open()
    page = scan.new_page()
    page.insert_image(page.rect, stream=source[0].get_pixmap(dpi=150).tobytes("png"))
    monkeypatch.setattr(fx, "_match_boxes", lambda page, rects, numbers: [
        fx._MarkedPicture(box=i, is_picture=rect.width < 150, question_no=1, options_are_pictures=False)
        for i, rect in enumerate(rects, start=1)
    ])
    figures = fx.extract_question_figures(scan.tobytes(), STEMS)
    assert list(figures) == [1] and len(figures[1]) == 1


def test_picture_options_are_named_and_figures_travel_with_the_question(monkeypatch):
    def mcq(number, texts):
        return vision.MCQ(
            question_no=number, question=STEMS[number], correct_answer="B",
            options=[vision.MCQOption(label=label, text=text) for label, text in zip("ABCD", texts)],
        )

    result = vision.QuizExtraction(total_questions=2, questions=[
        mcq(1, ["1", "2", "3", "4"]), mcq(3, ["", "", "[graph]", "Curve opening down"]),
    ])
    monkeypatch.setattr(vision, "extract_mcqs", lambda path: result)
    questions, numbers, *_ = hx.extract_mcqs_hybrid_vision(_quiz_pdf())
    assert numbers == [1, 3]
    assert [o.text for o in questions[1].options] == ["Graph A", "Graph B", "Graph C", "Graph D"]
    assert len(questions[0]._figures) == 1 and len(questions[0].model_copy(update={})._figures) == 1
    assert "figures" not in questions[0].model_json_schema()["properties"]


def test_figure_failure_never_loses_the_quiz(monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("bad drawing")

    monkeypatch.setattr(hx, "extract_question_figures", boom)
    warnings = []
    assert hx._question_figures(b"", [], warnings) == {} and warnings


@pytest.mark.parametrize("stem, expected", [
    ("The graph of f is shown below. Find f(2).", True), ("From the figure, find x.", True),
    ("Find the discriminant of the equation.", False), ("The graph of a linear equation is a:", False),
])
def test_refers_to_figure(stem, expected):
    assert fx.refers_to_figure(stem) is expected
