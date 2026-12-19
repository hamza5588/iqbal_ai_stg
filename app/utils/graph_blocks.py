"""Function graphs inside chat answers.

The model only names the equation, in a fenced block::

    ```graph
    {"functions": ["x^2 - 2x - 15"]}
    ```

Everything a student could read off the picture - the curve, x-intercepts, turning
point, crossing points, the visible window - is worked out here, never by the model.
``finalize_graphs`` runs on the finished reply: it checks every block, adds the worked
values, drops blocks that cannot be drawn, and adds a graph when one was asked for but
the model only described it. The browser draws the block with JSXGraph
(static/teacher/js/graph-renderer.js).
"""
from __future__ import annotations

import json
import logging
import math
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

MAX_GRAPHS = 4
MAX_CURVES = 4
MAX_EXPRESSION_CHARS = 160
_MAX_EXPONENT = 20
_MAX_NESTING = 30

GRAPH_PROMPT = """## Graphs (this turn)
The chat can draw graphs. Draw one without being asked: whenever the question is about a graph, figure, chart, curve, waveform or a quantity that changes with another (v-t, x-t, voltage or current against time, a function), the answer MUST include a graph block. For a graph or figure printed in the document, redraw its curves from the equations, values and phases the document gives (for example the source, resistor, inductor and capacitor voltages of an RLC circuit as separate sine curves in one block), and say in one line that it is redrawn from the document. Skip the block only when nothing in the question can be drawn as curves (a circuit schematic, a photo, a table). Put a fenced block where the graph belongs:
```graph
{"functions": ["x^2 - 2x - 15"]}
```
- "functions" holds 1 to 4 equations: "x^2 - 4", "y = 2x + 1", "sin(x)", "sqrt(x)", "abs(x)", "x = 3". Circles and similar curves are allowed as "x^2 + y^2 = 25". Physics and other quantities keep their own letters: "h(t) = -16t^2 + 80t + 40", "v(t) = 2t", "i(t) = 3(1 - e^(-2t))".
- Add "domain": [from, to] when only part of the curve makes sense, for example time from 0, or two cycles of an alternating voltage: {"functions": ["v(t) = 170 sin(377t)"], "domain": [0, 0.0333]}.
- The block is strict JSON with no comments; a range holds plain numbers ([0, 6.28], not [0, 2*pi]). Plain text only inside the strings: no LaTeX, no $ signs, no parameters such as a, b, c, L or tau: put their numbers in. Use the equations of the question or document exactly.
- Put curves that must be compared (simultaneous equations) in one block; use separate blocks for separate questions.
- Check every sign and phase before writing a curve. With v = V sin(wt), a current that LAGS by 90 degrees is i = -I cos(wt) (= I sin(wt - pi/2)); one that LEADS by 90 degrees is i = I cos(wt). A lagging curve is shifted to the RIGHT (its peaks come later). The text must say the same as the curves.
- The app works out and labels intercepts, turning points and crossings. Never draw a graph with text characters, never say you cannot draw, and do not mention the block.
- Do not put graph blocks inside a lesson you are writing or saving."""

_BLOCK_RE = re.compile(r"```[ \t]*graph[ \t]*\r?\n?(.*?)```", re.S | re.I)
_FIGURE_BLOCK_RE = re.compile(r"```[ \t]*figure[ \t]*\r?\n?.*?```", re.S | re.I)
_UNCLOSED_RE = re.compile(r"```[ \t]*graph\b(?:(?!```).)*\Z", re.S | re.I)
# "graph", "plot", "sketch the curve", Roman Urdu "graf", Urdu script.
# Questions about a figure or curves: the graph rules are sent so the model draws
# without being asked; no graph is forced in when it writes none (see finalize_graphs).
_VISUAL_WORD_RE = re.compile(
    r"\b(?:figures?|fig\.|diagrams?|charts?|curves?|waveforms?|waves?|phasors?|sinusoid\w*|"
    r"axes|axis|slope|gradient|intercepts?|vs\.?|versus|against\s+time|function\s+of\s+time)\b",
    re.I,
)


_GRAPH_WORD_RE = re.compile(
    r"\b(?:graph(?:s|ed|ing|ical|ically)?|graf|plot(?:s|ted|ting)?|parabolas?)\b"
    r"|\b(?:draw|sketch)\w*\b[^.\n]{0,40}\b(?:curves?|functions?|lines?|equations?|circles?|y\s*=)"
    r"|گراف",
    re.I,
)


class GraphError(ValueError):
    """The text is not an equation this module can draw."""


# ---------------------------------------------------------------- reading an expression

_SUPERSCRIPTS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻", "0123456789-")
_FUNCTIONS = {
    "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "sqrt": math.sqrt, "abs": abs, "exp": math.exp,
    "ln": math.log, "log": math.log10,
}
_ALIASES = {"arcsin": "asin", "arccos": "acos", "arctan": "atan"}
_TOKEN_RE = re.compile(r"\s*(?:(\d+(?:\.\d+)?|\.\d+)|([A-Za-z]+)|(.))", re.S)


def _plain(text: str) -> str:
    """LaTeX / typed maths -> plain text the parser reads (``\\frac{1}{2}x^{2}`` -> ``((1)/(2))x^(2)``)."""
    s = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁻]+", lambda m: "^(" + m.group(0).translate(_SUPERSCRIPTS) + ")", str(text or ""))
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("−", "-").replace("–", "-").replace("‑", "-").replace("×", "*").replace("·", "*").replace("÷", "/")
    s = s.replace("π", " pi ")  # "sin(377t + π/2)": the model writes the symbol
    s = re.sub(r"\\\(|\\\)|\\\[|\\\]|\$", " ", s)
    s = re.sub(r"\\(?:left|right|displaystyle|,|;|!|:| )", " ", s)
    s = re.sub(r"\\(?:cdot|times)(?![A-Za-z])", "*", s)
    for _ in range(6):
        new = re.sub(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r"((\1)/(\2))", s)
        new = re.sub(r"\\sqrt\s*\{([^{}]*)\}", r"sqrt(\1)", new)
        new = re.sub(r"\^\s*\{([^{}]*)\}", r"^(\1)", new)
        if new == s:
            break
        s = new
    s = re.sub(r"√\s*\(", "sqrt(", s)
    s = re.sub(r"√\s*(\d+(?:\.\d+)?|x)", r"sqrt(\1)", s)
    s = re.sub(r"\|([^|]+)\|", r"abs(\1)", s)
    s = re.sub(r"\\(sin|cos|tan|arcsin|arccos|arctan|ln|log|exp|pi)\b", r" \1 ", s)
    return s.replace("**", "^").strip()


