"""Graphs in chat answers: the app, not the model, works out everything that is drawn."""
import json

import pytest

from app.utils.graph_blocks import GraphError, build_graph, finalize_graphs, graph_requested, strip_graph_blocks


def _labels(*equations, kind=None):
    g = build_graph({"functions": list(equations)})
    return {p["label"] for p in g["points"] if kind is None or p["kind"] == kind}


def _blocks(text):
    return [json.loads(part.split("```")[0]) for part in text.split("```graph\n")[1:]]


@pytest.mark.parametrize("equation, intercepts", [
    ("x^2 - 18x + 32", {"(2, 0)", "(16, 0)"}),
    ("y = x^2 - 2x - 15", {"(-3, 0)", "(5, 0)"}),
    ("x² + 6x + 9", {"(-3, 0)"}),
    ("x^2 + 2x + 4", set()),
    (r"$y = \frac{1}{2}x^{2} - 2$", {"(-2, 0)", "(2, 0)"}),
    ("x^3 - 3x + 2", {"(-2, 0)", "(1, 0)", "(0, 2)"}),
    ("192 = 4x^2 - 72x + 320", {"(2, 0)", "(16, 0)"}),
    ("f(x) = |x - 2|", {"(2, 0)", "(0, 2)"}),
])
def test_intercepts_are_worked_out(equation, intercepts):
    assert _labels(equation, kind="intercept") == intercepts


def test_simultaneous_equations_mark_their_solutions():
    assert _labels("x + y = 6", "x^2 + y^2 = 20", kind="crossing") == {"(2, 4)", "(4, 2)"}
    assert _labels("y = 2x + 1", "y = x^2 - 2", kind="crossing") == {"(-1, -1)", "(3, 7)"}


@pytest.mark.parametrize("bad", [
    "ax^2 + bx + c", "__import__('os').system('x')", "9^9^9^9x", "x^2 + y^2 = -4", "sqrt(-1-x^2)",
    "", "x" * 500, "(" * 100 + "x", "x +", "alert(1)",
])
def test_undrawable_text_is_refused(bad):
    with pytest.raises((GraphError, IndexError)):
        build_graph({"functions": [bad]})
    reply = finalize_graphs("Answer text.\n```graph\n" + json.dumps({"functions": [bad]}) + "\n```", "q")
    assert reply == "Answer text."


def test_block_is_completed_and_text_kept():
    out = finalize_graphs('Before\n```graph\n{"functions": ["\\frac{1}{2}x + 1"]}\n```\nAfter', "q")
    assert out.startswith("Before") and out.endswith("After")
    assert _blocks(out)[0]["curves"][0]["label"] == "y = (1/2)x + 1"


def test_cut_off_block_never_reaches_the_screen():
    assert finalize_graphs('Text\n```graph\n{"functions": ["x', "graph banao") == "Text"


def test_missing_graph_is_added_only_when_asked():
    reply = "The roots of $y = x^2 + 2x - 15$ are 3 and -5."
    assert len(_blocks(finalize_graphs(reply, "is ka graph bana do"))) == 1
    assert finalize_graphs(reply, "solve it") == reply
    assert finalize_graphs(reply, "graph", allow_added=False) == reply


def test_system_in_the_request_becomes_one_graph():
    out = _blocks(finalize_graphs("x = 2 or x = 4", "x+y=6 aur x^2+y^2=20 ko graph se solve karo"))
    assert len(out) == 1 and len(out[0]["curves"]) == 2
    assert {p["label"] for p in out[0]["points"] if p["kind"] == "crossing"} == {"(2, 4)", "(4, 2)"}


def test_equation_without_equals_zero():
    assert build_graph(["x^2 + y^2 - 20"])["curves"][0]["kind"] == "implicit"


def test_label_of_an_expression_without_equals():
    labels = [c["label"] for c in build_graph(["x^2 + y^2 - 20", "x + y - 6"])["curves"]]
    assert labels == ["x² + y² = 20", "x + y = 6"]


def test_crossings_replace_intercept_labels():
    points = build_graph(["y = 4x^2 - 72x + 320", "y = 192"])["points"]
    assert {(p["x"], p["y"]) for p in points if p["kind"] == "crossing"} == {(2.0, 192.0), (16.0, 192.0)}
    assert not [p for p in points if p["kind"] == "intercept"]


def test_worked_values_are_not_mistaken_for_curves():
    reply = "At x = 2, y = 5 and the table is complete."
    assert finalize_graphs(reply, "graph dikhao") == reply


@pytest.mark.parametrize("text, wanted", [
    ("y = x^2 ka graph bana do", True), ("plot this function", True), ("گراف بنائیں", True),
    ("sketch the curve", True), ("explain paragraph 2", False), ("geography notes", False), ("draw a plan", False),
])
def test_request_words(text, wanted):
    assert graph_requested(text) is wanted


def test_lessons_lose_blocks_but_not_code():
    lesson = "# Lesson\n\n```graph\n{\"v\":1}\n```\n\n```python\nprint(1)\n```"
    assert strip_graph_blocks(lesson) == "# Lesson\n\n```python\nprint(1)\n```"
