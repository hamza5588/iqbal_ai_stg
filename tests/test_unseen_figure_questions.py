"""Practice questions never ask about a picture the student cannot see."""
import pytest

from app.services.quiz.diagnostic_generator import _CONTENT_MCQ_PROMPT, refers_to_unseen_figure
from app.utils.graph_blocks import finalize_graphs, hide_graph_points


@pytest.mark.parametrize("text", [
    "Which transformation of f(x)=x^2 produces the function g(x) shown in the graph?",
    "What is the vertex of the parabola g shown in Figure 7?",
    "Using the point (0, -1) on the graph, what is the stretch factor a?",
    "According to the table of values, what is f(2)?",
    "In the diagram, which resistor carries the most current?",
    "Read the slope from the graph below.",
])
def test_questions_that_need_a_hidden_picture(text):
    assert refers_to_unseen_figure(text)


@pytest.mark.parametrize("text", [
    "Which of the following points lies on the graph of f(x) = 3x^2 + 5x - 2?",
    "What does a horizontal line on a position-time graph indicate?",
    "A graph of y = x^2 opens which way?",
    "In the graph of y = 2x, what is the slope?",
    "What is the y-intercept of f(x) = 3x^2 + 5x - 2?",
])
def test_self_contained_questions_are_kept(text):
    assert not refers_to_unseen_figure(text)


def test_the_generator_is_told_the_student_sees_no_pages():
    assert "never the PDF pages" in _CONTENT_MCQ_PROMPT


def test_an_unanswered_question_gets_the_curve_without_its_points():
    reply = finalize_graphs('```graph\n{"functions": ["x^2 - 4"]}\n```', "graph bana do")
    assert '"(2, 0)"' in reply
    hidden = hide_graph_points(reply)
    assert '"points":[]' in hidden and "(2, 0)" not in hidden