def _tokens(text: str) -> List[Tuple[str, Any]]:
    out: List[Tuple[str, Any]] = []
    for number, word, other in _TOKEN_RE.findall(text):
        if number:
            out.append(("num", float(number)))
        elif word:
            rest = word.lower()
            while rest:
                name = next((n for n in (*_ALIASES, *_FUNCTIONS) if rest.startswith(n)), None)
                if name:
                    out.append(("fn", _ALIASES.get(name, name)))
                    rest = rest[len(name):]
                elif rest.startswith("pi"):
                    out.append(("num", math.pi))
                    rest = rest[2:]
                elif rest[0] in "xy":
                    out.append(("var", rest[0]))
                    rest = rest[1:]
                elif rest == "e":
                    out.append(("num", math.e))
                    rest = ""
                else:
                    raise GraphError(f"unknown name {word!r}")
        elif other in "+-*/^()":
            out.append(("op", other))
        elif other.strip():
            raise GraphError(f"unexpected {other!r}")
    return out


class _Parser:
    """Small recursive-descent parser; multiplication signs may be left out (``2x(x+1)``)."""

    def __init__(self, text: str):
        if len(text) > MAX_EXPRESSION_CHARS:
            raise GraphError("expression too long")
        self.tokens = _tokens(text)
        self.pos = 0
        self.depth = 0

    def parse(self) -> tuple:
        node = self._sum()
        if self.pos != len(self.tokens):
            raise GraphError("unexpected end of expression")
        return node

    def _peek(self) -> Tuple[str, Any]:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else ("end", None)

    def _take(self, op: str) -> bool:
        if self._peek() == ("op", op):
            self.pos += 1
            return True
        return False

    def _sum(self) -> tuple:
        self.depth += 1
        if self.depth > _MAX_NESTING:
            raise GraphError("expression too deep")
        node = self._product()
        while True:
            if self._take("+"):
                node = ("+", node, self._product())
            elif self._take("-"):
                node = ("-", node, self._product())
            else:
                self.depth -= 1
                return node

    def _product(self) -> tuple:
        node = self._unary()
        while True:
            if self._take("*"):
                node = ("*", node, self._unary())
            elif self._take("/"):
                node = ("/", node, self._unary())
            elif self._peek()[0] in ("num", "var", "fn") or self._peek() == ("op", "("):
                node = ("*", node, self._power())
            else:
                return node

    def _unary(self) -> tuple:
        sign = 1
        while True:
            if self._take("-"):
                sign = -sign
            elif not self._take("+"):
                break
        node = self._power()
        return ("*", ("num", -1.0), node) if sign < 0 else node

    def _power(self) -> tuple:
        base = self._atom()
        if not self._take("^"):
            return base
        negative = self._take("-")
        exponent = self._power()
        if negative:
            exponent = ("*", ("num", -1.0), exponent)
        return ("^", base, exponent)

    def _atom(self) -> tuple:
        kind, value = self._peek()
        self.pos += 1
        if kind in ("num", "var"):
            return (kind, value)
        if kind == "fn":
            if self._take("("):
                arg = self._sum()
                if not self._take(")"):
                    raise GraphError("missing )")
                return ("fn", value, arg)
            return ("fn", value, self._power())  # "sin x"
        if (kind, value) == ("op", "("):
            node = self._sum()
            if not self._take(")"):
                raise GraphError("missing )")
            return node
        raise GraphError("incomplete expression")


def _parse(text: str) -> tuple:
    return _Parser(text).parse()


def _evaluate(node: tuple, x: float, y: float = 0.0) -> float:
    kind = node[0]
    if kind == "num":
        return node[1]
    if kind == "var":
        return x if node[1] == "x" else y
    if kind == "fn":
        return float(_FUNCTIONS[node[1]](_evaluate(node[2], x, y)))
    a, b = _evaluate(node[1], x, y), _evaluate(node[2], x, y)
    if kind == "+":
        return a + b
    if kind == "-":
        return a - b
    if kind == "*":
        return a * b
    if kind == "/":
        return a / b
    if abs(b) > _MAX_EXPONENT and abs(a) > 1:
        raise OverflowError("exponent too large")
    result = a ** b
    if isinstance(result, complex):
        raise ValueError("not a real number")
    return float(result)


def _value(node: tuple, x: float, y: float = 0.0) -> Optional[float]:
    try:
        v = _evaluate(node, x, y)
    except (ValueError, ZeroDivisionError, OverflowError):
        return None
    return v if math.isfinite(v) and abs(v) < 1e9 else None


def _uses(node: tuple, var: str) -> bool:
    if node[0] == "var":
        return node[1] == var
    return any(_uses(part, var) for part in node[1:] if isinstance(part, tuple))


def _num_text(value: float) -> str:
    return str(int(value)) if float(value).is_integer() and abs(value) < 1e15 else repr(round(value, 10))


def _script(node: tuple) -> str:
    """The expression in JSXGraph's own formula language; every product is written out."""
    kind = node[0]
    if kind == "num":
        text = _num_text(node[1])
        return f"({text})" if node[1] < 0 else text
    if kind == "var":
        return node[1]
    if kind == "fn":
        inner = _script(node[2])
        return f"(ln({inner})/ln(10))" if node[1] == "log" else f"{node[1]}({inner})"
    return f"({_script(node[1])}{kind}{_script(node[2])})"


