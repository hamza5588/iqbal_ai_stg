"""Pictures printed with quiz questions: find them in the PDF and cut them out.

Digital PDFs are read from their own layout (drawings, images and text positions), so the
picture is the printed one, pixel for pixel. Scanned pages have no layout: there
the connected ink gives the place, and the vision model only says which question it is for.

A figure that cannot be tied to one question is left out rather than guessed.
"""
from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from pydantic import BaseModel, ConfigDict

try:
    import pymupdf
except ImportError:  # older PyMuPDF
    import fitz as pymupdf

logger = logging.getLogger(__name__)

RENDER_DPI = 200
MAX_WIDTH_PX = 1100
MIN_WIDTH_PT = 40
MIN_HEIGHT_PT = 30
MAX_FIGURES_PER_QUESTION = 4
MAX_VISION_PAGES = 12
MAX_BOXES_PER_PAGE = 16
_SCAN_SHARE = 0.6


@dataclass
class QuestionFigure:
    png: bytes
    page: int
    width: int
    height: int
    # The answer choices themselves are pictures ("which graph shows ...").
    holds_options: bool = False


@dataclass
class _Line:
    rect: "pymupdf.Rect"
    text: str


@dataclass
class _Anchor:
    number: int
    page: int
    column: int
    y: float
    x: float


# ---------------------------------------------------------------- page layout

def _lines(page) -> List[_Line]:
    out = []
    for block in page.get_text("dict").get("blocks", []):
        for line in block.get("lines", []):
            text = "".join(s.get("text", "") for s in line.get("spans", [])).strip()
            if text:
                out.append(_Line(pymupdf.Rect(line["bbox"]), text))
    return sorted(out, key=lambda item: (round(item.rect.y0), item.rect.x0))


def _words(text: str) -> set:
    return set(re.findall(r"[a-z]{3,}|\d+", (text or "").lower()))


_NUMBER_RE = re.compile(r"^\s*(?:Q(?:uestion)?\s*\.?\s*(?:No\.?\s*)?)?(\d{1,3})\s*(?:[.):\-]|$)", re.I)


def _find_anchors(pages: List[List[_Line]], widths: List[float], stems: Dict[int, str]) -> List[_Anchor]:
    """Where each question starts. A number also starts answer-key rows, so the words after it must match."""
    anchors: List[_Anchor] = []
    for number, stem in stems.items():
        wanted = _words(stem)
        best: Optional[Tuple[float, _Anchor]] = None
        for page_no, lines in enumerate(pages):
            for i, line in enumerate(lines):
                m = _NUMBER_RE.match(line.text)
                if not m or int(m.group(1)) != number:
                    continue
                near = [line.text[m.end():]] + [
                    other.text for other in lines[i + 1:i + 12]
                    if -2 <= other.rect.y0 - line.rect.y0 <= 45 and other.rect.x0 >= line.rect.x0 - 5
                ]
                found = _words(" ".join(near))
                score = len(wanted & found) / max(1, min(len(wanted), 12))
                if score >= 0.3 and (best is None or score > best[0] + 0.05):
                    column = int(line.rect.x0 > widths[page_no] * 0.45)
                    best = (score, _Anchor(number, page_no, column, line.rect.y0, line.rect.x0))
        if best:
            anchors.append(best[1])
    # One question set far right is an indent, not a second column.
    for page_no in {a.page for a in anchors}:
        here = [a for a in anchors if a.page == page_no]
        if not any(a.column for a in here) or not any(not a.column for a in here):
            for a in here:
                a.column = 0
    return sorted(anchors, key=lambda a: (a.page, a.column, a.y))


def _is_text_box(rect, lines: Sequence[_Line]) -> bool:
    """A frame, table or banner: mostly sentences or rows of text inside."""
    inside = [line for line in lines if rect.contains(pymupdf.Point((line.rect.x0 + line.rect.x1) / 2,
                                                                  (line.rect.y0 + line.rect.y1) / 2))]
    prose = [line for line in inside if len(re.findall(r"[A-Za-z]{2,}", line.text)) >= 4]
    covered = sum(line.rect.get_area() for line in inside)
    return len(prose) >= 2 or covered > 0.45 * max(rect.get_area(), 1)


