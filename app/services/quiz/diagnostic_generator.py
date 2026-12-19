"""Generate diagnostic MCQs from PDF section content (A-318)."""
from __future__ import annotations

import logging
import re
from typing import List, Optional

from pydantic import ValidationError

from app.services.quiz.models import MCQBatchResult, MCQQuestion
from app.services.quiz.retry_utils import (
    format_validation_errors,
    invoke_structured,
    retry_on_validation_error,
)
from app.utils.groq_rate_limit import invoke_with_groq_rate_limit
from app.utils.llm_factory import get_chat_model
from app.utils.rag_vectorstore import query_all_chunks

logger = logging.getLogger(__name__)

_MAX_CONTEXT_CHARS = 6000

# "the graph shown", "Figure 7", "in the diagram": the student would need a picture that is not on screen.
_UNSEEN_FIGURE_RE = re.compile(
    r"\b(?:figure|fig\.|table|diagram|graph|chart|picture|image)\s*#?\d"
    r"|\b(?:shown|given|drawn|pictured|illustrated|depicted|plotted)\s+(?:in|on|by|below|above)\s+(?:the\s+|this\s+)?"
    r"(?:figure|graph|diagram|table|chart|picture|image|sketch)"
    r"|\b(?:in|from|on|using|of|to)\s+the\s+(?:figure|diagram|picture|image|chart|table|sketch)\b"
    r"|\b(?:in|from|on)\s+the\s+graph\b(?!\s+of\b)"
    r"|\bthe\s+(?:graph|figure|diagram|curve|sketch)\s+(?:shown|below|above)\b",
    re.I,
)


def refers_to_unseen_figure(text: Optional[str]) -> bool:
    """The question needs a picture from the PDF that the student cannot see."""
    return bool(_UNSEEN_FIGURE_RE.search(text or ""))

_CONTENT_MCQ_PROMPT = """{opening_rule}

Topic / section: {topic}
{level_line}
Content:
{content}

Rules:
{quantity_rule}
- Each question must have exactly 4 unique options labeled A, B, C, D.
- Pitch every question at the target difficulty and grade level above. Do NOT
  drift easier or harder, and do NOT use skills from a higher grade.
- One clearly correct answer per question grounded in the content.
- Distractors should reflect common student mistakes.
- Option text must be the FULL choice, never only "A"/"B"/"C"/"D".
- Do NOT prefix option text with the letter (write "a repeating decimal", not "B (a repeating decimal)").
- Put LaTeX ONLY in latex fields (\\frac, \\sqrt, \\dots, \\log, \\times). Keep question_text and option text readable with normal spaces between words (e.g. "1/2 × 2/3 = 1/3", not "1/2x2/3=2/3").
- Prefer readable plain text with spaces for simple arithmetic; use latex fields for stacked fractions and equations.
- Never copy a whole English sentence into a latex field with the spaces removed.
- Set conversion_confidence between 0 and 1 for each question (numeric only, e.g. 0.9 — never words like "nine").
- Set learning_concept to a short student-friendly skill name (3-8 words) for what the question tests — not the PDF heading or document title.
- Do not invent facts not supported by the content.
- The student sees only the question and its options, never the PDF pages. Never ask about a graph,
  figure, table or diagram "shown" or by its number (Figure 7, Table 2): write the equation, values
  or points it gives into the question instead.
{grounding_rule}
- Do NOT copy or lightly rephrase any question listed under "Already used (avoid repeating)".
{retry_hint}

Already used (avoid repeating):
{exclude_block}
"""


def get_section_text(
    thread_id: str,
    user_id: int,
    topic_name: str,
    page: Optional[int] = None,
    max_chars: int = _MAX_CONTEXT_CHARS,
    require_topic_match: bool = False,
) -> str:
    """Collect RAG chunk text for a PDF topic heading."""
    chunks = query_all_chunks(thread_id=str(thread_id), user_id=user_id)
    if not chunks:
        return ""

    selected = []
    if page is not None:
        try:
            page_int = int(page)
            selected = [c for c in chunks if int(c.get("page") or 0) == page_int]
        except (TypeError, ValueError):
            selected = []

    topic_lower = re.sub(r"\s+", " ", (topic_name or "").strip().lower())
    if not selected and topic_lower:
        selected = [
            c
            for c in chunks
            if topic_lower in re.sub(r"\s+", " ", (c.get("text") or "").lower())
            or topic_lower in re.sub(r"\s+", " ", (c.get("content") or "").lower())
        ]

    if require_topic_match and selected and page is None:
        # A heading and its explanation are often separate RAG chunks on the
        # same PDF page. Include that page's text, while never using the first
        # unrelated chunks as a substitute for a missing heading.
        def _page_number(chunk: dict) -> Optional[int]:
            try:
                return int(chunk["page"]) if chunk.get("page") is not None else None
            except (TypeError, ValueError):
                return None

        matched_pages = {_page_number(c) for c in selected} - {None}
        if matched_pages:
            page_size = {
                p: sum(
                    len(c.get("text") or c.get("content") or "")
                    for c in chunks if _page_number(c) == p
                )
                for p in matched_pages
            }
            best_page = max(matched_pages, key=lambda p: page_size[p])
            selected = [c for c in chunks if _page_number(c) == best_page]
        else:
            matched_ids = {id(c) for c in selected}
            positions = {i for i, c in enumerate(chunks) if id(c) in matched_ids}
            near = {j for i in positions for j in range(max(0, i - 1), min(len(chunks), i + 3))}
            selected = [c for i, c in enumerate(chunks) if i in near]

    if not selected:
        if require_topic_match:
            return ""
        selected = chunks[:12]

    def _chunk_key(c: dict) -> tuple:
        return (
            int(c.get("page") or 0),
            int(c.get("chunk_index") or c.get("id") or 0),
        )

    parts = []
    for c in sorted(selected, key=_chunk_key):
        text = (c.get("text") or c.get("content") or "").strip()
        if text:
            parts.append(text)

    combined = "\n\n".join(parts).strip()
    if len(combined) > max_chars:
        combined = combined[:max_chars] + "\n[... truncated ...]"
    return combined


