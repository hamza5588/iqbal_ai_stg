"""
Where a new lesson's material comes from, decided before the model writes anything.

The router says what the lesson should be built from (`target`): an earlier answer, the whole
conversation, a page range, a named topic, the whole document, text the user pasted, or an
existing lesson. This module turns that into one evidence block, gathered by code, so the
model writes the lesson in one pass instead of searching the PDF round after round (live: a
"create the lesson from it" turn ran 11 searches over ~290 s and still ended empty, because
"it" was searched as words in the PDF).

Everything that reads the document is passed in as a callable (`LessonSourceDeps`), so the
selection logic can be tested without a database or vector store.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from app.utils.chat_workspace import cited_pages, find_answers

logger = logging.getLogger(__name__)

# Targets whose evidence is complete without a document search: the model gets only the
# tools it may still need (read a page, store the lesson) and few rounds.
CLOSED_TARGETS = frozenset({"prior_answer", "conversation", "pasted_text", "lesson", "pages"})
OPEN_TARGETS = frozenset({"topic", "whole_document", "document"})
KNOWN_TARGETS = CLOSED_TARGETS | OPEN_TARGETS | {"unclear"}

CLOSED_TOOLS = ("update_lesson_tool", "get_page_tool")


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except Exception:
        return default


def max_pages() -> int:
    return _env_int("RAG_LESSON_MAX_PAGES", 12)


@dataclass
class LessonPlan:
    target: str = "document"
    topic: Optional[str] = None
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    answers: List[int] = field(default_factory=list)
    lesson_ref: Optional[str] = None
    request: str = ""
    requirements: Optional[str] = None

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "LessonPlan":
        data = data or {}
        answers = [int(n) for n in data.get("answers") or [] if str(n).isdigit()]
        target = data.get("target") if data.get("target") in KNOWN_TARGETS else "document"
        return cls(
            target=target,
            topic=data.get("topic") or None,
            page_start=data.get("page_start") if isinstance(data.get("page_start"), int) else None,
            page_end=data.get("page_end") if isinstance(data.get("page_end"), int) else None,
            answers=answers,
            lesson_ref=data.get("lesson_ref") or None,
            request=str(data.get("request") or ""),
            requirements=data.get("requirements") or None,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target": self.target, "topic": self.topic, "page_start": self.page_start,
            "page_end": self.page_end, "answers": list(self.answers), "lesson_ref": self.lesson_ref,
            "request": self.request, "requirements": self.requirements,
        }

    def source_label(self) -> Dict[str, Any]:
        """What gets stored on the lesson as its source (shown when the user asks)."""
        label: Dict[str, Any] = {"type": self.target}
        if self.topic:
            label["topic"] = self.topic
        if self.page_start:
            label["pages"] = [self.page_start, self.page_end or self.page_start]
        if self.answers:
            label["answers"] = list(self.answers)
        if self.lesson_ref:
            label["lesson"] = self.lesson_ref
        return label


@dataclass
class LessonSourceDeps:
    """Readers for the document and the chat. Each returns text ("" when there is nothing)."""

    answers: Sequence[Any] = ()                                  # numbered earlier answers
    read_pages: Callable[[List[int], int], str] = lambda pages, max_chars: ""
    teach_topic: Callable[[str], Any] = lambda topic: {}
    search: Callable[[str], str] = lambda query: ""
    default_prefetch: Callable[[str], str] = lambda query: ""   # the old lecture prefetch
    whole_document: Callable[[], str] = lambda: ""
    lesson_text: Callable[[Optional[str]], tuple] = lambda ref: ("", "")
    num_pages: Optional[int] = None
    user_message: str = ""


@dataclass
class LessonEvidence:
    blob: str
    branch: str
    closed: bool                    # True: evidence is complete; restrict tools and rounds
    tools: Optional[tuple] = None   # tool names to allow, or None for the intent's default
    note: str = ""


def lesson_write_directive(plan: LessonPlan, *, closed: bool) -> str:
    lines = [
        "## How to write this lesson",
        "Write the complete lesson now from the material above, then call update_lesson_tool "
        "once with the COMPLETE lesson text. Cite pages as (Source: p. N) only where the "
        "material above shows that page.",
    ]
    if closed:
        lines.append(
            "The material above is the whole source the teacher chose. Do not search the "
            "document for the words of the teacher's message; read one more page with "
            "get_page_tool only if the material names a page whose text you need."
        )
    else:
        lines.append(
            "Search the document again only if a part the lesson needs is clearly missing, and "
            "never repeat a search you already ran in this turn."
        )
    if plan.requirements:
        lines.append(f"Teacher's requirements for this lesson: {plan.requirements}")
    return "\n".join(lines)


def _answers_block(answers: Sequence[Any], heading: str, max_chars: int) -> str:
    parts = []
    for answer in answers:
        title = getattr(answer, "title", "") or ""
        parts.append(f"### Answer A{getattr(answer, 'number', '?')}: {title}\n{getattr(answer, 'text', '')}")
    body = "\n\n".join(parts)
    if len(body) > max_chars:
        # Keep the newest material: the end of the conversation is what the teacher just saw.
        body = "[...earlier part shortened...]\n" + body[-max_chars:]
    return f"## {heading}\n\n{body}" if body else ""


def _topic_block(result: Any, max_chars: int) -> str:
    if not isinstance(result, dict):
        return ""
    sections = result.get("matched_sections") or []
    parts = []
    for section in sections:
        heading = section.get("heading") or "Section"
        start, end = section.get("page_start"), section.get("page_end")
        pages = f" (pp. {start}-{end})" if start and end and end != start else (f" (p. {start})" if start else "")
        text = "\n".join(str(c) for c in section.get("content") or [] if c)
        if text.strip():
            parts.append(f"### {heading}{pages}\n{text}")
    if not parts:
        return ""
    body = "\n\n".join(parts)
    if len(body) > max_chars:
        body = body[:max_chars] + "\n[...]"
    extra = result.get("additional_sections_not_included") or []
    if extra:
        names = ", ".join(str(e.get("heading")) for e in extra[:8] if e.get("heading"))
        body += f"\n\n(More matching sections not included here: {names}. Offer them as follow-up lessons.)"
    return body


def build_lesson_evidence(plan: LessonPlan, deps: LessonSourceDeps) -> LessonEvidence:
    """Gather the material for a new lesson from the source the router chose."""
    budget = _env_int("RAG_LESSON_EVIDENCE_MAX_CHARS", 60000)
    target = plan.target

    if target == "prior_answer":
        picked = find_answers(deps.answers, plan.answers) or list(deps.answers)[-1:]
        if picked:
            blob = _answers_block(picked, "Source for this lesson: earlier answer(s) in this chat", budget // 2)
            pages: List[int] = []
            for answer in picked:
                for page in cited_pages(getattr(answer, "text", "")):
                    if page not in pages:
                        pages.append(page)
            if pages:
                page_text = deps.read_pages(pages[:4], budget // 3)
                if page_text:
                    blob += "\n\n## Pages that answer cited (for accuracy)\n\n" + page_text
            return LessonEvidence(blob, "lesson:prior_answer", True, CLOSED_TOOLS)
        target = "document"

    if target == "conversation":
        if deps.answers:
            blob = _answers_block(deps.answers, "Source for this lesson: everything answered in this chat", budget)
            return LessonEvidence(blob, "lesson:conversation", True, CLOSED_TOOLS)
        target = "document"

    if target == "pasted_text":
        text = (deps.user_message or "").strip()
        if len(text) >= 80:
            blob = "## Source for this lesson: the text the teacher pasted\n\n" + text[:budget]
            return LessonEvidence(blob, "lesson:pasted_text", True, ("update_lesson_tool",))
        target = "document"

    if target == "lesson":
        title, text = deps.lesson_text(plan.lesson_ref)
        if text:
            blob = f'## Source for this new material: the existing lesson "{title}"\n\n' + text[:budget]
            return LessonEvidence(blob, "lesson:from_lesson", True, CLOSED_TOOLS)
        target = "document"

    if target == "pages" and plan.page_start:
        start = plan.page_start
        end = plan.page_end if plan.page_end and plan.page_end >= start else start
        total = deps.num_pages
        if total and start > total:
            note = f"The document has {total} pages, so page {start} does not exist."
            blob = (
                f"## Requested pages\n({note} Tell the teacher that and offer pages 1-{total}; "
                "do not write a lesson from invented content.)"
            )
            return LessonEvidence(blob, "lesson:pages_missing", True, ("update_lesson_tool",), note)
        if total:
            end = min(end, total)
        cap = max_pages()
        pages = list(range(start, end + 1))[:cap]
        text = deps.read_pages(pages, budget)
        if text:
            blob = f"## Source for this lesson: pages {start}-{pages[-1]}\n\n{text}"
            note = ""
            if end > pages[-1]:
                note = (
                    f"The teacher asked for pages {start}-{end}; this lesson covers pages "
                    f"{start}-{pages[-1]}. Say so at the end and offer the next lesson for pages "
                    f"{pages[-1] + 1}-{end}."
                )
                blob += "\n\n" + note
            return LessonEvidence(blob, "lesson:pages", True, CLOSED_TOOLS, note)
        target = "document"

    if target == "topic" and plan.topic:
        result = None
        try:
            result = deps.teach_topic(plan.topic)
        except Exception as ex:
            logger.warning("lesson evidence: teach_topic failed for %r: %s", plan.topic, ex)
        body = _topic_block(result, budget)
        if body:
            blob = f"## Source for this lesson: the document's sections on {plan.topic}\n\n{body}"
            return LessonEvidence(blob, "lesson:topic_sections", False)
        # No heading matched (or the document has no headings): one search for the topic.
        found = deps.search(plan.topic)
        if found:
            blob = f"## Source for this lesson: passages about {plan.topic}\n\n{found}"
            return LessonEvidence(blob, "lesson:topic_search", False)
        target = "document"

    if target == "whole_document":
        overview = deps.whole_document()
        if overview:
            blob = (
                "## Source for this lesson: the whole document\n\n" + overview[:budget] +
                "\n\nA whole document is too much for one lesson. Write an overview lesson of "
                "its main parts, then end with a numbered list of follow-up lessons (one per "
                "main part, with pages) the teacher can ask for next."
            )
            return LessonEvidence(blob, "lesson:whole_document", False)
        target = "document"

    query = plan.request or deps.user_message
    blob = deps.default_prefetch(query) if query else ""
    return LessonEvidence(blob, "lecture_evidence", False)


def options_reply(
    answers: Sequence[Dict[str, Any]],
    topics: Sequence[str],
    *,
    num_pages: Optional[int],
    language: Optional[str],
) -> str:
    """Reply to a lesson request with no source: offer concrete choices, never search."""
    roman = language == "roman_urdu"
    lines = [
        "Main lesson bana deta hoon. Kis cheez ka lesson chahiye?" if roman
        else "I can make that lesson. What should it be built from?"
    ]
    if answers:
        recent = list(answers)[-3:]
        label = "Upar ke kisi jawab se:" if roman else "From an earlier answer:"
        lines.append(label)
        lines.extend(f'- A{a["n"]}: "{a["title"]}"' for a in recent)
    if topics:
        label = "Document ke kisi topic par:" if roman else "On a topic from the document:"
        lines.append(label)
        lines.extend(f"- {t}" for t in list(topics)[:6])
    if num_pages:
        # The example range must exist in this document (an 8-page PDF was offered "pages 10-15").
        first, last = (10, 15) if num_pages >= 15 else (1, max(1, min(3, num_pages)))
        example = f"{first}-{last}" if last > first else str(first)
        lines.append(
            f"- Kisi page range se (jaise pages {example}; document mein {num_pages} pages hain)" if roman
            else f"- From a page range (for example pages {example}; the document has {num_pages} pages)"
        )
    lines.append(
        "- Poore document ka overview lesson" if roman else "- An overview lesson of the whole document"
    )
    lines.append(
        "Grade, waqt (jaise 40 minute) ya format (lesson plan, worksheet, quiz) bhi bata dein to "
        "usi hisaab se banaunga." if roman
        else "You can also tell me the grade, duration (e.g. 40 minutes) or format (lesson plan, "
        "worksheet, quiz)."
    )
    return "\n".join(lines)
