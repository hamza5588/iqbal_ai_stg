"""Browser math formatter (static/lms/lms-core.js) regressions from the DIL review.

The tutor wrote "3⁴ = 81" and students saw "34 = 81": Unicode NFKC ran before the
superscript conversion. Runs the real lms-core.js under Node.
"""
import json
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
CORE = ROOT / "static" / "lms" / "lms-core.js"

RUNNER = r"""
const vm = require('vm'), fs = require('fs');
const ctx = {}; ctx.window = ctx;
ctx.document = { addEventListener() {}, createElement() { return { style: {}, appendChild() {}, setAttribute() {} }; },
  head: { appendChild() {} }, body: { appendChild() {} }, querySelector() { return null; }, getElementById() { return null; } };
ctx.navigator = { userAgent: '' }; ctx.localStorage = { getItem() { return null; }, setItem() {} };
vm.createContext(ctx); vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
const cases = JSON.parse(fs.readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(cases.map(c => ctx.lmsPrepareMathText(c, false))));
"""

CASES = {
    # Unicode superscripts keep their exponent (number and letter bases).
    "Which logarithmic statement is equivalent to 3⁴ = 81?": "Which logarithmic statement is equivalent to $3^{4} = 81$?",
    "Try 2⁵ = 32 and x² + 5x + 6.": "Try $2^{5} = 32$ and $x^{2} + 5x + 6$.",
    "then square it: 5² = 25.": "then square it: $5^{2} = 25$.",
    "(a+ b)³": "$(a+ b)^{3}$",
    "Convert 5.24 × 10⁻⁴ into decimal notation:": "Convert $5.24 \\times 10^{-4}$ into decimal notation:",
    # Plain-text powers on a number stay in one math span.
    "Which logarithmic statement is equivalent to 3^4 = 81?": "Which logarithmic statement is equivalent to $3^4 = 81$?",
    # A sentence starting with a word is not typeset as italic math letters.
    "Use log₂ 32 = 5.": "Use $\\log_{2} 32 = 5$.",
}
UNCHANGED = [  # previously fine - must stay exactly as before
    "AB = CD, BC = DE, and angle B = angle D",
    "x^2 + 5x + 6 = 0",
    "Common logarithms use base 10.",
]


def _run(cases):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    r = subprocess.run([node, "-e", RUNNER, str(CORE)], input=json.dumps(cases), capture_output=True,
                       text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_superscripts_and_number_powers_render_as_math():
    got = _run(list(CASES))
    for (src, want), out in zip(CASES.items(), got):
        assert out == want, (src, out)


def test_previously_correct_strings_unchanged():
    got = _run(UNCHANGED)
    assert "angle $" not in got[0] and "$B = angle" not in got[0]
    assert got[1] == "\\(x^2 + 5x + 6 = 0\\)" or "x^2 + 5x + 6 = 0" in got[1]
    assert got[2] == "Common logarithms use base 10."


BLANKS = {
    # Fill-in blanks stay outside math: inside it TeX reads "_" as a subscript and
    # MathJax shows "Missing open brace for subscript" (Modernage quiz, Q2).
    "(2i)(-3i) = _________": "$(2i)(-3i) =$ _________",
    "\\(2^3 \\times 2^5 = ____\\)": "$2^3 \\times 2^5 =$ ____",
    "$a(b-c) = _________$": "$a(b-c) =$ _________",
    "If a > 0, then \\(a^{-n} =\\) _____": "If a > 0, then $a^{-n} =$ _____",
    "3 and \\(\\frac{1}{3}\\) are _________ of each other.": "3 and $\\frac{1}{3}$ are _________ of each other.",
    "x_1 + x_2": "$x_1 + x_2$",
}


def test_fill_in_blanks_are_kept_out_of_math():
    got = _run(list(BLANKS))
    for (src, want), out in zip(BLANKS.items(), got):
        assert out == want, (src, out)


def test_server_wrap_keeps_fill_in_blanks_out_of_math():
    from app.services.quiz.math_text import pull_blanks_out_of_math, wrap_for_mathjax

    assert wrap_for_mathjax("\\(2^3 \\times 2^5 = ____\\)") == "\\(2^3 \\times 2^5 =\\) ____"
    assert wrap_for_mathjax("$a(b-c) = _________$") == "$a(b-c) =$ _________"
    assert pull_blanks_out_of_math("\\[x = ____\\] and $$y=___$$") == "\\[x =\\] ____ and $$y=$$___"
    assert pull_blanks_out_of_math("$x_1 + x_2$") == "$x_1 + x_2$"