def _level_line(
    difficulty: Optional[str],
    grade_level: Optional[str],
    difficulty_ladder: Optional[List[str]] = None,
) -> str:
    parts = []
    if grade_level:
        parts.append(f"Grade level: {grade_level}")
    if difficulty_ladder:
        rungs = ", ".join(f"#{i + 1} {d}" for i, d in enumerate(difficulty_ladder))
        parts.append(
            "Return the questions ordered from easiest to hardest by this "
            f"exact ladder: {rungs}. Do not deviate from this order or these levels."
        )
    elif difficulty:
        parts.append(f"Target difficulty: {difficulty}")
    return ("\n".join(parts) + "\n") if parts else ""


def generate_mcqs_from_content(
    content: str,
    topic: str,
    count: int,
    difficulty: Optional[str] = None,
    grade_level: Optional[str] = None,
    difficulty_ladder: Optional[List[str]] = None,
    exclude_question_texts: Optional[List[str]] = None,
    strict_grounding: bool = False,
) -> List[MCQQuestion]:
    """Generate validated MCQs from PDF section text using structured LLM output.

    ``difficulty_ladder`` (e.g. ``["easy", "medium", "hard"]``) asks for one
    question per rung in that order; it overrides ``count``.
    """
    if not content.strip():
        raise ValueError(f"No content available for topic: {topic}")
    if difficulty_ladder:
        count = len(difficulty_ladder)
    if count < 1:
        return []
    if count > 10:
        count = 10

    llm = get_chat_model(temperature=0.4, max_tokens=8192)
    retry_hint = ""
    level_line = _level_line(difficulty, grade_level, difficulty_ladder)
    exclude = exclude_question_texts or []
    exclude_block = (
        "\n".join(f"- {t[:200]}" for t in exclude[:20])
        if exclude
        else "(none)"
    )

    def _invoke() -> MCQBatchResult:
        prompt = _CONTENT_MCQ_PROMPT.format(
            count=count,
            topic=topic,
            content=content,
            level_line=level_line,
            retry_hint=retry_hint,
            exclude_block=exclude_block,
            opening_rule=(
                f"Generate up to {count} new multiple-choice practice question(s) based ONLY on the educational content below."
                if strict_grounding else
                f"Generate exactly {count} multiple-choice diagnostic question(s) based ONLY on the educational content below."
            ),
            quantity_rule=(
                "- Return fewer questions, or an empty questions list, if the content does not support the requested count."
                if strict_grounding else
                f"- Return exactly {count} questions — no fewer. If content is thin, still produce {count} distinct items by covering different facts/skills from the text."
            ),
            grounding_rule=(
                "- Every tested fact, method, and correct answer must be supported by the content above. "
                "Do not fill gaps from general topic knowledge."
                if strict_grounding else ""
            ),
        )
        # invoke_structured recovers Groq tool_use_failed / broken JSON args.
        batch: MCQBatchResult = invoke_with_groq_rate_limit(
            lambda: invoke_structured(llm, MCQBatchResult, prompt),
            description=f"diagnostic MCQ gen ({topic})",
        )
        if not batch.questions:
            if strict_grounding:
                return batch
            raise ValidationError.from_exception_data(
                "MCQBatchResult",
                [{"type": "value_error", "loc": ("questions",), "msg": "No questions generated", "input": []}],
            )
        # Prefer exact count, but accept a short batch so the outer loop can retry/top-up.
        if len(batch.questions) > count:
            batch.questions = batch.questions[:count]
        return batch

    def _on_retry(exc: ValidationError, attempt: int) -> None:
        nonlocal retry_hint
        retry_hint = (
            f"\nPrevious attempt {attempt} failed: {format_validation_errors(exc)}. Fix these issues."
        )

    batch = retry_on_validation_error(_invoke, max_retries=2, on_retry=_on_retry)
    kept = [q for q in batch.questions if not refers_to_unseen_figure(q.question_text)]
    if len(kept) < len(batch.questions):
        logger.warning(
            "Dropped %d of %d MCQ(s) that point at a figure the student cannot see: %s",
            len(batch.questions) - len(kept), len(batch.questions),
            [q.question_text[:80] for q in batch.questions if q not in kept],
        )
    return kept
