"""Figures printed in a chat's PDF: find the one a question is about, let the vision model read it, show it.

The chat model only gets the PDF's text, so "What is the interior angle in the figure?"
had no answer (QA 19-12-2026): the triangle, its letters and its angle marks are not
text. On a turn about a figure this module

1. finds the page: a caption named in the question ("Figure 2.3", "Fig. AC.16"),
   otherwise the page whose words match the question best among the pages the
   search already returned, and that has a figure;
2. cuts the figure(s) out of the page (the quiz reader's layout code: digital PDFs
   give the printed picture; a scanned page is used whole);
3. asks the vision model to describe it and answer the question from it;
4. gives that reading to the chat model as document evidence, and keeps the
   picture so the reply shows it above the answer (a ```figure block).

Pictures and readings are cached next to the upload (``<thread>_fig_*``), so the
tool rounds of one turn and later questions about the same figure cost no new call.
Everything here fails soft: no reading means the turn goes on as before.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

try:
    import pymupdf
except ImportError:  # older PyMuPDF
    import fitz as pymupdf

logger = logging.getLogger(__name__)

MAX_FIGURES = 3
# Groq's vision model takes at most 3 images per request (400 "Too many images").
MAX_IMAGES = max(1, int(os.getenv("RAG_CHAT_FIGURE_MAX_IMAGES", "3")))
MAX_PAGES = MAX_IMAGES  # candidate pages shown in the one call, one figure each
MAX_PAGE_TEXT = 4000
URL_PREFIX = "/api/rag/figure/"
FIGURE_NAME_RE = re.compile(r"^fig_[0-9a-f]{10}_p\d{1,4}_\d{1,2}\.png$")

_FIG_WORD = r"(?:fig(?:ure)?s?\.?|diagrams?|pictures?|images?|illustrations?|drawings?)"
_FIGURE_Q_RE = re.compile(
    rf"\b{_FIG_WORD}(?=\s|$|[?.,:;!)])"
    r"|\bfig(?:ure)?\.?\s*[A-Z]{0,3}\s*[.\-]?\s*\d"
    r"|\b(?:as\s+)?shown\s+(?:in|above|below|here)\b"
    r"|\b(?:this|that|opening|first|second|above|given|following|printed)\s+(?:graph|chart|triangle|circle|shape|figure)\b"
    r"|\bthe\s+(?:graph|chart)\s+(?:above|below|shown|in\s+the|on\s+page)\b"
    r"|\b(?:tasveer|tasweer|shakal|shakl|naqsha)\b"
    r"|تصویر|شکل",
    re.I,
)
# "Draw the graph of ..." asks for a new graph, not about a printed one.
_DRAW_BEFORE_RE = re.compile(r"\b(?:draw|plot|sketch|make|construct|bana\w*)\b[^.?!]{0,25}$", re.I)
_LABEL_RE = re.compile(r"\bfig(?:ure)?\.?\s*([A-Z]{0,3}\s*[.\-]?\s*\d+(?:\s*[.\-]\s*\d+)*[a-z]?)", re.I)
_STOP = set(
    "the a an of in on at to is are was were be what which who how why when where does do did this that these those "
    "it its and or for from with by as find give tell me show shown figure fig diagram picture image graph above below "
    "given following please kya hai ka ki ke ko mein me se".split()
)


def is_figure_question(text: Optional[str]) -> bool:
    """The question is about a figure, diagram or graph printed in the document."""
    if not text:
        return False
    for match in _FIGURE_Q_RE.finditer(text):
        if not _DRAW_BEFORE_RE.search(text[: match.start()]):
            return True
    return False


def figure_label(text: Optional[str]) -> Optional[str]:
    """ "Figure 2.3" -> "2.3", "Fig. AC.16" -> "AC.16"."""
    match = _LABEL_RE.search(text or "")
    return re.sub(r"\s+", "", match.group(1)).upper() if match else None


def label_from_evidence(question: str, evidence: str) -> Optional[str]:
    """The figure the evidence names in the sentence closest to the question.

    "Identify the four voltage curves in the opening graph" names no figure, but the
    document says "... the four voltages ... are shown in Figure AC.16".
    """
    want = _words(question)
    best, best_score = None, 1
    for sentence in re.split(r"(?<=[.!?])\s+|\n{2,}", evidence or ""):
        labels = _LABEL_RE.findall(sentence)
        if not labels:
            continue
        score = len(want & _words(sentence))
        if score > best_score:
            best, best_score = re.sub(r"\s+", "", labels[0]).upper(), score
    return best


# ---------------------------------------------------------------- finding the figure


@dataclass
class FigureReading:
    page: int
    names: List[str]
    sizes: List[Tuple[int, int]]
    text: str
    pdf_name: str = ""
    label: Optional[str] = None
    question: str = ""
    hints: Tuple[int, ...] = ()
    created: float = field(default_factory=time.time)


def _uploads_dir() -> Path:
    from app.utils.rag_service import UPLOADED_FILES_DIR

    return Path(UPLOADED_FILES_DIR)


def _thread_pdfs(thread_id: str) -> List[Path]:
    paths = [p for p in _uploads_dir().glob(f"{thread_id}_*.pdf") if p.is_file()]
    return sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)


def _words(text: str) -> set:
    return {w for w in re.findall(r"[a-z]{3,}", (text or "").lower()) if w not in _STOP}


def _caption_rect(page, label: str):
    """Where the page prints "Figure <label>" (a caption, not a mention in a sentence if possible)."""
    want = re.sub(r"[.\-]", "", label)
    best = None
    for block in page.get_text("dict").get("blocks", []):
        for line in block.get("lines", []):
            text = "".join(span.get("text", "") for span in line.get("spans", []))
            match = _LABEL_RE.search(text)
            if not match or re.sub(r"[\s.\-]", "", match.group(1)).upper() != want:
                continue
            rect = pymupdf.Rect(line["bbox"])
            at_start = match.start() <= 2
            if best is None or (at_start and not best[0]):
                best = (at_start, rect)
    return best[1] if best else None


def _page_figure_rects(document, page) -> List["pymupdf.Rect"]:
    from app.services.quiz import figure_extractor as fx  # the quiz reader's layout code

    lines = fx._lines(page)
    if fx._is_scan(page, lines):
        return [pymupdf.Rect(page.rect)]
    rects = fx._candidates(page, lines, fx._repeated_images(document))
    return [fx._with_labels(r, lines, keep_option_letters=True) for r in rects]


def _candidate_pages(document, question: str, label: Optional[str], hint_pages: Sequence[int]):
    """[(page number, figure rects, caption rect)], most likely first."""
    found = []
    if label:
        for number in list(hint_pages) + [n for n in range(1, document.page_count + 1) if n not in hint_pages]:
            if not 1 <= number <= document.page_count:
                continue
            page = document[number - 1]
            caption = _caption_rect(page, label)
            if caption is None:
                continue
            rects = _page_figure_rects(document, page)
            if rects:
                found.append((number, rects, caption))
                break
    want = _words(question)
    hints = [n for n in hint_pages if 1 <= n <= document.page_count]
    pool = hints
    if not pool:
        # No search hits: the pages whose words match best (cutting figures on every
        # page of a long book would be slow).
        overlap = [(len(want & _words(document[n - 1].get_text())), -n) for n in range(1, document.page_count + 1)]
        pool = [-n for score, n in sorted(overlap, reverse=True)[:8] if score > 0]
    scored = []
    for rank, number in enumerate(pool[:12]):
        if any(number == f[0] for f in found):
            continue
        page = document[number - 1]
        rects = _page_figure_rects(document, page)
        if not rects:
            continue
        overlap = len(want & _words(page.get_text()))
        # Search order breaks ties: the best hit first.
        scored.append((overlap, -rank, number, rects))
    scored.sort(reverse=True)
    return found + [(number, rects, None) for _, _, number, rects in scored]


def _choose(rects: List["pymupdf.Rect"], caption) -> List["pymupdf.Rect"]:
    if caption is not None:
        def gap(r):
            dy = max(caption.y0 - r.y1, r.y0 - caption.y1, 0)
            dx = max(caption.x0 - r.x1, r.x0 - caption.x1, 0)
            return dy + 0.5 * dx
        return [min(rects, key=gap)]
    return sorted(rects, key=lambda r: -r.get_area())[:MAX_FIGURES]


# ---------------------------------------------------------------- reading


_SYSTEM = "You read figures printed in a textbook for a tutor. Report only what is visible in the images."
_TASK = """A student asked: {question}