# ---------------------------------------------------------------- polynomials in x and y

_Poly = Dict[Tuple[int, int], float]


def _poly(node: tuple) -> Optional[_Poly]:
    """{(power of x, power of y): coefficient}, or None when not a polynomial."""
    kind = node[0]
    if kind == "num":
        return {(0, 0): node[1]}
    if kind == "var":
        return {(1, 0): 1.0} if node[1] == "x" else {(0, 1): 1.0}
    if kind == "fn":
        return None
    a, b = _poly(node[1]), _poly(node[2])
    if a is None or b is None:
        return None
    if kind in "+-":
        out = dict(a)
        for key, c in b.items():
            out[key] = out.get(key, 0.0) + (c if kind == "+" else -c)
        return out
    if kind == "*":
        return _poly_mul(a, b)
    constant = b.get((0, 0), 0.0) if all(k == (0, 0) or not c for k, c in b.items()) else None
    if constant is None:
        return None
    if kind == "/":
        return {k: c / constant for k, c in a.items()} if constant else None
    if constant != int(constant) or not 0 <= constant <= 8:
        return None
    out = {(0, 0): 1.0}
    for _ in range(int(constant)):
        out = _poly_mul(out, a)
    return out


def _poly_mul(a: _Poly, b: _Poly) -> _Poly:
    out: _Poly = {}
    for (i, j), c in a.items():
        for (k, m), d in b.items():
            out[(i + k, j + m)] = out.get((i + k, j + m), 0.0) + c * d
    return out


def _real_roots(coefficients: List[float]) -> List[float]:
    """Real roots, highest power first; a repeated root is returned once."""
    import numpy as np

    while coefficients and abs(coefficients[0]) < 1e-12:
        coefficients = coefficients[1:]
    if len(coefficients) < 2:
        return []
    if len(coefficients) == 3:
        a, b, c = coefficients
        d = b * b - 4 * a * c
        if abs(d) < 1e-9 * max(1.0, b * b):
            return [_tidy(-b / (2 * a))]
        if d < 0:
            return []
        return sorted(_tidy((-b + s * math.sqrt(d)) / (2 * a)) for s in (-1, 1))
    roots: List[float] = []
    for r in np.roots(coefficients):
        # A repeated root comes back as close complex pairs, hence the loose tolerance.
        if abs(r.imag) < 1e-4 * max(1.0, abs(r)):
            value = _tidy(float(r.real), 1e-4)
            if not any(abs(value - other) < 1e-3 for other in roots):
                roots.append(value)
    return sorted(roots)


def _tidy(value: float, tolerance: float = 1e-9) -> float:
    nearest = round(value)
    return float(nearest) if abs(value - nearest) < tolerance else value


def _x_coefficients(poly: _Poly) -> List[float]:
    degree = max((i for (i, j), c in poly.items() if c), default=0)
    return [poly.get((d, 0), 0.0) for d in range(degree, -1, -1)]


def _scan_roots(node: tuple, lo: float, hi: float, steps: int = 1200) -> List[float]:
    """x-intercepts of a non-polynomial inside the window, by sign change and bisection."""
    found: List[float] = []

    def add(x: float) -> None:
        x = _tidy(x, 1e-6)
        if not any(abs(x - other) < 1e-4 for other in found):
            found.append(x)

    previous: Optional[Tuple[float, float]] = None
    for i in range(steps + 1):
        x = lo + (hi - lo) * i / steps
        v = _value(node, x)
        if v is None:
            previous = None
            continue
        if abs(v) < 1e-9:
            add(x)
        elif previous and previous[1] * v < 0:
            a, b, fa = previous[0], x, previous[1]
            for _ in range(60):
                mid = (a + b) / 2
                fm = _value(node, mid)
                if fm is None:
                    break
                if fa * fm <= 0:
                    b = mid
                else:
                    a, fa = mid, fm
            at = _value(node, (a + b) / 2)
            if at is not None and abs(at) < 1e-3:  # a jump such as tan(x) is not an intercept
                add((a + b) / 2)
        previous = (x, v) if abs(v) >= 1e-9 else None
    return sorted(found)


# ---------------------------------------------------------------- one curve

_KNOWN_WORDS = {*_FUNCTIONS, *_ALIASES, "pi", "e"}
_NAMED_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_]{0,3})\s*(?:\(\s*([A-Za-z])\s*\))?\s*=\s*(.+)$", re.S)


def _free_letters(body: str) -> set:
    return {run for run in re.findall(r"[A-Za-z]+", body) if run.lower() not in _KNOWN_WORDS}


def _standardise(text: str) -> Tuple[str, str, str]:
    """The equation in x and y, and the names of its axes.

    ``h(t) = -16t^2 + 80t`` -> ``("y = -16x^2 + 80x", "t", "h")``; ``x = 2 + 3t`` -> ``("y = 2 + 3x", "t", "x")``;
    an equation already in x and y comes back as it was.
    """
    source = _plain(text)
    m = _NAMED_RE.match(source)
    if m:
        name, var, body = m.group(1), m.group(2), m.group(3)
        letters = _free_letters(body)
        if name.lower() in _KNOWN_WORDS or len(letters) > 1 or (var and letters - {var}):
            return source, "x", "y"
        var = var or next(iter(letters), None)
        if not var or (var in ("x", "y") and name in ("x", "y")) or var == "y":
            return source, "x", "y"
        # f(x) is drawn against y as usual; h(t), v(t) keep their names on the axes.
        y_name = "y" if var == "x" and name.lower() in ("f", "g", "h", "p", "y") else name
        return "y = " + re.sub(r"[A-Za-z]+", lambda w: "x" if w.group(0) == var else w.group(0), body), var, y_name
    letters = _free_letters(source)
    if "=" not in source and len(letters) == 1 and not letters & {"x", "y", "X", "Y"}:
        var = next(iter(letters))
        if len(var) == 1:
            return re.sub(r"[A-Za-z]+", lambda w: "x" if w.group(0) == var else w.group(0), source), var, "y"
    return source, "x", "y"


