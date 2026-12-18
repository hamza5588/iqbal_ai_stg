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
The chat can draw graphs. When a graph helps the answer, put a fenced block where the graph belongs:
```graph
{"functions": ["x^2 - 2x - 15"]}
```
- "functions" holds 1 to 4 equations in x: "x^2 - 4", "y = 2x + 1", "sin(x)", "sqrt(x)", "abs(x)", "x = 3". Circles and similar curves are allowed as "x^2 + y^2 = 25".
- Plain text only inside the block: no LaTeX, no $ signs, no parameters such as a, b, c. Use the equations of the question or document exactly.
- Put curves that must be compared (simultaneous equations) in one block; use separate blocks for separate questions.
- The app works out and labels intercepts, turning points and crossings. Never draw a graph with text characters, never say you cannot draw, and do not mention the block.
- Do not put graph blocks inside a lesson you are writing or saving."""

_BLOCK_RE = re.compile(r"```[ \t]*graph[ \t]*\r?\n?(.*?)```", re.S | re.I)
_UNCLOSED_RE = re.compile(r"```[ \t]*graph\b(?:(?!```).)*\Z", re.S | re.I)
# "graph", "plot", "sketch the curve", Roman Urdu "graf", Urdu script.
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

def _curve(text: str) -> Dict[str, Any]:
    """Read one equation. ``kind``: function (y = f(x)), vertical (x = c) or implicit (F(x, y) = 0)."""
    source = _plain(text)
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

def _turning_point(curve: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    if curve["kind"] != "function" or curve.get("poly") is None:
        return None
    c = _x_coefficients(curve["poly"])
    if len(c) != 3:
        return None
    x = _tidy(-c[1] / (2 * c[0]))
    return x, _tidy(_evaluate(curve["node"], x))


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


def build_graph(spec: Any) -> Dict[str, Any]:
    """Checked, complete data for one picture. Raises GraphError when nothing can be drawn."""
    if isinstance(spec, dict):
        raw = spec.get("functions") or spec.get("equations") or spec.get("function") or spec.get("expr")
        title = spec.get("title")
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

    marks: Dict[Tuple[float, float], str] = {}

    def mark(x: float, y: float, kind: str) -> None:
        key = (round(x, 4) + 0.0, round(y, 4) + 0.0)
        if len(marks) < 14:
            marks.setdefault(key, kind)

    xs: List[float] = []
    ys: List[float] = [0.0]
    crossings: List[Tuple[float, float]] = []
    for i, a in enumerate(curves):
        for b in curves[i + 1:]:
            crossings += _crossings(a, b, -10.0, 10.0)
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
        turning = _turning_point(curve)
        if curve["poly"] is not None:
            roots = _real_roots(_x_coefficients(curve["poly"]))
        else:
            roots = _scan_roots(curve["node"], -10.0, 10.0)
        roots = [r for r in roots if abs(r) <= 1e4][:8]
        # Where curves cross, the crossings answer the question; intercept labels would only crowd them.
        label_intercepts = not crossings
        if label_intercepts:
            for r in roots:
                mark(r, 0.0, "intercept")
        if turning:
            mark(*turning, "turning")
            xs.append(turning[0])
            ys.append(turning[1])
        if curve["poly"] is not None or len(roots) <= 3:
            xs += roots
        at_zero = _value(curve["node"], 0.0)
        if not turning and at_zero is not None:
            if label_intercepts:
                mark(0.0, at_zero, "intercept")
            ys.append(at_zero)

    centre = (min(xs) + max(xs)) / 2 if xs else 0.0
    half = max((max(xs) - min(xs)) / 2 * 1.4 if xs else 0.0, 4.0 if xs else 7.0)
    x_lo, x_hi = min(centre - half, -1.0), max(centre + half, 1.0)

    for curve in curves:
        if curve["kind"] != "function":
            continue
        samples = sorted(
            v for i in range(81) if (v := _value(curve["node"], x_lo + (x_hi - x_lo) * i / 80)) is not None
        )
        if not samples:
            continue
        if curve["poly"] is not None and len(_x_coefficients(curve["poly"])) <= 3:
            ys += [samples[0], samples[-1]]
        else:  # steep ends and asymptotes must not flatten the interesting part
            def at(share: float) -> float:
                return samples[int((len(samples) - 1) * share)]

            ys += [at(0.1) if abs(at(0.1)) <= 5 * abs(at(0.3)) + 5 else at(0.3),
                   at(0.9) if abs(at(0.9)) <= 5 * abs(at(0.7)) + 5 else at(0.7)]
    y_lo, y_hi = min(ys), max(ys)
    if y_hi - y_lo < 2:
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
    result: Dict[str, Any] = {
        "v": 1,
        "curves": out_curves,
        "points": [
            {"x": x, "y": y, "label": _point_text(x, y), "kind": kind} for (x, y), kind in marks.items()
        ],
        "window": [round(v, 4) for v in (x_lo - pad_x, y_hi + pad_y, x_hi + pad_x, y_lo - pad_y)],
        # Same scale on both axes, or a circle looks like an ellipse.
        "equal": any(c["kind"] == "implicit" for c in curves),
    }
    if isinstance(title, str) and title.strip():
        result["title"] = re.sub(r"[<>`$\\]", "", title).strip()[:80]
    return result


# ---------------------------------------------------------------- finished replies

def graph_requested(*texts: Optional[str]) -> bool:
    """The user's words call for a graph (English, Roman Urdu or Urdu)."""
    return any(_GRAPH_WORD_RE.search(t) for t in texts if t)


