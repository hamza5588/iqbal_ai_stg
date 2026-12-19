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


# ---------------------------------------------------------------- physics and other variables

def _graph(*equations, **extra):
    return build_graph({"functions": list(equations), **extra})


def test_a_graph_against_time_keeps_its_letters_and_starts_at_zero():
    g = _graph("h(t) = -16t^2 + 80t + 40")
    assert g["axes"] == ["t", "h"]
    assert g["curves"][0]["label"] == "h(t) = −16t² + 80t + 40"
    assert g["domain"][0] == 0
    labels = {p["label"] for p in g["points"]}
    assert {"(2.5, 140)", "(0, 40)", "(5.46, 0)"} <= labels
    assert not any(p["x"] < 0 for p in g["points"])  # the root at t = -0.46 is not a time


@pytest.mark.parametrize("equation, axes", [
    ("-16*t^2 + 80*t + 40", ["t", "y"]),
    ("x(t) = 2 + 3t", ["t", "x"]),
    ("v = 2t", ["t", "v"]),
    ("I = V/10", ["V", "I"]),
])
def test_other_letters_are_read(equation, axes):
    assert _graph(equation)["axes"] == axes


@pytest.mark.parametrize("equation", ["y = 2x + 1", "f(x) = x^2", "x = 3", "x^2 + y^2 = 25", "x + y - 6"])
def test_plain_x_y_graphs_have_no_axis_names(equation):
    assert "axes" not in _graph(equation)


def test_a_given_domain_limits_the_curve_and_its_points():
    g = _graph("x^3", "y = 4x", domain=[0, 2])
    assert g["domain"] == [0, 2]
    assert {p["label"] for p in g["points"]} == {"(0, 0)", "(2, 8)"}
    assert g["window"][0] < 0 < 2 < g["window"][2] < 2.5


@pytest.mark.parametrize("bad", [[5, 1], [0], ["a", 2], [0, float("inf")], "0-5"])
def test_an_unusable_domain_is_ignored(bad):
    assert "domain" not in _graph("x^2 - 4", domain=bad)


def test_a_fast_wave_is_shown_as_two_cycles():
    g = _graph("v(t) = 170 sin(377t)")
    assert g["domain"] == pytest.approx([0, 4 * 3.14159265 / 377], rel=1e-4)
    assert [p["label"] for p in g["points"]][:3] == ["(0, 0)", "(0.0083, 0)", "(0.017, 0)"]


def test_hills_and_valleys_of_a_cubic_are_marked():
    assert _labels("x^3 - 3x^2 - 9x + 1", "y = 0", kind="turning") == {"(-1, 6)", "(3, -26)"}
    assert _labels("x^3", kind="turning") == set()  # levels off at 0 without turning


def test_y_equals_zero_does_not_become_a_curve():
    assert [c["label"] for c in _graph("x^2 - 4", "y = 0")["curves"]] == ["y = x² − 4"]


def test_a_graph_asked_for_with_other_letters_is_added_under_the_empty_heading():
    reply = "**Graph**\n\n**Maximum height**\n\n140 feet"
    out = finalize_graphs(reply, "ball ki height (h(t) = -16t^2 + 80t + 40) ka graph bana do")
    graph = _blocks(out)
    assert graph and graph[0]["axes"] == ["t", "h"]
    assert out.index("```graph") < out.index("**Maximum height**")


def test_the_duration_in_the_question_sets_the_time_axis():
    out = finalize_graphs('```graph\n{"functions": ["v(t) = 2t"]}\n```', "A car accelerates at 2 m/s^2 for 10 s. Draw its v-t graph.")
    assert _blocks(out)[0]["domain"] == [0, 10]
    plain = finalize_graphs('```graph\n{"functions": ["x^2"]}\n```', "draw y = x^2 for 10 s")
    assert "domain" not in _blocks(plain)[0]  # only a graph against time takes it


def test_the_peak_of_a_resonance_curve_is_marked():
    g = _graph("I(f) = 10 / sqrt(2^2 + (2 pi f 0.006 - 1/(2 pi f 0.003))^2)", domain=[20, 60])
    assert [(p["label"], p["kind"]) for p in g["points"]] == [("(37.51, 5)", "turning")]
    assert g["axes"] == ["f", "I"]


def test_curves_of_very_different_size_get_a_picture_each():
    out = finalize_graphs(
        '```graph\n{"functions": ["v(t) = 170 sin(377t)", "i(t) = -0.45 cos(377t)"], "domain": [0, 0.0333]}\n```',
        "show voltage and current",
    )
    graphs = _blocks(out)
    assert [g["curves"][0]["label"] for g in graphs] == ["v(t) = 170 sin(377t)", "i(t) = −0.45 cos(377t)"]
    assert all(g["domain"] == [0, 0.0333] for g in graphs)


def test_curves_that_cross_stay_together_whatever_their_size():
    out = finalize_graphs('```graph\n{"functions": ["y = 4x^2 - 72x + 320", "y = 1"]}\n```', "graph")
    assert len(_blocks(out)) == 1


def test_the_graph_rules_state_the_phase_of_a_lagging_current():
    from app.utils.graph_blocks import GRAPH_PROMPT

    assert "LAGS by 90 degrees is i = -I cos(wt)" in GRAPH_PROMPT


@pytest.mark.parametrize("domain, expected", [("[0, 2*pi]", [0, 6.28319]), ("[0, 4*pi/377]", [0, 0.0333325])])
def test_a_range_written_as_maths_is_worked_out(domain, expected):
    body = '{\n  "functions": ["v(t) = sin(t)", "i(t) = -cos(t)"],\n  "domain": ' + domain + "\n}"
    graphs = _blocks(finalize_graphs(f"```graph\n{body}\n```", "graph"))
    assert graphs and graphs[0]["domain"] == pytest.approx(expected, rel=1e-4)


def test_comments_and_trailing_commas_in_a_block_are_tolerated():
    body = ('{\n  "functions": [\n    "v(t) = sin(t)",          // voltage (peak = 1)\n'
            '    "i(t) = -cos(t)",          // current lagging by 90°\n  ],\n  "domain": [0, 2*pi]\n}')
    graphs = _blocks(finalize_graphs(f"```graph\n{body}\n```", "graph"))
    assert [c["label"] for c in graphs[0]["curves"]] == ["v(t) = sin(t)", "i(t) = −cos(t)"]


def test_pi_symbol_is_read():
    from app.utils.graph_blocks import finalize_graphs

    out = finalize_graphs('```graph\n{"functions": ["v_L(t) = 12 sin(439.8t + π/2)", "v(t) = 10 sin(2π·70 t)"], "domain": [0, 0.03]}\n```', "q")
    assert "```graph" in out and "dropped" not in out


def test_identical_curves_get_no_crossing_marks():
    import json, re
    from app.utils.graph_blocks import finalize_graphs

    out = finalize_graphs('```graph\n{"functions": ["v_s(t) = sin(t)", "v_R(t) = sin(t)"], "domain": [0, 6.28]}\n```', "q")
    spec = json.loads(re.search(r"```graph\n(.*?)```", out, re.S).group(1))
    assert not [p for p in spec["points"] if p["kind"] == "crossing"]