def _curve(text: str) -> Dict[str, Any]:
    """Read one equation. ``kind``: function (y = f(x)), vertical (x = c) or implicit (F(x, y) = 0)."""
    source, x_name, y_name = _standardise(text)
    curve = _read_curve(source)
    curve["axes"] = (x_name, y_name)
    return curve


def _read_curve(source: str) -> Dict[str, Any]:
    source = re.sub(r"^\s*(?:[fghp]\s*\(\s*x\s*\)\s*=\s*)+", "y = ", source, flags=re.I)
    source = re.sub(r"^\s*y\s*=\s*[fghp]\s*\(\s*x\s*\)\s*=", "y =", source, flags=re.I)
    sides = [part.strip() for part in source.split("=")]
    if len(sides) > 2 or not all(sides):
        raise GraphError("not one equation")
    if len(sides) == 1:
        node = _parse(sides[0])
        if not _uses(node, "y"):
            return _function(node)
        sides.append("0")  # "x^2 + y^2 - 20" is written for "... = 0"
    left, right = _parse(sides[0]), _parse(sides[1])
    for a, b in ((left, right), (right, left)):
        if a == ("var", "y") and not _uses(b, "y"):
            return _function(b)
    whole = ("-", left, right)
    poly = _poly(whole)
    if poly is None:
        raise GraphError("cannot draw this equation")
    poly = {k: c for k, c in poly.items() if abs(c) > 1e-12}
    if not any(j for _i, j in poly):
        if not poly or not any(i for i, _j in poly):
            raise GraphError("no variable left")
        if max(i for i, _j in poly) == 1:
            return {"kind": "vertical", "x": _tidy(-poly.get((0, 0), 0.0) / poly[(1, 0)]), "label": ""}
        # "x^2 - 4 = 0": the related function, as textbooks draw it.
        if abs(_evaluate(right, 0.7)) < 1e-12 and not _uses(right, "x"):
            return _function(left)
        leading = poly[max(poly)]
        return _function(whole if leading > 0 else ("-", right, left))
    if max(j for _i, j in poly) == 1 and (1, 1) not in poly and not any(j and i for i, j in poly):
        scale = -poly[(0, 1)]
        return _function_from_poly({k: c / scale for k, c in poly.items() if k[1] == 0})
    if max(i + j for i, j in poly) > 2:
        raise GraphError("curve too complex")
    if _conic_is_empty(poly):
        raise GraphError("no real points")
    return {"kind": "implicit", "node": whole, "poly": poly, "label": ""}


def _conic_is_empty(poly: _Poly) -> bool:
    """x^2 + y^2 = -4 has nothing to draw."""
    signs = set()
    for i in range(-60, 61):
        for j in range(-60, 61):
            total = sum(c * (i / 2) ** p * (j / 2) ** q for (p, q), c in poly.items())
            signs.add(total > 0)
            if len(signs) == 2:
                return False
    return True


def _function(node: tuple) -> Dict[str, Any]:
    if not any(_value(node, i / 4) is not None for i in range(-80, 81)):
        raise GraphError("no real values")
    return {"kind": "function", "node": node, "poly": _poly(node), "label": ""}


def _function_from_poly(poly: _Poly) -> Dict[str, Any]:
    node: Optional[tuple] = None
    for (i, _j), c in sorted(poly.items(), reverse=True):
        term: tuple = ("num", c)
        if i:
            power = ("var", "x") if i == 1 else ("^", ("var", "x"), ("num", float(i)))
            term = power if c == 1 else ("*", term, power)
        node = term if node is None else ("+", node, term)
    return _function(node or ("num", 0.0))