The images are figures from the student's PDF:
{image_list}

Text printed on those pages, for labels and context:
{page_text}

First line, exactly "FIGURE: <number>" for the image the question is about (two numbers with a
comma when two images from the same page belong together), or "FIGURE: none" when no image
fits. An image fits only when it shows what the question names, counts included (a question
about four voltage curves needs an image with four curves). After "FIGURE: none" write nothing.

Then, for the chosen image:
1. Describe it exactly: what it is, every letter, label, number and unit, every angle mark and
   its value, side lengths, equal or parallel marks, axis titles and scales, and each curve
   (colour, shape, peaks, where it crosses).
2. Answer the student's question from the figure and the page text, with the working when a
   calculation is needed (for example: the interior angles of a triangle add up to 180 degrees).
   If a value is not printed or marked, say that it is not given; never estimate it from the drawing.
Plain text, at most 250 words."""


def _vision_read(pngs: Sequence[bytes], question: str, image_list: str, page_text: str) -> str:
    import base64

    from langchain_core.messages import HumanMessage, SystemMessage

    from app.services.quiz.hybrid_vision_pipeline import create_vision_llm
    from app.utils.groq_rate_limit import invoke_with_groq_rate_limit

    llm = create_vision_llm(provider=os.getenv("RAG_VISION_PROVIDER") or "groq")
    content = [{"type": "text", "text": _TASK.format(
        question=question[:1000], image_list=image_list, page_text=page_text
    )}]
    for png in pngs:
        content.append(
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}
        )
    reply = invoke_with_groq_rate_limit(
        lambda: llm.invoke([SystemMessage(content=_SYSTEM), HumanMessage(content=content)]),
        description="chat figure reading",
    )
    text = getattr(reply, "content", reply)
    if isinstance(text, list):
        text = " ".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in text)
    text = re.sub(r"<think>.*?</think>", "", str(text or ""), flags=re.S).strip()
    return text[:3000]


def _cache_path(thread_id: str) -> Path:
    return _uploads_dir() / f"{thread_id}_figreadings.json"


_cache_lock = threading.Lock()


def _cache_get(thread_id: str, key: str) -> Optional[dict]:
    try:
        return json.loads(_cache_path(thread_id).read_text(encoding="utf-8")).get(key)
    except (OSError, ValueError):
        return None


def _cache_put(thread_id: str, key: str, value: dict) -> None:
    with _cache_lock:
        try:
            data = json.loads(_cache_path(thread_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data[key] = value
        try:
            _cache_path(thread_id).write_text(json.dumps(data), encoding="utf-8")
        except OSError as exc:
            logger.info("Figure reading cache not written: %s", exc)


def _norm_question(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())[:500]


_PICK_RE = re.compile(r"^\W*FIGURE\W*:?\s*(none|\d+(?:\s*,\s*\d+)*)\b\W*", re.I)


def _read_and_cache(thread_id, key, document, options, digest, question, pdf_name) -> Optional[dict]:
    """Cut the candidate figures, let the vision model pick and read one, keep the result.

    ``options``: [(page number, rects)], most likely first. One call sees them all, so
    a wrong first guess costs nothing more ("the opening graph": a 2-curve graph on p.7
    was taken before; the model now has p.17's four curves to compare).
    """
    from app.services.quiz import figure_extractor as fx

    images: List[Tuple[int, str, Tuple[int, int], bytes]] = []
    texts = []
    for number, rects in options:
        page = document[number - 1]
        for index, rect in enumerate(rects):
            if len(images) >= MAX_IMAGES:
                break
            cut = fx._cut(page, rect)
            if cut is None:
                continue
            name = f"fig_{digest}_p{number}_{index}.png"
            path = _uploads_dir() / f"{thread_id}_{name}"
            if not path.exists():
                path.write_bytes(cut.png)
            images.append((number, name, (cut.width, cut.height), cut.png))
        texts.append(f"[page {number}] " + re.sub(r"\s+", " ", page.get_text())[: MAX_PAGE_TEXT // max(1, len(options))])
    if not images:
        return None
    image_list = "\n".join(f"Image {i + 1}: page {img[0]}" for i, img in enumerate(images))
    started = time.time()
    text = _vision_read([img[3] for img in images], question, image_list, "\n".join(texts))
    match = _PICK_RE.match(text or "")
    chosen: List[int] = []
    if match and match.group(1).lower() != "none":
        chosen = [int(n) - 1 for n in re.findall(r"\d+", match.group(1)) if 0 < int(n) <= len(images)]
        chosen = [i for i in chosen if images[i][0] == images[chosen[0]][0]] if chosen else []
    elif not match and len(images) == 1:
        chosen = [0]  # no first line: one image, take it
    text = text[match.end():].strip() if match else (text or "").strip()
    logger.info(
        "Figure read for chat: %s, %d image(s) from pages %s, %.1fs, chose %s, %d chars",
        pdf_name, len(images), sorted({img[0] for img in images}), time.time() - started,
        [images[i][1] for i in chosen] or "none", len(text),
    )
    if chosen and not text:
        return None
    value = {
        "page": images[chosen[0]][0] if chosen else None,
        "names": [images[i][1] for i in chosen],
        "sizes": [images[i][2] for i in chosen],
        "text": text if chosen else "",
    }
    _cache_put(thread_id, key, value)
    return value


def read_figure(
    thread_id: str, question: str, hint_pages: Iterable[int] = (), evidence: str = ""
) -> Optional[FigureReading]:
    """The figure the question is about, read by the vision model; None when there is none."""
    if not thread_id or not is_figure_question(question):
        return None
    if (os.getenv("RAG_CHAT_FIGURES", "true") or "").strip().lower() in ("0", "false", "no", "off"):
        return None
    asked = figure_label(question)
    label = asked or label_from_evidence(question, evidence)
    hints = [int(p) for p in hint_pages if str(p).isdigit()]
    for pdf in _thread_pdfs(thread_id):
        try:
            data = pdf.read_bytes()
            digest = hashlib.sha1(data).hexdigest()[:10]
            document = pymupdf.open(stream=data, filetype="pdf")
        except Exception as exc:  # noqa: BLE001
            logger.info("Figure lookup: %s not readable (%s)", pdf.name, exc)
            continue
        try:
            candidates = _candidate_pages(document, question, label, hints)
            if not candidates:
                continue
            first_caption = candidates[0][2]
            if first_caption is not None and asked:
                # The question names the figure and the page prints its caption.
                options = [(candidates[0][0], _choose(candidates[0][1], first_caption)[:MAX_IMAGES])]
            else:
                options = [(n, _choose(r, c)[:1]) for n, r, c in candidates[:MAX_PAGES]]
            key = hashlib.sha1(
                f"{digest}|{[(n, [tuple(round(v) for v in r) for r in rs]) for n, rs in options]}|"
                f"{_norm_question(question)}".encode()
            ).hexdigest()
            cached = _cache_get(thread_id, key)
            if cached is None:
                cached = _read_and_cache(thread_id, key, document, options, digest, question, pdf.name)
            if not cached or not cached.get("names"):
                continue
            page = int(cached["page"])
            return FigureReading(
                page=page, names=cached["names"], sizes=[tuple(x) for x in cached["sizes"]],
                text=cached["text"], pdf_name=pdf.name,
                label=label if label and any(page == n and c is not None for n, _, c in candidates) else None,
            )
        except Exception as exc:  # noqa: BLE001 - the answer goes on without the figure
            logger.warning("Figure reading failed for %s: %s", pdf.name, exc)
            return None
        finally:
            document.close()
    return None


# ---------------------------------------------------------------- one turn


_pending: Dict[str, FigureReading] = {}
_pending_lock = threading.Lock()


def reading_for_turn(
    thread_id: str, question: str, hint_pages: Iterable[int] = (), evidence: str = ""
) -> Optional[FigureReading]:
    """The figure for this turn. A later tool round with the same evidence pages reuses it;
    new evidence may pick a better figure (the disk cache spares a second call for the same one)."""
    key = _norm_question(question)
    hints = tuple(int(p) for p in hint_pages)
    with _pending_lock:
        known = _pending.get(thread_id)
    if known is not None and known.question == key and known.hints == hints:
        return known
    reading = read_figure(thread_id, question, hints, evidence)
    if reading is not None:
        reading.question, reading.hints = key, hints
        with _pending_lock:
            _pending[thread_id] = reading
    return reading


_BLOCK_RE = re.compile(r"```[ \t]*figure[ \t]*\r?\n?.*?```\s*", re.S | re.I)


def strip_figure_blocks(text: str) -> str:
    """A figure block the model copied from an earlier reply: only the app adds them."""
    return _BLOCK_RE.sub("", text) if isinstance(text, str) and "```" in text else text


def has_figure(thread_id: str, question: str) -> bool:
    """This turn shows a figure from the PDF (then no graph is added to redraw it)."""
    with _pending_lock:
        known = _pending.get(thread_id)
    return known is not None and known.question == _norm_question(question)


def forget(thread_id: str) -> None:
    with _pending_lock:
        _pending.pop(thread_id, None)


def take_figure_blocks(thread_id: str, question: str, max_age: float = 900.0) -> str:
    """```figure blocks for the reply to ``question`` ("" when it has none)."""
    with _pending_lock:
        reading = _pending.pop(thread_id, None)
    if not reading or reading.question != _norm_question(question) or time.time() - reading.created > max_age:
        return ""
    blocks = []
    for name, (width, height) in zip(reading.names, reading.sizes):
        spec = {"src": f"{URL_PREFIX}{thread_id}/{name}", "page": reading.page, "w": width, "h": height}
        if reading.label:
            spec["label"] = reading.label
        blocks.append("```figure\n" + json.dumps(spec) + "\n```")
    return "\n\n".join(blocks)


def evidence_block(reading: FigureReading) -> str:
    name = f"Figure {reading.label}" if reading.label else "The figure"
    return (
        f"## Figure from the document (p. {reading.page})\n"
        f"{name} the student asks about was looked at by a vision model. Its reading:\n"
        f"{reading.text}\n\n"
        "Use this reading as document evidence (cite the page). The app shows the figure itself above "
        "your answer, so refer to it as \"the figure\" and do not redraw it as a graph block; never say "
        "you cannot see figures or images."
    )


def figure_file(thread_id: str, name: str) -> Optional[Path]:
    """The cut-out picture on disk, for the route that serves it."""
    if not FIGURE_NAME_RE.match(name or "") or not re.match(r"^[A-Za-z0-9_\-]+$", thread_id or ""):
        return None
    path = _uploads_dir() / f"{thread_id}_{name}"
    return path if path.is_file() else None