def _looks_drawn(rect, drawings: Sequence[dict]) -> bool:
    """Curves or slanted lines, or crossing axes; not a ruled table or a plain frame."""
    slanted = curves = 0
    horizontal, vertical = set(), set()
    for d in drawings:
        if not rect.intersects(d["rect"] + (-1, -1, 1, 1)):
            continue
        kinds = [item[0] for item in d["items"]]
        if d["rect"].width >= 0.9 * rect.width and kinds.count("c") in range(1, 9) and "l" in kinds:
            continue  # the rounded frame or title bar of a text box
        for item in d["items"]:
            if item[0] == "c":
                p0, p1 = item[1], item[4]
                if abs(p0.x - p1.x) + abs(p0.y - p1.y) > 1:
                    curves += 1
            elif item[0] == "l":
                dx, dy = abs(item[1].x - item[2].x), abs(item[1].y - item[2].y)
                if dx > 1 and dy > 1:
                    slanted += 1
                elif dx >= 0.5 * rect.width:
                    horizontal.add(round(item[1].y))
                elif dy >= 0.5 * rect.height:
                    vertical.add(round(item[1].x))
    if slanted + curves >= 6 or slanted >= 2:
        return True
    return len(horizontal) == 1 and len(vertical) == 1 and bool(slanted or curves)


def _repeated_images(document) -> set:
    """Logos and page furniture: the same image on most pages of a longer paper."""
    if len(document) < 3:
        return set()
    seen: Dict[int, int] = {}
    for page in document:
        for xref in {img[0] for img in page.get_images()}:
            seen[xref] = seen.get(xref, 0) + 1
    return {xref for xref, count in seen.items() if count >= max(3, 0.6 * len(document))}


def _candidates(page, lines: Sequence[_Line], repeated: set) -> List["pymupdf.Rect"]:
    area = page.rect.get_area()
    found: List[pymupdf.Rect] = []
    for info in page.get_image_info(xrefs=True):
        rect = pymupdf.Rect(info["bbox"]) & page.rect
        if info.get("xref") in repeated or rect.is_empty:
            continue
        if rect.width >= MIN_WIDTH_PT and rect.height >= MIN_HEIGHT_PT and rect.get_area() < _SCAN_SHARE * area:
            found.append(rect)
    drawings = page.get_drawings()
    try:
        clusters = page.cluster_drawings(drawings=drawings, x_tolerance=6, y_tolerance=6) if drawings else []
    except Exception as exc:  # noqa: BLE001 - odd drawings must not stop the import
        logger.info("Drawings on page %s not readable: %s", page.number + 1, exc)
        clusters = []
    for rect in clusters:
        rect = pymupdf.Rect(rect) & page.rect
        if rect.width < MIN_WIDTH_PT or rect.height < MIN_HEIGHT_PT or rect.get_area() > _SCAN_SHARE * area:
            continue
        if not _is_text_box(rect, lines) and _looks_drawn(rect, drawings):
            found.append(rect)
    return _merge(found)


def _merge(rects: Sequence["pymupdf.Rect"]) -> List["pymupdf.Rect"]:
    merged: List[pymupdf.Rect] = []
    for rect in sorted(rects, key=lambda r: -r.get_area()):
        for other in merged:
            if (rect + (-4, -4, 4, 4)).intersects(other):
                other |= rect
                break
        else:
            merged.append(pymupdf.Rect(rect))
    return merged


_OPTION_RE = re.compile(r"^\s*\(?([A-Da-d])\s*[.):]\s*(.*)$", re.S)


