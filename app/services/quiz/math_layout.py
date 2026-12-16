"""Rebuild printed two-dimensional maths (fractions, roots, indices, scripts) from positions.

A PDF stores ``1/√3`` as loose characters plus two thin drawn rules; read as a text
stream it comes out as ``1 √₃``. The rules say exactly what was printed: a rule that
starts at the right edge of a ``√`` is that root's bar and covers its radicand, a rule
with characters above and below it is a fraction bar.

No AI and no guessing: every character and every rule has to be used exactly once.
Anything that does not fit raises ``LayoutError`` and the question stays with the
admin for review.
"""
from __future__ import annotations

import re
import statistics
import unicodedata
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

Bar = Tuple[float, float, float]  # x0, y, x1

_BRACKETS = set("()[]{}|")
_FUNCS = {"log", "ln", "sin", "cos", "tan"}
_SUP = dict(zip("0123456789+-−=()ni", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ⁿⁱ"))
_SUB = dict(zip("0123456789+-−=()", "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎"))
_TEX = {
    "−": "-", "–": "-", "×": r"\times ", "÷": r"\div ", "±": r"\pm ", "·": r"\cdot ", "⋅": r"\cdot ",
    "≠": r"\neq ", "≤": r"\leq ", "≥": r"\geq ", "∈": r"\in ", "π": r"\pi ", "…": r"\dots ", "∞": r"\infty ",
    "<": r"\lt ", ">": r"\gt ", "°": r"^{\circ}", "⁄": "/", "∕": "/", "{": r"\{", "}": r"\}", "%": r"\%",
    "#": r"\#", "&": r"\&", "$": r"\$", "\\": r"\backslash ",
}


class LayoutError(ValueError):
    """The printed layout could not be read with certainty."""


@dataclass(frozen=True)
class Glyph:
    ch: str
    x0: float
    x1: float
    y: float  # baseline, growing down the page
    size: float

    @property
    def xc(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def yc(self) -> float:
        return self.y - 0.3 * self.size


@dataclass
class _Node:
    """A printed character, or a finished fraction / root."""
    x0: float
    x1: float
    y: float
    size: float
    ch: str = ""
    tex: str = ""  # only for fractions and roots


@dataclass
class _Struct:
    kind: str  # root | frac
    bar: Bar
    sign: Optional[Glyph] = None
    index: List[Glyph] = field(default_factory=list)

    @property
    def span(self) -> Tuple[float, float]:
        return (self.sign.x0 if self.sign else self.bar[0], self.bar[2])


def _plain(ch: str) -> str:
    return unicodedata.normalize("NFKC", ch) if len(ch) == 1 and 0x1D400 <= ord(ch[0]) <= 0x1D7FF else ch


def _root_bar(sign: Glyph, bars: Sequence[Bar]) -> Optional[Bar]:
    """The topmost rule starting at the sign's right edge (a fraction inside sits lower).

    The limits are tight on purpose: options are stacked, so the root of the option
    above starts at almost the same place.
    """
    found = [
        b for b in bars
        if abs(b[0] - sign.x1) <= 0.6 and sign.y - 1.7 * sign.size <= b[1] <= sign.y - 0.5 * sign.size
    ]
    return min(found, key=lambda b: b[1]) if found else None


def _fraction_gap(bar: Bar, glyphs: Sequence[Glyph]) -> Optional[float]:
    """Distance to the characters directly above plus directly below, None if one is missing."""
    near = [g for g in glyphs if bar[0] - 0.8 <= g.xc <= bar[2] + 0.8]
    up = [bar[1] - g.yc for g in near if 0 < bar[1] - g.yc <= 1.5 * g.size]
    down = [g.yc - bar[1] for g in near if 0 < g.yc - bar[1] <= 1.5 * g.size]
    return min(up) + min(down) if up and down else None


def assign_bars(parts: Sequence[Sequence[Glyph]], bars: Sequence[Bar]) -> List[List[Bar]]:
    """Give every drawn rule to the one part (stem or option) it belongs to."""
    parts = [[g for g in p if g.ch.strip()] for p in parts]
    out: List[List[Bar]] = [[] for _ in parts]
    for bar in bars:
        owner = None
        for i, part in enumerate(parts):
            if any(g.ch == "√" and _root_bar(g, bars) == bar for g in part):
                owner = i
                break
        if owner is None:
            gaps = [(gap, i) for i, part in enumerate(parts) if (gap := _fraction_gap(bar, part)) is not None]
            if not gaps:
                raise LayoutError("a drawn rule belongs to no character")
            owner = min(gaps)[1]
        out[owner].append(bar)
    return out


def _find_structs(glyphs: Sequence[Glyph], bars: Sequence[Bar]) -> List[_Struct]:
    structs, used = [], set()
    for sign in (g for g in glyphs if g.ch == "√"):
        bar = _root_bar(sign, bars)
        if bar is None or bar in used:
            raise LayoutError("a root sign without its own bar")
        used.add(bar)
        index = [
            g for g in glyphs
            if g is not sign and g.size < 0.75 * sign.size and sign.x0 <= g.xc <= sign.x1
            and -0.7 * sign.size <= g.yc - (sign.y - 0.7 * sign.size) <= 0.25 * sign.size
        ]
        structs.append(_Struct("root", bar, sign, index))
    structs += [_Struct("frac", b) for b in bars if b not in used]
    return structs


def _outermost(structs: Sequence[_Struct]) -> _Struct:
    """The widest one; for a root and a fraction of the same width the height decides."""
    widest = max(structs, key=lambda s: s.span[1] - s.span[0])
    for other in structs:
        if other.kind == widest.kind or abs(other.span[0] - widest.span[0]) + abs(other.span[1] - widest.span[1]) > 1.5:
            continue
        root, frac = (widest, other) if widest.kind == "root" else (other, widest)
        # Between the root's bar and its foot the fraction is the radicand.
        inside = root.bar[1] < frac.bar[1] < root.sign.y
        return root if inside else frac
    return widest


def _nest(glyphs: List[Glyph], structs: List[_Struct]) -> List[_Node]:
    """Replace each outermost fraction/root by one finished node."""
    nodes: List[_Node] = []
    glyphs, structs = list(glyphs), list(structs)
    while structs:
        outer = _outermost(structs)
        structs.remove(outer)
        left, bar_y, right = outer.bar
        within = [g for g in glyphs if left - 0.8 <= g.xc <= right + 0.8 and g is not outer.sign]
        # ``index`` characters of an inner root hang left of its sign but inside this bar.
        inner = [s for s in structs if s.span[0] >= left - 1.5 and s.span[1] <= right + 1.5]
        if outer.kind == "root":
            sign = outer.sign
            deep = any(s.kind == "frac" and bar_y < s.bar[1] < sign.y + 0.3 * sign.size for s in inner)
            floor = sign.y + (1.3 if deep else 0.35) * sign.size
            body = [g for g in within if bar_y - 1 < g.yc < floor and g not in outer.index]
            sub = [s for s in inner if bar_y < s.bar[1] < floor]
            if not body:
                raise LayoutError("an empty root")
            tex, size, base = _tex(_nest(body, sub))
            index = ""
            if outer.index:
                index = f"[{_tex(_nest(outer.index, []))[0]}]"
            nodes.append(_Node(sign.x0, right, base, size, tex=f"\\sqrt{index}{{{tex}}}"))
            taken = body + outer.index + [sign]
        else:
            # Measured with the full-size text of the fraction: an exponent of an
            # exponent is tiny and sits well away from the bar.
            near = [g.size for g in within if abs(g.yc - bar_y) <= 1.5 * g.size]
            reach = 1.5 * max(near, default=0)
            up = [g for g in within if 0 < bar_y - g.yc <= reach]
            down = [g for g in within if 0 < g.yc - bar_y <= reach]
            if not [g for g in up if g.ch.strip()] or not [g for g in down if g.ch.strip()]:
                raise LayoutError("a fraction without a numerator or denominator")
            sub_up = [s for s in inner if s.bar[1] < bar_y and s.bar[1] > bar_y - 25]
            sub_down = [s for s in inner if bar_y < s.bar[1] < bar_y + 25]
            sub = sub_up + sub_down
            top, size_a, _ = _tex(_nest(up, sub_up))
            bottom, size_b, _ = _tex(_nest(down, sub_down))
            size = max(size_a, size_b)
            nodes.append(_Node(left, right, bar_y + 0.28 * size, size, tex=f"\\frac{{{top}}}{{{bottom}}}"))
            taken = up + down
        ids = {id(g) for g in taken}
        glyphs = [g for g in glyphs if id(g) not in ids]
        structs = [s for s in structs if all(s is not t for t in sub)]
    if any(g.ch == "√" for g in glyphs):
        raise LayoutError("a root sign was left over")
    return nodes + [_Node(g.x0, g.x1, g.y, g.size, ch=g.ch) for g in glyphs]


def _main_line(nodes: Sequence[_Node]) -> Tuple[float, float]:
    """(size, baseline) of the full-size text on one row."""
    solid = [n for n in nodes if n.ch.strip() and n.ch not in _BRACKETS] or [n for n in nodes if n.tex or n.ch.strip()]
    solid += [n for n in nodes if n.tex and n not in solid]
    size = max(n.size for n in solid)
    full = [n for n in solid if n.size >= 0.93 * size]
    return size, statistics.median(n.y for n in full)


def _kind(n: _Node, size: float, base: float) -> str:
    if n.ch and n.ch not in _BRACKETS and n.y < base - 0.3 * size:
        return "sup"  # Word stops shrinking at the second level: only the height tells
    if n.size <= 0.87 * size:
        if n.y < base - 0.15 * size:
            return "sup"
        if n.y > base + 0.08 * size:
            return "sub"
    return "main"


def _merge_functions(nodes: List[_Node]) -> List[_Node]:
    """``l`` ``o`` ``g`` printed together is one name - but not inside a longer word."""
    def letter(k: int) -> bool:
        return 0 <= k < len(nodes) and bool(nodes[k].ch) and _plain(nodes[k].ch).isalpha() and nodes[k].ch.isascii()

    out, i = [], 0
    while i < len(nodes):
        hit = 0
        if nodes[i].ch:
            for name in _FUNCS:
                run = nodes[i:i + len(name)]
                if "".join(_plain(n.ch) if n.ch else " " for n in run) != name or len({round(n.size, 1) for n in run}) > 1:
                    continue
                end = i + len(name)
                # "log", "3logx" and "log(" are the function; "logarithm" and "along" are words.
                if not (letter(i - 1) and letter(i)) and not (letter(end) and letter(end + 1) and nodes[end].ch.isascii()):
                    hit = len(name)
        if hit:
            out.append(_Node(nodes[i].x0, nodes[i + hit - 1].x1, nodes[i].y, nodes[i].size,
                             ch="".join(_plain(n.ch) for n in nodes[i:i + hit])))
            i += hit
        else:
            out.append(nodes[i])
            i += 1
    return out


@dataclass
class _Token:
    """One full-size character/structure with the scripts printed on it."""
    raw: str
    tex: str
    text: Optional[str]  # plain Unicode form; None when only LaTeX is faithful
    scripted: bool = False


def _char_tex(ch: str) -> str:
    return f"\\{ch} " if ch in _FUNCS else _TEX.get(ch, _plain(ch))


def _tokens(nodes: Sequence[_Node]) -> Tuple[List[_Token], float, float]:
    nodes = _merge_functions(sorted(nodes, key=lambda n: (n.x0, n.x1)))
    if not any(n.tex or n.ch.strip() for n in nodes):
        raise LayoutError("an empty part")
    size, base = _main_line(nodes)
    out: List[_Token] = []
    i = 0
    while i < len(nodes):
        n = nodes[i]
        kind = "main" if n.ch and not n.ch.strip() else _kind(n, size, base)
        if kind == "main":
            if n.tex:
                out.append(_Token("\0", n.tex, None))
            else:
                out.append(_Token(n.ch, _char_tex(n.ch), _plain(n.ch)))
            i += 1
            continue
        group = []
        while i < len(nodes):
            blank = bool(nodes[i].ch) and not nodes[i].ch.strip()
            if not blank and _kind(nodes[i], size, base) != kind:
                break
            # A full-size blank ends the script; the small ones around "⁄" are padding.
            if blank and nodes[i].size > 0.87 * size:
                break
            group.append(nodes[i])
            i += 1
        while out and not out[-1].raw.strip() and out[-1].raw != "\0":
            out.pop()  # Word pads some exponents with a blank
        op = "^" if kind == "sup" else "_"
        if not out or (out[-1].scripted and re.search(re.escape(op) + r"\{", out[-1].tex.split("\1")[-1])):
            raise LayoutError("a raised or lowered character with nothing to attach to")
        if out[-1].raw == "\0" and out[-1].tex.startswith("\\frac"):
            raise LayoutError("a raised or lowered character beside a fraction without brackets")
        body, *_ = _tex(group)
        last = out[-1]
        table = _SUP if kind == "sup" else _SUB
        chars = [c for c in group if not c.ch or c.ch.strip()]
        simple = all(c.ch and _plain(c.ch) in table and _kind(c, *_main_line(chars)) == "main" for c in chars)
        text = last.text + "".join(table[_plain(c.ch)] for c in chars) if simple and last.text is not None else None
        head = last.tex if last.scripted else last.tex + "\1"
        out[-1] = _Token(last.raw, f"{head}{op}{{{body}}}", text, True)
    return out, size, base


def _grow_brackets(tokens: Sequence[_Token]) -> List[_Token]:
    """Brackets around a fraction are printed tall."""
    out, opened = list(tokens), []
    for i, t in enumerate(tokens):
        if t.raw == "(":
            opened.append(i)
        elif t.raw == ")" and opened:
            start = opened.pop()
            if any(k.raw == "\0" and "\\frac" in k.tex for k in tokens[start:i]):
                out[start] = _Token("(", "\\left(", None)
                out[i] = _Token(")", "\\right" + t.tex, None, t.scripted)
    return out


def _join_tex(tokens: Sequence[_Token]) -> str:
    """LaTeX for a run; printed words become \\text{...}, function names are operators."""
    tokens = _grow_brackets(tokens)
    parts, i = [], 0
    while i < len(tokens):
        j = i
        while j < len(tokens) and len(tokens[j].raw) == 1 and tokens[j].raw.isascii() and tokens[j].raw.isalpha():
            j += 1
            if tokens[j - 1].scripted:
                break
        word = "".join(t.raw for t in tokens[i:j])
        if len(word) >= 3 and not any(t.scripted for t in tokens[i:j]):
            lead = " " if i and not tokens[i - 1].raw.strip() and tokens[i - 1].raw != "\0" else ""
            tail = " " if j < len(tokens) and not tokens[j].raw.strip() and tokens[j].raw != "\0" else ""
            parts.append(f"\\text{{{lead}{word}{tail}}}")
            i = j
        else:
            if tokens[i].raw.strip():
                parts.append(tokens[i].tex.replace("\1", ""))
            i += 1
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _tex(nodes: Sequence[_Node]) -> Tuple[str, float, float]:
    tokens, size, base = _tokens(nodes)
    return _join_tex(tokens), size, base


def _rows(nodes: List[_Node]) -> List[List[_Node]]:
    """Split a part that wraps over several printed lines."""
    chars = [n for n in nodes if n.ch.strip() and n.ch not in _BRACKETS]
    if not chars:
        return [nodes]
    size = max(n.size for n in chars)
    bases: List[List[float]] = []
    for y in sorted(n.y for n in chars if n.size >= 0.93 * size):
        if bases and y - bases[-1][-1] <= 0.7 * size:
            bases[-1].append(y)
        else:
            bases.append([y])
    centres = [statistics.median(b) for b in bases]
    rows: List[List[_Node]] = [[] for _ in centres]
    for n in nodes:
        rows[min(range(len(centres)), key=lambda k: abs(n.y - centres[k]))].append(n)
    return [r for r in rows if any(n.tex or n.ch.strip() for n in r)]


def _is_prose(tokens: Sequence[_Token], i: int) -> bool:
    """Characters that end a maths run: words, answer blanks, sentence punctuation."""
    raw = tokens[i].raw
    if raw == "\0" or raw in _FUNCS or tokens[i].scripted:
        return False

    def at(k: int) -> str:
        return tokens[k].raw if 0 <= k < len(tokens) and tokens[k].raw not in _FUNCS else " "

    if raw.isascii() and raw.isalpha():
        if any(at(k).isascii() and at(k).isalpha() for k in (i - 1, i + 1)):
            return True
        return raw in "aAI" and not at(i - 1).strip() and not at(i + 1).strip()
    if raw == ".":
        return not (at(i - 1).isdigit() and at(i + 1).isdigit())
    return raw in "_,;:?!\"'“”‘’"


def _row_text(tokens: List[_Token]) -> str:
    out: List[str] = []
    i = 0
    while i < len(tokens):
        if _is_prose(tokens, i):
            out.append(tokens[i].text or "")
            i += 1
            continue
        j = i
        while j < len(tokens) and not _is_prose(tokens, j):
            j += 1
        run = tokens[i:j]
        i = j
        if all(t.text is not None for t in run):
            out.extend(t.text for t in run)
            continue
        a, b = 0, len(run)

        def loose(t: _Token, chars: str) -> bool:
            return t.raw != "\0" and not t.scripted and (not t.raw.strip() or t.raw in chars)

        changed = True
        while changed:
            changed = False
            body = run[a:b]
            opened = sum(t.raw == "(" for t in body) - sum(t.raw == ")" for t in body)
            if loose(run[a], "=" + ("(" if opened > 0 else "")):
                a, changed = a + 1, True
            elif loose(run[b - 1], "=" + (")" if opened < 0 else "")):
                b, changed = b - 1, True
        out.extend(t.text for t in run[:a])
        out.append(f"${_join_tex(run[a:b])}$")
        out.extend(t.text for t in run[b:])
    return "".join(out)


def rebuild_part(glyphs: Sequence[Glyph], bars: Sequence[Bar]) -> str:
    """Text of one stem/option; maths that needs two dimensions is wrapped in ``$...$``."""
    nodes = _nest(list(glyphs), _find_structs(glyphs, bars))
    text = " ".join(_row_text(_tokens(row)[0]) for row in _rows(nodes))
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"\s+([,.;:?!])", r"\1", text)


def doubtful_exponent(texts: Sequence[str]) -> bool:
    """Faithful to the page, but probably a typing slip in the document itself.

    Word swallows the next letter into an exponent: ``3a²b`` gets printed as
    ``3a^{2b}`` and ``x³y²`` as ``x^{3y^{2}}``. That changes the question, so an
    admin has to look. ``x^{2m}`` with ``m`` used only in exponents is fine.
    """
    whole = " ".join(texts)
    exponents = re.findall(r"\^\{((?:[^{}]|\{[^{}]*\})*)\}", whole)
    ground = re.sub(r"\^\{(?:[^{}]|\{[^{}]*\})*\}", " ", whole)
    ground = re.sub(r"\\[a-zA-Z]+", " ", ground)
    letters = set(re.findall(r"(?<![A-Za-z])[a-z](?![A-Za-z])|(?<=\d)[a-z]", ground)) | {
        c for w in re.findall(r"\$([^$]*)\$", ground) for c in w if c.isalpha()
    }
    for exp in exponents:
        if "^" in exp:
            return True
        if any(c in letters for c in re.findall(r"\d([a-z])", exp)):
            return True
    return False


def rebuild_parts(parts: Sequence[Sequence[Glyph]], bars: Sequence[Bar]) -> List[str]:
    return [rebuild_part(p, b) for p, b in zip(parts, assign_bars(parts, bars))]