def _label(text: str, curve: Dict[str, Any]) -> str:
    s = re.sub(r"\(\((\w+)\)/\((\w+)\)\)", r"(\1/\2)", _plain(text))
    s = re.sub(r"\^\((-?\d+)\)", r"^\1", s)
    s = re.sub(r"\^(-?\d+)", lambda m: m.group(1).translate(str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")), s)
    s = re.sub(r"\s+", " ", s.replace("*", "·")).strip()
    s = re.sub(r"\s*([+=])\s*", r" \1 ", s)
    s = re.sub(r"(?<=[\w)⁰¹²³⁴⁵⁶⁷⁸⁹])\s*-\s*", " − ", s).replace("-", "−").strip()
    if "=" not in s and "y" in s:  # "x + y - 6" stands for "x + y - 6 = 0": show it as "x + y = 6"
        m = re.match(r"^(.*\S)\s+([+−])\s+(\d+(?:\.\d+)?)$", s)
        s = f"{m.group(1)} = {'' if m.group(2) == '−' else '−'}{m.group(3)}" if m else f"{s} = 0"
    if curve["kind"] != "function":
        return s
    if re.search(r"=\s*0$", s) and "y" not in s:
        return "y = " + s.rsplit("=", 1)[0].strip()
    return s if "=" in s else f"y = {s}"


# ---------------------------------------------------------------- key points and window

def _turning_points(curve: Dict[str, Any]) -> List[Tuple[float, float]]:
    """Highest and lowest points of a polynomial: the vertex of a parabola, the hills and valleys of a cubic."""
    if curve["kind"] != "function" or curve.get("poly") is None:
        return []
    c = _x_coefficients(curve["poly"])
    if len(c) < 3:
        return []
    if len(c) == 3:
        x = _tidy(-c[1] / (2 * c[0]))
        return [(x, _tidy(_evaluate(curve["node"], x)))]
    n = len(c) - 1
    slope = [k * (n - i) for i, k in enumerate(c[:-1])]

    def slope_at(x: float) -> float:
        return sum(k * x ** (len(slope) - 1 - i) for i, k in enumerate(slope))

    out = []
    for x in _real_roots(slope):
        h = 1e-3 * max(1.0, abs(x))
        if slope_at(x - h) * slope_at(x + h) < 0:  # x^3 levels off at 0 without turning
            out.append((x, _tidy(_evaluate(curve["node"], x), 1e-6)))
    return out


def _period(node: tuple) -> Optional[float]:
    """Shortest period of the sines and cosines in the expression, when their angle grows evenly with x."""
    found: List[float] = []

    def walk(n: tuple) -> None:
        if n[0] == "fn" and n[1] in ("sin", "cos", "tan"):
            try:
                a0, a1, a2 = (_evaluate(n[2], x) for x in (0.0, 1.0, 2.0))
            except (ValueError, ZeroDivisionError, OverflowError):
                a0 = a1 = a2 = 0.0
            k = a1 - a0
            if abs(k) > 1e-9 and abs((a2 - a1) - k) < 1e-9 * max(1.0, abs(k)):
                found.append((math.pi if n[1] == "tan" else 2 * math.pi) / abs(k))
        for part in n[1:]:
            if isinstance(part, tuple):
                walk(part)

    walk(node)
    return min(found) if found else None


def _same_curve(a: Dict[str, Any], b: Dict[str, Any], lo: float, hi: float) -> bool:
    if a["kind"] != "function" or b["kind"] != "function":
        return False
    seen = 0
    for k in range(41):
        x = lo + (hi - lo) * k / 40
        ya, yb = _value(a["node"], x), _value(b["node"], x)
        if ya is None or yb is None:
            continue
        if abs(ya - yb) > 1e-9 * max(1.0, abs(ya)):
            return False
        seen += 1
    return seen > 5


def _crossings(a: Dict[str, Any], b: Dict[str, Any], lo: float, hi: float) -> List[Tuple[float, float]]:
    if a["kind"] != "function":
        a, b = b, a
    if a["kind"] == "function" and b["kind"] == "function":
        if a.get("poly") is not None and b.get("poly") is not None:
            diff = _poly(("-", a["node"], b["node"])) or {}
            xs = _real_roots(_x_coefficients(diff))
        else:
            xs = _scan_roots(("-", a["node"], b["node"]), lo, hi)
        return [(x, _tidy(y, 1e-6)) for x in xs if (y := _value(a["node"], x)) is not None]
    if a["kind"] == "function" and b["kind"] == "vertical":
        y = _value(a["node"], b["x"])
        return [] if y is None else [(b["x"], _tidy(y))]
    if a["kind"] == "function" and b["kind"] == "implicit" and a.get("poly") is not None:
        total: _Poly = {}
        for (i, j), c in b["poly"].items():
            term: _Poly = {(i, 0): c}
            for _ in range(j):
                term = _poly_mul(term, a["poly"])
            for key, value in term.items():
                total[key] = total.get(key, 0.0) + value
        return [(x, _tidy(_evaluate(a["node"], x), 1e-6)) for x in _real_roots(_x_coefficients(total))]
    return []


def _point_text(x: float, y: float) -> str:
    def one(v: float) -> str:
        if v and abs(v) < 0.1:  # 0.0083 s in an AC graph must not read as 0.01
            return f"{v:.2g}"
        v = round(v, 2)
        return _num_text(v + 0.0 if v else 0.0)

    return f"({one(x)}, {one(y)})"


def _implicit_extent(curve: Dict[str, Any]) -> Optional[Tuple[float, float, float, float]]:
    """Bounding box of a closed conic (circle, ellipse); None for open curves."""
    p = curve["poly"]
    a, b = p.get((2, 0), 0.0), p.get((0, 2), 0.0)
    if a * b <= 0 or p.get((1, 1)):
        return None
    d, e, f = p.get((1, 0), 0.0), p.get((0, 1), 0.0), p.get((0, 0), 0.0)
    cx, cy = -d / (2 * a), -e / (2 * b)
    k = a * cx * cx + b * cy * cy - f
    if k / a <= 0:
        return None
    rx, ry = math.sqrt(k / a), math.sqrt(k / b)
    return cx - rx, cx + rx, cy - ry, cy + ry


def _peaks(node: tuple, lo: float, hi: float) -> List[Tuple[float, float]]:
    """The peak of a resonance curve and the like: one or two hills or valleys inside the range, else none."""
    n = 400
    xs = [lo + (hi - lo) * i / n for i in range(n + 1)]
    vs = [_value(node, x) for x in xs]
    found = []
    for i in range(1, n):
        a, b, c = vs[i - 1], vs[i], vs[i + 1]
        if a is None or b is None or c is None or not ((b > a and b >= c) or (b < a and b <= c)):
            continue
        left, right, top = xs[i - 1], xs[i + 1], b > a
        for _ in range(60):  # golden-section search for the exact top
            m1, m2 = left + (right - left) * 0.382, left + (right - left) * 0.618
            f1, f2 = _value(node, m1), _value(node, m2)
            if f1 is None or f2 is None:
                break
            if (f1 > f2) == top:
                right = m2
            else:
                left = m1
        x = (left + right) / 2
        y = _value(node, x)
        if y is not None:
            found.append((_tidy(x, 1e-6), _tidy(y, 1e-6)))
    return found if len(found) <= 2 else []  # a wave has many: its zeros say more


def _domain(raw: Any) -> Optional[Tuple[float, float]]:
    """A [from, to] range given with the block, when it is usable."""
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    try:
        lo, hi = float(raw[0]), float(raw[1])
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lo) and math.isfinite(hi)) or not hi - lo > 1e-9 or max(abs(lo), abs(hi)) > 1e7:
        return None
    return lo, hi


def _is_zero_line(curve: Dict[str, Any]) -> bool:
    return curve["kind"] == "function" and curve.get("poly") is not None and not any(
        abs(c) > 1e-12 for c in curve["poly"].values()
    )