def strip_graph_blocks(text: str) -> str:
    """Text without graph blocks, for lessons, speech and exports."""
    if not isinstance(text, str) or "```" not in text:
        return text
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


def _equations_in(text: str) -> List[str]:
    found: List[str] = []
    for m in _EQUATION_RE.finditer(_plain(text or "")):
        candidate = m.group(0).strip()
        # Prose can follow the equation: "y = x^2 + 1 (see page 3)".
        while candidate and (candidate[-1] in "+-*/^.( " or candidate.count("(") > candidate.count(")")):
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
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        if not lines or any(c in body for c in "{}[]\""):
            raise GraphError("unreadable block") from None
        return {"functions": lines}


def finalize_graphs(reply: str, request: Optional[str] = None, *, allow_added: bool = True) -> str:
    """Make every graph in a finished reply drawable; never raises and never loses the text.

    ``allow_added``: add a graph the user asked for when the model wrote none.
    """
    if not isinstance(reply, str) or not reply.strip():
        return reply
    try:
        drawn: List[str] = []

        def repl(m: "re.Match[str]") -> str:
            if len(drawn) >= MAX_GRAPHS:
                return ""
            try:
                block = _fence(build_graph(_load(m.group(1))))
            except (GraphError, IndexError, OverflowError, ValueError, ZeroDivisionError, RecursionError) as exc:
                logger.info("Graph block dropped: %s: %.200s", exc, m.group(1))
                return ""
            if block in drawn:
                return ""
            drawn.append(block)
            return f"\n\n{block}\n\n"

        had_blocks = bool(_BLOCK_RE.search(reply) or _UNCLOSED_RE.search(reply))
        text = _UNCLOSED_RE.sub("", _BLOCK_RE.sub(repl, reply)) if had_blocks else reply
        if not drawn and allow_added and graph_requested(request):
            system = _system_in(request or "")
            wanted = [system] if system else [
                [equation] for equation in (_equations_in(request or "") or _equations_in(text))[:2]
            ]
            for equations in wanted:
                try:
                    block = _fence(build_graph(equations))
                except (GraphError, IndexError, OverflowError, ValueError, ZeroDivisionError, RecursionError):
                    continue
                drawn.append(block)
                text = f"{text.rstrip()}\n\n{block}"
        if not had_blocks and not drawn:
            return reply
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        return text or reply
    except Exception:  # noqa: BLE001 - a picture must never cost the user the answer
        logger.warning("Graph step failed; reply kept without graphs", exc_info=True)
        return strip_graph_blocks(reply) or reply
