"""A real Unit 2 paper: the page reader had every symbol right, the display review dropped them."""
import pytest

from app.services.quiz import display_format_qa as qa
from app.services.quiz.math_text import tidy_extracted_blanks
from app.services.quiz.models import MCQOption, MCQQuestion


@pytest.mark.parametrize("raw, expected", [
    (r"$(2i)(-3i) = _________", "$(2i)(-3i) =$ _________"),
    (r"$2^{-4} = \underline{\quad\quad\quad\quad}$", "$2^{-4} =$ _________"),
    (r"The radical form of $(2x+5)^{2/3}$ is \underline{\quad\quad}$", "The radical form of $(2x+5)^{2/3}$ is _________"),
    (r"If $a < b$ and $c < 0$, then _________", "If $a < b$ and $c < 0$, then _________"),
    (r"$x + ____ = 5$.", "$x +$ _________ $= 5$."),
    (r"_________ is the additive inverse of $\sqrt{3}$", r"_________ is the additive inverse of $\sqrt{3}$"),
    ("No blank here $x_1$", "No blank here $x_1$"),
])
def test_blanks_never_break_the_math_around_them(raw, expected):
    assert tidy_extracted_blanks(raw) == expected


def _review(monkeypatch, stem, options, reviewed_stem, reviewed_options):
    reviewed = qa.DisplayReviewedBatch(questions=[qa.DisplayReviewedQuestion(
        index=0, question_text=reviewed_stem,
        options=[qa.DisplayReviewedOption(label=c, text=t) for c, t in zip("ABCD", reviewed_options)])])
    monkeypatch.setattr("app.utils.llm_factory.get_chat_model", lambda **k: None)
    monkeypatch.setattr(qa, "invoke_structured", lambda *a, **k: reviewed)
    return qa.review_mcqs_for_display([MCQQuestion(
        question_text=stem, options=[MCQOption(label=c, text=t) for c, t in zip("ABCD", options)],
        correct_option_label="D", conversion_confidence=0.9)])[0]


def test_reviewer_can_not_drop_symbols(monkeypatch):
    mcq = _review(monkeypatch, r"$\frac{7^6}{7^4} =$ _________", ["$-9$", r"$\sqrt{36}$", r"$\pi$", r"$\frac{5}{7}$"],
                  r"\(7^\frac{6}{7}^4 =\) ______", ["-9", "36", "$$", "5/7"])
    assert mcq.question_text == r"$\frac{7^6}{7^4} =$ _________"
    assert [o.text for o in mcq.options] == ["$-9$", r"$\sqrt{36}$", r"$\pi$", r"$\frac{5}{7}$"]


def test_reviewer_still_cleans_plain_text(monkeypatch):
    mcq = _review(monkeypatch, "Which num ber is even?", ["1", "3", "5", "4"], "Which number is even?", ["1", "3", "5", "4"])
    assert mcq.question_text == "Which number is even?"