def build_graph(spec: Any, time_span: Optional[float] = None) -> Dict[str, Any]:
    """Checked, complete data for one picture. Raises GraphError when nothing can be drawn.

    ``time_span``: how long the question says the motion lasts ("for 10 s"), for a graph against t.
    """
    domain = None
    if isinstance(spec, dict):
        raw = spec.get("functions") or spec.get("equations") or spec.get("function") or spec.get("expr")
        title = spec.get("title")
        domain = _domain(spec.get("domain") or spec.get("x_range") or spec.get("range"))
    else:
        raw, title = spec, None
    if isinstance(raw, (str, dict)):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise GraphError("no functions")
    curves: List[Dict[str, Any]] = []
    for item in raw[:MAX_CURVES]:
        if isinstance(item, dict):
            item = item.get("expr") or item.get("equation") or item.get("expression") or ""
        curve = _curve(str(item))  # one unreadable curve makes the comparison wrong: drop the graph
        curve["label"] = _label(str(item), curve)
        if curve["label"] not in [c["label"] for c in curves]:
            curves.append(curve)
    if len(curves) > 1:  # "y = 0" only repeats the x-axis
        curves = [c for c in curves if not _is_zero_line(c)] or curves[:1]
    axes = curves[0].get("axes", ("x", "y"))

    # Time does not run backwards: a graph against t starts at t = 0.
    floor = 0.0 if domain is None and axes[0] == "t" else None
    if floor is not None and time_span:
        domain, floor = (0.0, time_span), None
    if domain is None:
        periods = [p for c in curves if c["kind"] == "function" and (p := _period(c["node"]))]
        # A wave much faster or slower than sin(x) is shown as two whole cycles.
        if periods and not 1.5 <= min(periods) <= 15:
            p = min(periods)
            domain = (0.0, 2 * p) if floor is not None else (-p, p)
    lo, hi = domain if domain else ((floor, 20.0) if floor is not None else (-10.0, 10.0))

    def inside(x: float) -> bool:
        tol = 1e-9 * max(1.0, abs(hi - lo))
        if domain:
            return lo - tol <= x <= hi + tol
        return floor is None or x >= floor - tol  # without a range, polynomial roots far out still count

    marks: Dict[Tuple[float, float], str] = {}

    def mark(x: float, y: float, kind: str) -> None:
        key = (round(x, 6) + 0.0, round(y, 6) + 0.0)
        if len(marks) < 14 and inside(x):
            marks.setdefault(key, kind)

    xs: List[float] = []
    ys: List[float] = [0.0]
    crossings: List[Tuple[float, float]] = []
    for i, a in enumerate(curves):
        for b in curves[i + 1:]:
            if _same_curve(a, b, lo, hi):
                continue  # one curve drawn twice (v_s = v_R) "crosses" everywhere
            crossings += [c for c in _crossings(a, b, lo, hi) if inside(c[0])]
    for x, y in crossings:
        mark(x, y, "crossing")
        xs.append(x)
        ys.append(y)
    for curve in curves:
        if curve["kind"] == "vertical":
            xs.append(curve["x"])
            continue
        if curve["kind"] == "implicit":
            box = _implicit_extent(curve)
            if box:
                xs += box[:2]
                ys += box[2:]
            else:
                ys += [-5.0, 5.0]
            continue
        turning = [t for t in _turning_points(curve) if inside(t[0])]
        if curve["poly"] is None and (domain or floor is not None):
            turning = _peaks(curve["node"], lo, hi if domain else 20.0)
        if curve["poly"] is not None:
            roots = _real_roots(_x_coefficients(curve["poly"]))
        else:
            roots = _scan_roots(curve["node"], lo, hi)
        roots = [r for r in roots if abs(r) <= 1e4 and inside(r)][:8]
        # Where curves cross, the crossings answer the question; intercept labels would only crowd them.
        label_intercepts = not crossings
        if label_intercepts:
            for r in roots:
                mark(r, 0.0, "intercept")
        for t in turning:
            mark(*t, "turning")
            xs.append(t[0])
            ys.append(t[1])
        if curve["poly"] is not None or len(roots) <= 3:
            xs += roots
        at_zero = _value(curve["node"], 0.0) if inside(0.0) else None
        # The starting value of a graph against time is always worth reading off.
        # A parabola's vertex says enough; for other curves the y-intercept is kept unless an
        # x-intercept sits right beside it, where the two labels would print over each other.
        crowded = any(0 < abs(r) < 0.25 for r in roots)
        if at_zero is not None and (floor is not None or not (turning and (len(turning) == 1 or crowded))):
            if label_intercepts:
                mark(0.0, at_zero, "intercept")
            ys.append(at_zero)

    if domain:
        x_lo, x_hi = domain
    else:
        centre = (min(xs) + max(xs)) / 2 if xs else 0.0
        half = max((max(xs) - min(xs)) / 2 * 1.4 if xs else 0.0, 4.0 if xs else 7.0)
        x_lo, x_hi = min(centre - half, -1.0), max(centre + half, 1.0)
        if floor is not None:
            x_lo, x_hi = floor, max(max(xs, default=0.0) * 1.05, 5.0)

    for curve in curves:
        if curve["kind"] != "function":
            continue
        samples = sorted(
            v for i in range(161) if (v := _value(curve["node"], x_lo + (x_hi - x_lo) * i / 160)) is not None
        )
        if not samples:
            continue
        if domain or (curve["poly"] is not None and len(_x_coefficients(curve["poly"])) <= 3):
            ys += [samples[0], samples[-1]]
        else:  # steep ends and asymptotes must not flatten the interesting part
            def at(share: float) -> float:
                return samples[int((len(samples) - 1) * share)]

            ys += [at(0.1) if abs(at(0.1)) <= 5 * abs(at(0.3)) + 5 else at(0.3),
                   at(0.9) if abs(at(0.9)) <= 5 * abs(at(0.7)) + 5 else at(0.7)]
    y_lo, y_hi = min(ys), max(ys)
    if y_hi - y_lo < 1e-9:
        y_lo, y_hi = y_lo - 1, y_hi + 1
    elif y_hi - y_lo < 2 and not domain:
        y_lo, y_hi = y_lo - 1, y_hi + 1
    pad_x, pad_y = (x_hi - x_lo) * 0.06, (y_hi - y_lo) * 0.12

    out_curves = []
    for curve in curves:
        entry: Dict[str, Any] = {"kind": curve["kind"], "label": curve["label"]}
        if curve["kind"] == "vertical":
            entry["x"] = round(curve["x"], 6)
        else:
            entry["expr"] = _script(curve["node"])
        out_curves.append(entry)
    window = [x_lo - pad_x, y_hi + pad_y, x_hi + pad_x, y_lo - pad_y]
    result: Dict[str, Any] = {
        "v": 1,
        "curves": out_curves,
        "points": [
            {"x": x, "y": y, "label": _point_text(x, y), "kind": kind} for (x, y), kind in marks.items()
        ],
        "window": [float(f"{v:.6g}") for v in window],
        # Same scale on both axes, or a circle looks like an ellipse.
        "equal": any(c["kind"] == "implicit" for c in curves),
    }
    if domain or floor is not None:
        result["domain"] = [float(f"{v:.6g}") for v in (x_lo, x_hi + (0 if domain else pad_x))]
    if tuple(axes) != ("x", "y"):
        result["axes"] = [re.sub(r"[^A-Za-z0-9_]", "", n)[:8] or d for n, d in zip(axes, ("x", "y"))]
    if isinstance(title, str) and title.strip():
        result["title"] = re.sub(r"[<>`$\\]", "", title).strip()[:80]
    return result