def _with_labels(rect, lines: Sequence[_Line], *, keep_option_letters: bool):
    """Grow the cut to the short labels around the drawing ("A", "4 cm", axis numbers)."""
    out = pymupdf.Rect(rect)
    for line in lines:
        option = _OPTION_RE.match(line.text)
        if option and not (keep_option_letters and len(option.group(2)) <= 2):
            continue
        if _NUMBER_RE.match(line.text) and re.match(r"^\s*Q", line.text, re.I):
            continue
        short = len(line.text) <= 14 and len(re.findall(r"[A-Za-z]{3,}", line.text)) <= 1
        if (short or option) and (rect + (-16, -14, 16, 14)).intersects(line.rect):
            out |= line.rect
    return out


# ---------------------------------------------------------------- cutting

def _cut(page, rect, *, holds_options: bool = False) -> Optional[QuestionFigure]:
    clip = (pymupdf.Rect(rect) + (-5, -5, 5, 5)) & page.rect
    if clip.is_empty or clip.width < MIN_WIDTH_PT or clip.height < MIN_HEIGHT_PT:
        return None
    zoom = min(RENDER_DPI / 72, MAX_WIDTH_PX / clip.width)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False)
    if pix.is_unicolor:
        return None
    return QuestionFigure(pix.tobytes("png"), page.number + 1, pix.width, pix.height, holds_options)


def _owner(anchors: Sequence[_Anchor], page_no: int, rect, page_width: float) -> Optional[int]:
    """The question whose space the figure is in: the last one that starts before it."""
    two_columns = any(a.page == page_no and a.column for a in anchors)
    column = int(two_columns and (rect.x0 + rect.x1) / 2 > page_width * 0.5)
    middle = (rect.y0 + rect.y1) / 2
    before = [a for a in anchors if (a.page, a.column, a.y) <= (page_no, column, middle)]
    if not before or page_no - before[-1].page > 1:
        return None
    return before[-1].number


def _ends_before(pages: List[List[_Line]], page_no: int, y: float) -> bool:
    """The answer key has started: nothing after it belongs to a question."""
    for number, lines in enumerate(pages[:page_no + 1]):
        for line in lines:
            if re.match(r"^\W*(?:master\s+)?(?:answer\s*(?:key|sheet)|answers|solutions?)\b", line.text, re.I):
                if number < page_no or line.rect.y0 < y:
                    return True
    return False


# ---------------------------------------------------------------- asking the vision model

class _MarkedPicture(BaseModel):
    model_config = ConfigDict(extra="forbid")

    box: int
    is_picture: bool
    question_no: int
    options_are_pictures: bool


class _MarkedPictures(BaseModel):
    model_config = ConfigDict(extra="forbid")

    boxes: List[_MarkedPicture]


_MATCH_PROMPT = """This is one page of a printed multiple-choice paper. Red boxes numbered 1 to {count} were drawn on it. Return one entry for every box:
- box: the red number.
- is_picture: true for a graph, geometry figure, diagram, chart or photo that belongs to a question. False for a text frame, a table of text, an answer key, a formula, a logo or decoration.
- question_no: the printed number of the question the picture belongs to. The questions of this paper: {numbers}. Use 0 when it belongs to none of them.
- options_are_pictures: true when the picture is itself one of the answer choices A-D."""


def _match_boxes(page, rects: Sequence["pymupdf.Rect"], numbers: Sequence[int]) -> List[_MarkedPicture]:
    """Models place coordinates poorly but read numbered marks well: find here, name there."""
    from langchain_core.messages import HumanMessage

    from app.services.quiz import hybrid_vision_pipeline as vision

    marked = pymupdf.open()
    try:
        copy = marked.new_page(width=page.rect.width, height=page.rect.height)
        copy.insert_image(copy.rect, stream=page.get_pixmap(dpi=130, alpha=False).tobytes("jpeg", jpg_quality=88))
        red = (0.9, 0, 0)
        for i, rect in enumerate(rects, start=1):
            copy.draw_rect(rect, color=red, width=1.5)
            tag = pymupdf.Rect(rect.x1 - 18, rect.y0, rect.x1, rect.y0 + 16)
            copy.draw_rect(tag, color=red, fill=red)
            copy.insert_text((tag.x0 + 3, tag.y1 - 4), str(i), fontsize=12, color=(1, 1, 1))
        image = copy.get_pixmap(dpi=130, alpha=False).tobytes("jpeg", jpg_quality=88)
    finally:
        marked.close()
    url = "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")
    message = HumanMessage(content=[
        {"type": "text", "text": _MATCH_PROMPT.format(count=len(rects), numbers=", ".join(map(str, numbers)))},
        {"type": "image_url", "image_url": {"url": url}},
    ])
    llm = vision.create_structured_llm(vision.create_vision_llm(), _MarkedPictures)
    answers = vision._invoke_structured_messages(llm, [message], _MarkedPictures).boxes
    return [a for a in answers if 1 <= a.box <= len(rects)]


