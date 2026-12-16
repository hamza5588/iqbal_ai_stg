"""
Collect eligible assistant answers from checkpoint messages for combine (pure logic).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Collection, Literal, Optional, Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from app.utils.chat_messages import (
    LEGACY_RECOVERY_PROMPT,
    ROUTE_FALLBACKS,
    get_message_kind,
    is_error_message,
    is_error_text,
    is_legacy_recovery_message,
    message_text,
)
from app.utils.chat_reply_resolution import (
    classify_reply,
    detect_language,
    fixed_text,
    is_fixed_notice,
    lesson_command,
    normalize_reply,
)
from app.utils.chat_response_cleaning import clean_user_reply
from app.utils.chat_turn import read_lesson_outcome, turn_identity
from app.utils.gk_consent import closing_gk_offer

_INCLUDE_KINDS = frozenset({"answer"})

_BACK_REFERENCE_REQUESTS = frozenset({
    "previous to that",
    "before that",
    "the one before that",
})

_COMBINE_HEADING_MARKERS = (
    "# combined answers from this chat",
    "# is chat ke milay huay jawab",
    "# اس چیٹ کے ملے ہوئے جوابات",
    "# partial combined answers",
    "# adhooray milay huay jawab",
    "# نامکمل ملے ہوئے جوابات",
)

_RECAP_USER = re.compile(
    r"(?:\b(?:recap|summar(?:y|ise|ize))\b.{0,40}\b(?:conversation|chat|discussion)\b"
    r"|\b(?:conversation|chat)\b.{0,20}\b(?:recap|summary)\b)",
    re.IGNORECASE,
)

_ERROR_ANSWER_USER = re.compile(
    r"\b(?:summar(?:y|ise|ize)|explain)\b.{0,30}\b(?:last|previous|your)\b.{0,20}\banswer\b",
    re.IGNORECASE,
)

_GREETING_ACK = re.compile(
    r"^(?:hi|hello|hey|salam|assalam|thanks|thank you|you'?re welcome|okay|ok|theek hai|shukriya)\b",
    re.IGNORECASE,
)

_BARE_REFUSAL = re.compile(
    r"^(?:the document does(?:n't| not)|i can(?:n't| not)|this (?:pdf|document) does(?:n't| not))"
    r".{0,120}\.?$",
    re.IGNORECASE | re.DOTALL,
)

_NEGATE_COMBINE = re.compile(
    r"\b(?:don'?t|do\s+not|never|mat)\b.{0,30}\b(?:combine|merge|jor)",
    re.IGNORECASE | re.UNICODE,
)
_MATH_COMBINE = re.compile(r"\bcombine\s+like\s+terms\b", re.IGNORECASE)
_PDF_COMBINE = re.compile(
    r"\b(?:chapter|chapters|page|pages|section|pdf|document)\b",
    re.IGNORECASE,
)
_COMBINE_VERB = re.compile(
    r"\b(?:combine|merge|put\s+together|compile|jorna|jor|milao|mila)\b",
    re.IGNORECASE | re.UNICODE,
)
_ASSISTANT_ANSWERS = re.compile(
    r"(?:\byour\b|\bapke\b|\bapne\b|\bmere\b|\bاپنے\b).{0,50}\b(?:answers?|jawab|جواب)",
    re.IGNORECASE | re.UNICODE,
)
_MY_ANSWERS = re.compile(r"\bmy\s+answers\b|\bmer[ei]\s+jawab", re.IGNORECASE | re.UNICODE)
_SO_FAR = re.compile(
    r"whatever\s+you\s+have\s+given\s+me\s+so\s+far|jo\s+bhi\s+ab\s+tak",
    re.IGNORECASE,
)
_COMPLETE_PDF = re.compile(
    r"\b(?:give\s+me\s+the\s+)?complete\s+document\b(?!.{0,60}(?:answers?|jawab|جواب))",
    re.IGNORECASE,
)
_AMBIGUOUS_BOTH = re.compile(
    r"combine\s+everything\s+into\s+a\s+complete\s+document",
    re.IGNORECASE,
)
_FALLBACK_COMBINE = re.compile(
    r"(?:combine|merge|put\s+together|compile|jorna|milao).{0,100}"
    r"(?:your\s+(?:previous\s+|last\s+|earlier\s+)?answers|both\s+answers\s+you\s+gave|"
    r"apne\s+(?:pichle\s+|sare\s+)?jawab|اپنے\s+جواب)",
    re.IGNORECASE | re.UNICODE,
)
_RECAP_SHORT = re.compile(
    r"\b(?:recap|short(?:er)?\s+(?:version|summary))\b.{0,40}\b(?:answers?|jawab)",
    re.IGNORECASE | re.UNICODE,
)
_ONE_ANSWER_SUMMARY = re.compile(
    r"\b(?:summar(?:y|ise|ize)|explain)\b.{0,25}\b(?:your\s+)?(?:last|previous)\s+answer\b",
    re.IGNORECASE,
)
_NUMBER_WORDS = {"two": 2, "do": 2, "three": 3, "teen": 3, "four": 4, "char": 4, "chaar": 4,
                 "five": 5, "paanch": 5, "panch": 5}
_LAST_N = re.compile(
    r"\b(?:last|previous|pichle|pichhle|akhri|aakhri)\s+(\d{1,3}|two|three|four|five|do|teen|chaar|char|paanch|panch)\b",
    re.IGNORECASE | re.UNICODE,
)
_LAST_TWO = re.compile(r"\blast\s+two\b", re.IGNORECASE)
_QUOTED_TITLE = re.compile(r'"([^"]{3,120})"')
_LAST_WORDS = {"first", "second", "third", "1st", "2nd", "3rd"}
_MAX_NUMBER = 100


@dataclass(frozen=True)
class CombineSelection:
    answers: tuple[SourceAnswer, ...]
    status: Literal["ok", "unclear", "invalid", "empty", "recap", "ask_source", "none"]


@dataclass(frozen=True)
class SourceAnswer:
    number: int
    title: str
    request: str
    text: str
    message_id: Optional[str] = None


@dataclass(frozen=True)
class CombineRequest:
    mode: str
    n: Optional[int] = None
    numbers: tuple[int, ...] = ()
    title: Optional[str] = None
    language: str = "en"


@dataclass(frozen=True)
class _TurnCandidate:
    request: str
    raw_text: str
    message_id: Optional[str]
    kind: str
    wrote_lesson: bool
    index: int
    ai_message: Optional[AIMessage] = None
    # The request was a bare "yes"; it carries the offered question as its title.
    inherited: bool = False


def _normalize_request(text: str) -> str:
    return normalize_reply(text or "").strip()


def _is_back_reference_request(text: str) -> bool:
    return _normalize_request(text) in _BACK_REFERENCE_REQUESTS


def _visible_ai_tail(tail: Sequence[BaseMessage]) -> Optional[AIMessage]:
    for message in reversed(tail):
        if not isinstance(message, AIMessage):
            continue
        if getattr(message, "tool_calls", None):
            continue
        if get_message_kind(message) in {"guard_rejection", "status"}:
            continue
        if is_error_message(message):
            continue
        text = message_text(message).strip()
        if not text:
            continue
        return message
    return None


def _looks_combined(text: str) -> bool:
    low = (text or "").strip().casefold()
    if not low.startswith("#"):
        return False
    first = low.split("\n", 1)[0].strip()
    return any(first.startswith(marker) for marker in _COMBINE_HEADING_MARKERS)


def _looks_lesson_text(text: str, *, wrote_lesson: bool) -> bool:
    if not wrote_lesson:
        return False
    stripped = (text or "").strip()
    if len(stripped) < 80:
        return False
    low = stripped.casefold()
    if re.search(r"^#\s+(?:lesson|lecture|unit|chapter)\b", low, re.MULTILINE):
        return True
    if "lesson objectives" in low or "learning outcomes" in low:
        return True
    return len(stripped) > 1200 and stripped.count("\n## ") >= 2


def _question_only_clarification(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped or len(stripped) > 240:
        return False
    if is_fixed_notice(stripped):
        return True
    if stripped.endswith("?") or stripped.endswith("؟"):
        if len(stripped) > 90 or stripped.count("\n") >= 2:
            return False
        if re.search(r"\[[\d,\s]+\]|\(p\.?\s*\d", stripped, re.IGNORECASE):
            return False
        parts = [p.strip() for p in re.split(r"(?<=[.!?؟])\s+", stripped) if p.strip()]
        if len(parts) >= 2 and len(parts[0]) > 20:
            return False
        body = stripped.rstrip("?؟").strip()
        if len(body) < 160 and body.count("\n") <= 1:
            return True
    return False


def _bare_refusal_or_offer(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped or len(stripped) > 200:
        return False
    if closing_gk_offer(stripped) and len(stripped) < 180:
        return True
    return bool(_BARE_REFUSAL.match(stripped))


def _greeting_or_ack(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped or len(stripped) > 80:
        return False
    if is_fixed_notice(stripped):
        return True
    for key in ("THANKS", "OKAY", "DECLINE"):
        for lang in ("en", "roman", "ur"):
            if stripped == fixed_text(key, lang):
                return True
    return bool(_GREETING_ACK.match(stripped))


def _status_text(text: str) -> bool:
    stripped = (text or "").strip()
    return stripped in {
        "Lesson finalized. It is being added to My Lessons now.",
        "Your lesson draft was updated.",
    }


def classify_answer_kind(
    text: str,
    *,
    request: str,
    intent: Optional[str],
    wrote_lesson: bool,
) -> str:
    """Return a source kind: answer, or a specific exclusion kind."""
    if isinstance(text, AIMessage):
        kind = get_message_kind(text)
        body = message_text(text)
    else:
        kind = None
        body = text or ""
    if kind:
        if kind == "answer":
            return "answer"
        return kind
    if is_error_text(body) or is_error_message(AIMessage(content=body)):
        return "error"
    if _status_text(body):
        return "status"
    if _looks_combined(body):
        return "combined"
    if intent in ("lesson_generation", "lesson_modification") and _looks_lesson_text(body, wrote_lesson=wrote_lesson):
        return "lesson"
    if _greeting_or_ack(body):
        return "acknowledgement"
    if _bare_refusal_or_offer(body) and not re.search(r"\[[\d,\s]+\]", body):
        return "refusal"
    if _question_only_clarification(body):
        return "clarification"
    if intent == "meta_conversation" and _RECAP_USER.search(request or ""):
        return "recap"
    if _ERROR_ANSWER_USER.search(request or "") and is_error_text(body):
        return "error"
    if closing_gk_offer(body):
        before = re.split(r"\n\s*\n", body.strip())
        if len(before) > 1:
            return "answer"
    if intent in ("meta_conversation", "own_answer_followup") and len(body) < 220 and "?" not in body:
        if re.search(r"\b(?:recap|summary|overview)\b", body, re.IGNORECASE):
            return "recap"
    return "answer"


def _clean_source_once(text: str) -> Optional[str]:
    cleaned = clean_user_reply(text or "")
    if not cleaned or not cleaned.strip():
        return None
    if cleaned in ROUTE_FALLBACKS:
        return None
    if is_error_text(cleaned):
        return None
    return cleaned


def _safe_title(request: str, *, version: int = 1) -> str:
    one_line = " ".join((request or "").split())
    if len(one_line) > 80:
        one_line = one_line[:77].rstrip() + "..."
    if version > 1:
        one_line = f"{one_line} (version {version})"
    return one_line or "Answer"


def _iter_turns(messages: Sequence[BaseMessage]) -> list[_TurnCandidate]:
    turns: list[_TurnCandidate] = []
    index = 0
    length = len(messages)
    previous_request = ""
    while index < length:
        message = messages[index]
        if not isinstance(message, HumanMessage):
            index += 1
            continue
        if is_legacy_recovery_message(message) or message_text(message).strip() == LEGACY_RECOVERY_PROMPT:
            index += 1
            continue
        request = message_text(message).strip()
        inherited = False
        if previous_request and classify_reply(request).kind in {"strong_yes", "weak_yes"}:
            # A bare "yes" to an offer answers the question asked before it: title the answer
            # with that question, not "Answer 4" with no title (live, a general-knowledge reply).
            request = previous_request
            inherited = True
        previous_request = request
        start = index
        index += 1
        while index < length and isinstance(messages[index], HumanMessage):
            if message_text(messages[index]).strip() == request and not any(
                isinstance(messages[j], AIMessage) and not getattr(messages[j], "tool_calls", None)
                for j in range(start + 1, index)
            ):
                index += 1
                continue
            break
        while index < length and not isinstance(messages[index], HumanMessage):
            index += 1
        segment_end = index
        tail = messages[start + 1 : segment_end]
        ai = _visible_ai_tail(tail)
        if ai is None:
            continue
        turn_key, _, _, _ = turn_identity(messages[:segment_end])
        outcome = read_lesson_outcome(messages[:segment_end], turn_key)
        wrote = outcome.finalize == "success" or outcome.update == "success"
        turns.append(
            _TurnCandidate(
                request=request,
                raw_text=message_text(ai),
                message_id=getattr(ai, "id", None),
                kind="pending",
                wrote_lesson=wrote,
                index=start,
                ai_message=ai,
                inherited=inherited,
            )
        )
    return turns


def collect_source_answers(messages_before_current) -> tuple[SourceAnswer, ...]:
    """Collect eligible cleaned answers before the current user turn."""
    messages = list(messages_before_current or [])
    turns = _iter_turns(messages)
    eligible: list[_TurnCandidate] = []
    prior_sources = 0
    for turn in turns:
        ai_msg = turn.ai_message
        kind = classify_answer_kind(
            ai_msg or turn.raw_text,
            request=turn.request,
            intent=None,
            wrote_lesson=turn.wrote_lesson,
        )
        if kind not in _INCLUDE_KINDS:
            continue
        if _is_back_reference_request(turn.request) and prior_sources > 0:
            continue
        if ai_msg is not None and get_message_kind(ai_msg) == "answer":
            cleaned = (turn.raw_text or "").strip()
            if not cleaned or cleaned in ROUTE_FALLBACKS or is_error_text(cleaned):
                continue
        else:
            cleaned = _clean_source_once(turn.raw_text)
            if cleaned is None:
                continue
        eligible.append(
            _TurnCandidate(
                request=turn.request,
                raw_text=cleaned,
                message_id=turn.message_id,
                kind="answer",
                wrote_lesson=False,
                index=turn.index,
                inherited=turn.inherited,
            )
        )
        prior_sources += 1
    if not eligible:
        return ()
    newest_index: dict[str, int] = {}
    for idx, item in enumerate(eligible):
        newest_index[item.raw_text] = idx
    deduped = [item for idx, item in enumerate(eligible) if newest_index[item.raw_text] == idx]
    version_counter: dict[str, int] = {}
    numbered: list[SourceAnswer] = []
    for num, item in enumerate(deduped, start=1):
        key = _normalize_request(item.request)
        if item.inherited:
            # Its title is the offered question, whose own reply (the offer) is not an answer:
            # live, "(version 2)" appeared after that offer was left out of the combine.
            version = 1
        else:
            version_counter[key] = version_counter.get(key, 0) + 1
            version = version_counter[key]
        numbered.append(
            SourceAnswer(
                number=num,
                title=_safe_title(item.request, version=version),
                request=item.request,
                text=item.raw_text,
                message_id=item.message_id,
            )
        )
    return tuple(numbered)


def _norm_title(text: str) -> str:
    return " ".join(normalize_reply(text or "").split()).casefold()


def _matches_fixed_key(text: str, key: str) -> bool:
    cleaned = clean_user_reply(text or "")
    for lang in ("en", "roman", "ur"):
        if cleaned == fixed_text(key, lang):
            return True
    return False


def previous_offers_answer_numbers(previous: Optional[BaseMessage]) -> bool:
    """True when the latest assistant reply invited a numeric answer pick."""
    if not isinstance(previous, AIMessage):
        return False
    body = message_text(previous)
    if _matches_fixed_key(body, "CHOOSE_ANSWERS") or _matches_fixed_key(body, "BAD_ANSWER_NUMBER"):
        return True
    if _looks_combined(body):
        return True
    if re.search(r"##\s*answer\s+\d+", body, re.IGNORECASE):
        return True
    return False


def _parse_pick_numbers(text: str) -> Optional[tuple[int, ...]]:
    raw = (text or "").strip()
    nums: set[int] = set()
    if re.search(r"\b0\b", raw) or re.search(r"(?:^|\s)-\d+\b", raw):
        return None
    for match in re.finditer(r"\b(\d{1,3})\s*-\s*(\d{1,3})\b", raw, re.IGNORECASE):
        start, end = int(match.group(1)), int(match.group(2))
        if start < 1 or end > _MAX_NUMBER or end < start:
            return None
        nums.update(range(start, end + 1))
    for token in re.findall(r"\b(\d{1,3})\b", raw):
        n = int(token)
        if n < 1 or n > _MAX_NUMBER:
            return None
        nums.add(n)
    words = normalize_reply(raw).split()
    ord_map = {"first": 1, "second": 2, "third": 3, "1st": 1, "2nd": 2, "3rd": 3}
    for word in words:
        if word in ord_map:
            nums.add(ord_map[word])
    if not nums:
        return None
    return tuple(sorted(nums))


def _is_bare_number_pick(text: str) -> bool:
    norm = normalize_reply(text)
    if not norm:
        return False
    return bool(
        re.fullmatch(
            r"(?:\d{1,3}(?:\s*(?:,|and|aur|و)\s*\d{1,3})*|\d{1,3}\s*-\s*\d{1,3}|first|second|third|1st|2nd|3rd)",
            norm,
            re.IGNORECASE,
        )
    )


def _extract_title_query(text: str) -> Optional[str]:
    quoted = _QUOTED_TITLE.search(text or "")
    if quoted:
        return quoted.group(1).strip()
    match = re.search(r"\bonly\s+the\s+(.+?)\s+one\b", text or "", re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return None


def parse_combine_request(
    text: str,
    *,
    scope: Optional[str] = None,
    router_n: Optional[int] = None,
    previous: Optional[BaseMessage] = None,
) -> Optional[CombineRequest]:
    """Parse a combine selection request from user text and router scope."""
    raw = (text or "").strip()
    if not raw:
        return None
    norm = normalize_reply(raw)
    prev_text = message_text(previous) if previous else ""
    language = detect_language(raw, previous=prev_text)

    if _NEGATE_COMBINE.search(norm) or (
        re.search(r"\b(?:don t|dont|do not|never|mat)\b", norm) and _COMBINE_VERB.search(norm)
    ):
        return None
    if _MATH_COMBINE.search(norm):
        return None
    if lesson_command(raw) in {"save_combined", "from_answers"}:
        return None
    if _ONE_ANSWER_SUMMARY.search(norm):
        return CombineRequest(mode="none", language=language)
    if _RECAP_SHORT.search(norm):
        return CombineRequest(mode="recap", language=language)
    if _MY_ANSWERS.search(norm):
        return CombineRequest(mode="ask_source", language=language)
    if _AMBIGUOUS_BOTH.search(norm) and not _ASSISTANT_ANSWERS.search(norm):
        return CombineRequest(mode="ask_source", language=language)
    if _COMPLETE_PDF.search(norm) and not _ASSISTANT_ANSWERS.search(norm):
        return None

    combine_intent = bool(scope in {"combine_answers", "combine_selected_answers"})
    if not combine_intent:
        combine_intent = bool(
            _FALLBACK_COMBINE.search(norm)
            or _SO_FAR.search(norm)
            or (_COMBINE_VERB.search(norm) and _ASSISTANT_ANSWERS.search(norm))
            or re.search(
                r"complete\s+document.{0,60}(?:answers?|jawab|جواب)",
                norm,
                re.IGNORECASE | re.UNICODE,
            )
        )
    if not combine_intent:
        return None
    if _PDF_COMBINE.search(norm) and not _ASSISTANT_ANSWERS.search(norm):
        return None

    if _LAST_N.search(norm) or _LAST_TWO.search(norm):
        if _LAST_TWO.search(norm):
            n = 2
        else:
            word = _LAST_N.search(norm).group(1).casefold()
            n = _NUMBER_WORDS[word] if word in _NUMBER_WORDS else int(word)
        return CombineRequest(mode="last_n", n=min(max(n, 1), _MAX_NUMBER), language=language)

    if scope == "combine_answers":
        if router_n is not None and router_n > 0:
            return CombineRequest(mode="last_n", n=min(router_n, _MAX_NUMBER), language=language)
        return CombineRequest(mode="all", language=language)

    title = _extract_title_query(raw)
    numbers = _parse_pick_numbers(raw)
    bare = _is_bare_number_pick(raw)

    if bare and not previous_offers_answer_numbers(previous):
        return CombineRequest(mode="unclear", language=language)
    if numbers:
        if router_n is not None and router_n > 0 and router_n != len(numbers):
            return CombineRequest(mode="unclear", language=language)
        return CombineRequest(mode="numbers", numbers=numbers, language=language)
    if title:
        return CombineRequest(mode="title", title=title, language=language)
    if scope == "combine_selected_answers":
        return CombineRequest(mode="unclear", language=language)
    return CombineRequest(mode="all", language=language)


def select_combine_answers(
    request: CombineRequest,
    answers: Sequence[SourceAnswer],
    *,
    previous: Optional[BaseMessage] = None,
) -> CombineSelection:
    """Resolve a parsed combine request to concrete source answers."""
    items = tuple(answers or ())
    if request.mode in {"none", "recap", "ask_source"}:
        return CombineSelection((), request.mode)  # type: ignore[arg-type]
    if not items:
        return CombineSelection((), "empty")
    if request.mode == "unclear":
        return CombineSelection((), "unclear")

    if request.mode == "all":
        return CombineSelection(items, "ok")
    if request.mode == "last_n":
        n = max(int(request.n or 1), 1)
        if n >= len(items):
            return CombineSelection(items, "ok")
        return CombineSelection(items[-n:], "ok")

    if request.mode == "numbers":
        wanted = set(request.numbers)
        if not wanted:
            return CombineSelection((), "unclear")
        picked = tuple(a for a in items if a.number in wanted)
        if not picked or len(picked) != len(wanted):
            return CombineSelection((), "invalid")
        return CombineSelection(picked, "ok")

    if request.mode == "title":
        target = _norm_title(request.title or "")
        if not target:
            return CombineSelection((), "unclear")
        matched = [
            a
            for a in items
            if _norm_title(a.title) == target or _norm_title(a.request) == target
        ]
        if len(matched) == 1:
            return CombineSelection((matched[0],), "ok")
        return CombineSelection((), "unclear")

    return CombineSelection((), "unclear")


def _escape_title_visible(title: str) -> str:
    one = " ".join((title or "").split())
    for ch in ("#", "*", "`", "[", "]"):
        one = one.replace(ch, "")
    if len(one) > 80:
        one = one[:77].rstrip() + "..."
    return one


def _is_vague_request(request: str) -> bool:
    norm = _normalize_request(request)
    if not norm or norm in {"q", "ack", "thanks", "ok", "okay"}:
        return True
    return len(norm) < 4


def _heading_label(answer: SourceAnswer) -> str:
    if _is_vague_request(answer.request):
        return f"Answer {answer.number}"
    safe = _escape_title_visible(answer.title)
    if not safe or safe.casefold() == "answer":
        return f"Answer {answer.number}"
    return safe


def _format_number_ranges(numbers: Sequence[int]) -> str:
    if not numbers:
        return ""
    nums = sorted(set(numbers))
    parts: list[str] = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        parts.append(f"{start}-{prev}" if start != prev else str(start))
        start = prev = n
    parts.append(f"{start}-{prev}" if start != prev else str(start))
    return ", ".join(parts)


def _answer_heading(answer: SourceAnswer, language: str) -> str:
    label = _heading_label(answer)
    # A vague request has no title of its own: "Answer 2: Answer 2" would repeat the number.
    suffix = "" if label == f"Answer {answer.number}" else f": {label}"
    return fixed_text("ANSWER_HEADING", language, number=str(answer.number), suffix=suffix)


def _list_line(answer: SourceAnswer) -> str:
    label = _heading_label(answer)
    return f"{answer.number}. {label}"


def _assemble_body(prefix: Sequence[str], picked: Sequence[SourceAnswer], language: str) -> str:
    chunks = [p for p in prefix if p]
    for answer in picked:
        chunks.append(_answer_heading(answer, language))
        chunks.append(answer.text)
    return "\n\n".join(chunks)


def _intro_text(
    request: CombineRequest,
    picked: Sequence[SourceAnswer],
    total_in_chat: int,
) -> str:
    lang = request.language
    if len(picked) == 1 and total_in_chat == 1:
        return fixed_text("COMBINE_ONE_CHAT", lang)
    if len(picked) == 1:
        return fixed_text("COMBINE_ONE_SELECTED", lang)
    return fixed_text("COMBINE_INTRO", lang, n=str(len(picked)))


def _fewer_notice(request: CombineRequest, total_in_chat: int) -> Optional[str]:
    if request.mode != "last_n" or not request.n:
        return None
    if request.n <= total_in_chat:
        return None
    return fixed_text(
        "COMBINE_FEWER",
        request.language,
        asked=str(request.n),
        n=str(total_in_chat),
    )


def _clarification_list(
    answers: Sequence[SourceAnswer],
    language: str,
    *,
    header_key: str,
    max_chars: int,
) -> str:
    header = fixed_text(header_key, language)
    if not answers:
        return header
    total = len(answers)
    first = answers[0].number
    last = answers[-1].number

    def _short_notice(hidden: int) -> str:
        return fixed_text(
            "LIST_SHORTENED",
            language,
            n=str(total),
            first=str(first),
            last=str(last),
            hidden=str(hidden),
        )

    full = "\n".join([header, *(_list_line(a) for a in answers)])
    if len(full) <= max_chars:
        return full

    for shown in range(total, 0, -1):
        body = "\n".join([header, *(_list_line(a) for a in answers[:shown])])
        if shown < total:
            body = f"{body}\n\n{_short_notice(total - shown)}"
        if len(body) <= max_chars:
            return body

    notice = _short_notice(total)
    compact = f"{header}\n\n{notice}"
    if len(compact) <= max_chars:
        return compact
    return notice


def _skipped_notice(skipped: Sequence[SourceAnswer], language: str, key: str = "COMBINE_SKIPPED") -> str:
    if not skipped:
        return ""
    lines = [fixed_text(key, language)]
    lines.extend(f'- "{_escape_title_visible(a.request)}"' for a in skipped)
    return "\n".join(lines)


def combine_reply(
    request: CombineRequest,
    answers: Sequence[SourceAnswer],
    *,
    max_chars: int,
    not_answers: Collection[int] = (),
) -> tuple[str, str]:
    """Render a combined or clarification reply without whole-reply cleaners.

    ``not_answers`` are numbers of earlier replies judged not to be real answers (a question
    back to the user, "not found", a bare offer). "All" / "last N" leave them out and name
    their questions instead; answers the user picks by number or title are kept as asked.
    """
    lang = request.language
    all_answers = tuple(answers or ())
    skip = set(not_answers or ()) if request.mode in {"all", "last_n"} else set()
    skipped_all = tuple(a for a in all_answers if a.number in skip)
    if skip:
        all_answers = tuple(a for a in all_answers if a.number not in skip)
        if not all_answers and skipped_all:
            return _skipped_notice(skipped_all, lang, "COMBINE_ONLY_SKIPPED"), "clarification"
    selection = select_combine_answers(request, all_answers)

    if selection.status == "empty":
        return fixed_text("COMBINE_NONE", lang), "clarification"
    if selection.status == "recap":
        return fixed_text("RECAP_NOT_YET", lang), "clarification"
    if selection.status == "ask_source":
        return fixed_text("ASK_ANSWER_SOURCE", lang), "clarification"
    if selection.status == "none":
        return fixed_text("NO_EARLIER_ANSWER", lang), "clarification"
    if selection.status == "unclear":
        return _clarification_list(
            all_answers,
            lang,
            header_key="CHOOSE_ANSWERS",
            max_chars=max_chars,
        ), "clarification"
    if selection.status == "invalid":
        return _clarification_list(
            all_answers,
            lang,
            header_key="BAD_ANSWER_NUMBER",
            max_chars=max_chars,
        ), "clarification"

    picked = selection.answers
    total_in_chat = len(all_answers)
    # Only name skipped replies that fall inside the range the user asked for.
    first_picked = picked[0].number if picked else 0
    # A question that was answered later (an offer, then "yes" and the real answer) is shown as an
    # answer, so it is not also listed as left out.
    answered = {_normalize_request(a.request) for a in picked}
    skipped_note = _skipped_notice(
        [
            a for a in skipped_all
            if (request.mode == "all" or a.number > first_picked)
            and _normalize_request(a.request) not in answered
        ],
        lang,
    )
    prefix: list[str] = [fixed_text("COMBINE_HEADING", lang)]
    fewer = _fewer_notice(request, total_in_chat)
    if fewer:
        prefix.append(fewer)
    prefix.append(_intro_text(request, picked, total_in_chat))
    prefix.append(skipped_note)

    full = _assemble_body(prefix, picked, lang)
    if len(full) <= max_chars:
        return full, "combined"

    included: list[SourceAnswer] = []
    for answer in picked:
        trial = _assemble_body(prefix, included + [answer], lang)
        if len(trial) <= max_chars:
            included.append(answer)
        else:
            break

    if not included:
        first = picked[0]
        title = _escape_title_visible(_heading_label(first))
        return (
            fixed_text(
                "ANSWER_TOO_LONG",
                lang,
                number=str(first.number),
                title=title,
            ),
            "clarification",
        )

    fitted = list(included)
    while fitted:
        missing = [a.number for a in picked[len(fitted) :]]
        partial_prefix = [
            fixed_text(
                "PARTIAL_HEADING",
                lang,
                k=str(len(fitted)),
                n=str(len(picked)),
            ),
            fixed_text(
                "PARTIAL_NOTICE",
                lang,
                missing_count=str(len(missing)),
                numbers=_format_number_ranges(missing),
            ),
        ]
        if fewer:
            partial_prefix.append(fewer)
        partial_prefix.append(_intro_text(request, picked, total_in_chat))
        partial_prefix.append(skipped_note)
        partial_body = _assemble_body(partial_prefix, fitted, lang)
        if len(partial_body) <= max_chars:
            return partial_body, "combined"
        fitted.pop()

    first = picked[0]
    title = _escape_title_visible(_heading_label(first))
    return (
        fixed_text(
            "ANSWER_TOO_LONG",
            lang,
            number=str(first.number),
            title=title,
        ),
        "clarification",
    )