# ---------------------------------------------------------------- finished replies

def graph_requested(*texts: Optional[str]) -> bool:
    """The user's words call for a graph (English, Roman Urdu or Urdu)."""
    return any(_GRAPH_WORD_RE.search(t) for t in texts if t)


def visual_question(*texts: Optional[str]) -> bool:
    """The question is about a graph, figure or curves, asked for or not."""
    return graph_requested(*texts) or any(_VISUAL_WORD_RE.search(t) for t in texts if t)


def strip_graph_blocks(text: str) -> str:
    """Text without graph blocks, for lessons, speech and exports."""
    if not isinstance(text, str) or "```" not in text:
        return text
    text = _FIGURE_BLOCK_RE.sub("", text)  # pictures cut from the PDF (app/utils/chat_figures.py)
    return re.sub(r"\n{3,}", "\n\n", _UNCLOSED_RE.sub("", _BLOCK_RE.sub("", text))).strip()


_EQUATION_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:y|[fgh]\s*\(\s*x\s*\))\s*=\s*"
    r"(?:(?:sin|cos|tan|sqrt|abs|log|ln|exp|pi)\b|[0-9xX.+\-*/^() ])+"
)


_SYSTEM_RE = re.compile(r"(?<![A-Za-z0-9_])[0-9xy.+\-*/^() ]*[xy][0-9xy.+\-*/^() ]*=[0-9xy.+\-*/^() ]*[0-9xy)]")


def _system_in(text: str) -> List[str]:
    """The two equations in x and y of a question to be solved by graph, else nothing."""
    found = [m.group(0).strip() for m in _SYSTEM_RE.finditer(_plain(text or ""))]
    if len(found) != 2 or not any("y" in equation for equation in found):
        return []
    try:
        for equation in found:
            _curve(equation)
    except (GraphError, IndexError):
        return []
    return found


_NAMED_HEAD_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z])\s*\(\s*([a-z])\s*\)\s*=\s*")


def _named_equations(text: str) -> List[str]:
    """``h(t) = -16t^2 + 80t + 40`` and the like, in the variable its name gives."""
    out = []
    for m in _NAMED_HEAD_RE.finditer(text):
        var = m.group(2)
        body = re.match(
            r"(?:(?:sin|cos|tan|sqrt|abs|log|ln|exp|pi|e)\b|[0-9.+\-*/^() ]|" + var + r"(?![A-Za-z]))+",
            text[m.end():],
        )
        if body:
            out.append(m.group(0) + body.group(0))
    return out


def _equations_in(text: str) -> List[str]:
    found: List[str] = []
    plain = _plain(text or "")
    for candidate in [m.group(0) for m in _EQUATION_RE.finditer(plain)] + _named_equations(plain):
        candidate = candidate.strip()
        # Prose can follow the equation: "y = x^2 + 1 (see page 3)".
        while candidate and (
            candidate[-1] in "+-*/^.( "
            or candidate.count("(") > candidate.count(")")
            or (candidate[-1] == ")" and candidate.count(")") > candidate.count("("))  # "(h(t) = 40t)"
        ):
            candidate = candidate[:-1].rstrip()
        try:
            curve = _curve(candidate)
        except (GraphError, IndexError):
            continue
        if curve["kind"] != "function" or not _uses(curve["node"], "x"):
            continue  # "y = 5" in a worked answer is a value, not a curve
        if candidate not in found:
            found.append(candidate)
    return found


def _fence(graph: Dict[str, Any]) -> str:
    return "```graph\n" + json.dumps(graph, ensure_ascii=False, separators=(",", ":")) + "\n```"


def _load(body: str) -> Any:
    # "\frac" inside JSON would read as a form feed: keep the backslash of LaTeX commands.
    body = re.sub(r"(?<!\\)\\(?=[A-Za-z]{2,}|[,;!: ()\[\]])", r"\\\\", body.strip())
    try:
        return json.loads(body)
    except ValueError:
        pass
    # "domain": [0, 2*pi] or [0, 4*pi/377] is maths, not JSON: work the numbers out.
    def number(m: "re.Match[str]") -> str:
        values = []
        for part in m.group(2).split(","):
            node = _parse(_plain(part))
            if _uses(node, "x") or _uses(node, "y"):
                raise GraphError("range is not a number")
            values.append(repr(_evaluate(node, 0.0)))
        return f'{m.group(1)}[{", ".join(values)}]'

    # Comments after a value ("i(t) = -cos(t)",   // current) and a comma before ] or }.
    body = re.sub(r'(?m)(?<=[\[\]{},"\d])[ \t]*(?://|#)[^\n]*$', "", body)
    body = re.sub(r",\s*(?=[\]}])", "", body)
    try:
        return json.loads(re.sub(r'("(?:domain|x_range|range)"\s*:\s*)\[([^\[\]]*)\]', number, body))
    except (ValueError, GraphError, IndexError, ZeroDivisionError, OverflowError):
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        if not lines or any(c in body for c in "{}[]\""):
            raise GraphError("unreadable block") from None
        return {"functions": lines}