# ---------------------------------------------------------------- scanned pages

def _ink_blocks(page) -> Tuple[List["pymupdf.Rect"], List["pymupdf.Rect"]]:
    """(drawing-sized, label-sized) connected pieces of ink on a scanned page, in page points."""
    import numpy as np
    from scipy import ndimage

    dpi = 100
    scale = 72 / dpi
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]
    paper = float(np.percentile(gray, 90))
    ink = gray < paper * 0.72

    def blocks(mask) -> List[pymupdf.Rect]:
        labels, _count = ndimage.label(mask, structure=np.ones((3, 3)))
        return [
            pymupdf.Rect(s[1].start * scale, s[0].start * scale, s[1].stop * scale, s[0].stop * scale)
            for s in ndimage.find_objects(labels)
        ]

    big, w, h = [], page.rect.width, page.rect.height
    for rect in blocks(ink):
        if rect.width < MIN_WIDTH_PT or rect.height < MIN_HEIGHT_PT:
            continue
        if rect.width > 0.85 * w and rect.height > 0.6 * h:
            continue  # page border or the dark edge of the scan
        big.append(rect)
    # Letters of one word or label join; separate axis numbers stay apart.
    # The drawings are blanked first, or a label close to one would join it and be lost.
    for rect in big:
        ink[int(rect.y0 / scale):int(rect.y1 / scale) + 1, int(rect.x0 / scale):int(rect.x1 / scale) + 1] = False
    joined = ndimage.binary_dilation(ink, structure=np.ones((1, 9)))
    small = [r for r in blocks(joined) if r.width <= 80 and 3 <= r.height <= 22]
    return _merge(big), small


def _grow(rect, small: Sequence["pymupdf.Rect"], margin: float):
    out = pymupdf.Rect(rect)
    for label in small:
        if (rect + (-margin, -14, margin, 14)).intersects(label):
            out |= label
    return out


def _is_scan(page, lines: Sequence[_Line]) -> bool:
    covered = max(
        ((pymupdf.Rect(i["bbox"]) & page.rect).get_area() for i in page.get_image_info()), default=0
    )
    return covered >= _SCAN_SHARE * page.rect.get_area()


# ---------------------------------------------------------------- public