_TIME_SPAN_RE = re.compile(
    r"\b(?:for|during|over|in|till|until|up to)\s+(?:the\s+first\s+)?(\d+(?:\.\d+)?)\s*(?:s|sec|secs|seconds?)\b", re.I
)


def _split_by_size(spec: Any, graph: Dict[str, Any], time_span: Optional[float]) -> List[Dict[str, Any]]:
    """One picture per curve when their sizes differ too much to share an axis.

    170 V and 0.45 A on one scale leave the current as a flat line on the axis.
    """
    curves = graph["curves"]
    if len(curves) < 2 or any(c["kind"] != "function" for c in curves):
        return [graph]
    nodes = [_parse(c["expr"]) for c in curves]
    polys = [_poly(n) for n in nodes]
    if any(p is not None and not _uses(n, "x") for p, n in zip(polys, nodes)):
        return [graph]  # "y = 192" is a reference line for the other curve
    if all(p is not None for p in polys) and any(p["kind"] == "crossing" for p in graph["points"]):
        return [graph]  # polynomials that meet: the crossing is the answer
    lo, hi = graph.get("domain") or (graph["window"][0], graph["window"][2])
    sizes = []
    for node in nodes:
        values = [abs(v) for i in range(201) if (v := _value(node, lo + (hi - lo) * i / 200)) is not None]
        sizes.append(max(values, default=0.0))
    if min(sizes) <= 0 or max(sizes) / min(sizes) <= 15:
        return [graph]
    raw = spec.get("functions") if isinstance(spec, dict) else spec
    if not isinstance(raw, list) or len(raw) != len(curves):
        return [graph]
    extra = {k: v for k, v in spec.items() if k == "domain"} if isinstance(spec, dict) else {}
    if "domain" in graph:
        extra["domain"] = graph["domain"]  # same time range in every picture
    return [build_graph({"functions": [item], **extra}, time_span) for item in raw]


def _time_span(text: Optional[str]) -> Optional[float]:
    """"accelerates for 10 s" -> 10.0, when the question gives one duration."""
    found = {float(m.group(1)) for m in _TIME_SPAN_RE.finditer(text or "")}
    return found.pop() if len(found) == 1 and 0 < next(iter(found)) <= 1e5 else None


_GRAPH_HEADING_RE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]*)?(?:\*\*)?[ \t]*(?:the[ \t]+)?(?:graph|graf|plot|sketch)\b[^\n]{0,40}?(?:\*\*)?[ \t]*:?[ \t]*$",
    re.I | re.M,
)


def hide_graph_points(text: str) -> str:
    """Graph blocks with the curves only, for a practice question that is not answered yet:
    a labelled vertex or intercept could be the very answer the student is looking for."""
    if not isinstance(text, str) or "```" not in text:
        return text

    def repl(m: "re.Match[str]") -> str:
        try:
            graph = json.loads(m.group(1))
        except ValueError:
            return ""
        if not isinstance(graph, dict):
            return ""
        graph["points"] = []
        return _fence(graph)

    return _BLOCK_RE.sub(repl, text)


def finalize_graphs(reply: str, request: Optional[str] = None, *, allow_added: bool = True) -> str:
    """Make every graph in a finished reply drawable; never raises and never loses the text.

    ``allow_added``: add a graph the user asked for when the model wrote none.
    """
    if not isinstance(reply, str) or not reply.strip():
        return reply
    try:
        drawn: List[str] = []
        time_span = _time_span(request)

        def repl(m: "re.Match[str]") -> str:
            if len(drawn) >= MAX_GRAPHS:
                return ""
            try:
                spec = _load(m.group(1))
                blocks = [_fence(g) for g in _split_by_size(spec, build_graph(spec, time_span), time_span)]
            except (GraphError, IndexError, OverflowError, ValueError, ZeroDivisionError, RecursionError) as exc:
                logger.info("Graph block dropped: %s: %.200s", exc, m.group(1))
                return ""
            blocks = [b for b in blocks if b not in drawn][: MAX_GRAPHS - len(drawn)]
            drawn.extend(blocks)
            return "".join(f"\n\n{b}\n\n" for b in blocks)

        had_blocks = bool(_BLOCK_RE.search(reply) or _UNCLOSED_RE.search(reply))
        text = _UNCLOSED_RE.sub("", _BLOCK_RE.sub(repl, reply)) if had_blocks else reply
        if not drawn and allow_added and graph_requested(request):
            system = _system_in(request or "")
            wanted = [system] if system else [
                [equation] for equation in (_equations_in(request or "") or _equations_in(text))[:2]
            ]
            for equations in wanted:
                try:
                    block = _fence(build_graph(equations, time_span))
                except (GraphError, IndexError, OverflowError, ValueError, ZeroDivisionError, RecursionError):
                    continue
                drawn.append(block)
                # Under the reply's own "**Graph**" heading when it wrote one and left it empty.
                heading = _GRAPH_HEADING_RE.search(text)
                if heading and len(drawn) == 1:
                    text = f"{text[:heading.end()]}\n\n{block}\n\n{text[heading.end():].lstrip()}"
                else:
                    text = f"{text.rstrip()}\n\n{block}"
        if not had_blocks and not drawn:
            return reply
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        return text or reply
    except Exception:  # noqa: BLE001 - a picture must never cost the user the answer
        logger.warning("Graph step failed; reply kept without graphs", exc_info=True)
        return strip_graph_blocks(reply) or reply