def extract_question_figures(
    pdf_bytes: bytes, stems: Dict[int, str], warnings: Optional[List[str]] = None
) -> Dict[int, List[QuestionFigure]]:
    """{question number: its figures} for the questions already read from this PDF."""
    if not stems:
        return {}
    warnings = warnings if warnings is not None else []
    result: Dict[int, List[QuestionFigure]] = {}
    document = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        pages = [_lines(page) for page in document]
        anchors = _find_anchors(pages, [page.rect.width for page in document], stems)
        repeated = _repeated_images(document)
        owned: Dict[Tuple[int, int], List[pymupdf.Rect]] = {}
        scans: List[int] = []
        unplaced: Dict[int, List[pymupdf.Rect]] = {}
        for page_no, page in enumerate(document):
            if _is_scan(page, pages[page_no]):
                scans.append(page_no)
                continue
            for rect in _candidates(page, pages[page_no], repeated):
                if _ends_before(pages, page_no, rect.y0):
                    continue
                number = _owner(anchors, page_no, rect, page.rect.width)
                if number is None:
                    unplaced.setdefault(page_no, []).append(rect)
                    continue
                owned.setdefault((number, page_no), []).append(rect)
        for (number, page_no), rects in sorted(owned.items()):
            page, lines = document[page_no], pages[page_no]
            # Each choice is a picture: a bare "A)" stands next to the drawings.
            near = pymupdf.Rect(rects[0])
            for rect in rects[1:]:
                near |= rect
            letters = {
                m.group(1).upper() for line in lines
                if (m := _OPTION_RE.match(line.text)) and len(m.group(2)) <= 2
                and (near + (-40, -30, 40, 30)).intersects(line.rect)
            }
            holds_options = len(rects) >= 3 and len(letters) >= 3
            if holds_options:
                parts = [_with_labels(near, lines, keep_option_letters=True)]
            else:
                parts = [_with_labels(rect, lines, keep_option_letters=False)
                         for rect in sorted(rects, key=lambda r: (r.y0, r.x0))]
            for part in parts:
                figure = _cut(page, part, holds_options=holds_options)
                if figure and len(result.setdefault(number, [])) < MAX_FIGURES_PER_QUESTION:
                    result[number].append(figure)
        # Scans, and drawings whose question could not be told from the layout: ask the model.
        to_ask: List[Tuple[int, List[pymupdf.Rect], List[pymupdf.Rect]]] = [
            (page_no, rects, []) for page_no, rects in unplaced.items()
        ]
        for page_no in scans:
            big, small = _ink_blocks(document[page_no])
            if big:
                to_ask.append((page_no, sorted(big, key=lambda r: (r.y0, r.x0))[:MAX_BOXES_PER_PAGE], small))
        to_ask.sort(key=lambda item: item[0])
        for page_no, rects, small in to_ask[:MAX_VISION_PAGES]:
            page = document[page_no]
            try:
                answers = _match_boxes(page, rects, sorted(stems))
            except Exception as exc:  # noqa: BLE001 - the questions are still usable
                logger.warning("Pictures on page %s not matched: %s", page_no + 1, exc)
                warnings.append(f"Page {page_no + 1}: pictures could not be read; check its questions.")
                continue
            by_question: Dict[int, List[_MarkedPicture]] = {}
            for answer in answers:
                if answer.is_picture and answer.question_no in stems:
                    by_question.setdefault(answer.question_no, []).append(answer)
            for number, found in by_question.items():
                holds_options = len(found) >= 3 and sum(a.options_are_pictures for a in found) >= 3
                parts = [rects[a.box - 1] for a in found]
                if holds_options:
                    whole = pymupdf.Rect(parts[0])
                    for rect in parts[1:]:
                        whole |= rect
                    parts = [whole]
                for rect in parts:
                    rect = _grow(rect, small, 40 if holds_options else 16) if small else (
                        _with_labels(rect, pages[page_no], keep_option_letters=holds_options)
                    )
                    figure = _cut(page, rect, holds_options=holds_options)
                    if figure and len(result.setdefault(number, [])) < MAX_FIGURES_PER_QUESTION:
                        result[number].append(figure)
        if len(to_ask) > MAX_VISION_PAGES:
            warnings.append(f"Only {MAX_VISION_PAGES} pages were checked for scanned pictures.")
    finally:
        document.close()
    return {number: figures for number, figures in result.items() if figures}


_FIGURE_WORDS_RE = re.compile(
    r"\b(?:(?:graph|figure|diagram|sketch|picture)s?\b.{0,40}\b(?:shown|below|above|given|adjacent|opposite)"
    r"|(?:shown|given|adjacent|opposite|following)\b.{0,25}\b(?:graph|figure|diagram|sketch|picture)"
    r"|from the (?:graph|figure|diagram))\b",
    re.I | re.S,
)


def refers_to_figure(stem: str) -> bool:
    """The question cannot be answered without its picture."""
    return bool(_FIGURE_WORDS_RE.search(stem or ""))
