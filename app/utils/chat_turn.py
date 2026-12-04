"""
The state of one user turn: its ID, its saved data, and the data shared by one HTTP request.

Saved data (`turn_ctx`) is plain JSON in the checkpoint. Anything missing, old or malformed is
ignored, and can never allow a lesson write.
"""
from __future__ import annotations

import contextvars
import copy
import json
import time
from dataclasses import dataclass, field
from threading import Lock
from typing import Any, Collection, Iterable, Optional, Sequence, Union

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from app.utils.chat_messages import (
    get_message_kind,
    is_legacy_recovery_message,
    make_error_message,
    message_text,
    set_message_kind,
)

READ_ONLY_TOOL_NAMES = frozenset({
    "calculator", "rag_tool", "get_page_tool", "list_topics_whole_doc_tool",
    "teach_topic_tool", "count_pdf_words_tool", "count_words_in_text_tool",
})
LESSON_WRITE_TOOL_NAMES = frozenset({"update_lesson_tool", "finalize_lesson_tool"})

TURN_CTX_VERSION = 1
_TURN_CLASSES = frozenset({"write", "qa", "no_tool"})
_MAX_COUNT = 10
_BOOL_FIELDS = (
    "trusted", "lesson_write", "draft_fallback", "skip_prefetch", "used_fallback",
    "read_only_used", "tool_free_used",
)
_GK_OUTCOMES = frozenset({"granted", "declined"})


# --- Turn ID ---------------------------------------------------------------------------

def turn_identity(messages: Sequence[BaseMessage]) -> tuple[str, bool, int, str]:
    """
    Return (turn key, trusted, index of the user message, user text) for the current turn.

    Only a message ID can be trusted with lesson writes. An old internal recovery prompt is
    skipped to find the user's real question; the key is "" if there isn't one.
    """
    trusted = True
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if not isinstance(message, HumanMessage):
            continue
        if is_legacy_recovery_message(message):
            trusted = False
            continue
        text = message_text(message).strip()
        if isinstance(message.id, str) and message.id:
            return f"id:{message.id}", trusted, index, text
        return f"legacy:{index}:{text}", False, index, text
    return "", False, -1, ""


# --- Saved turn data -------------------------------------------------------------------

def new_turn_ctx(turn_id: str, *, trusted: bool, effective_request: str) -> dict:
    """A context with no permissions. The caller adds what this turn is allowed to do."""
    return {
        "v": TURN_CTX_VERSION, "turn_id": turn_id, "trusted": trusted, "turn_class": "no_tool",
        "allowed_tools": [], "lesson_write": False, "draft_fallback": False,
        "effective_request": effective_request, "gk": None,
        "skip_prefetch": False, "used_fallback": False,
        "extra_calls": 0, "read_only_used": False, "tool_free_used": False,
        "event_id": None, "final_message_id": None, "final_kind": None,
    }


def _is_count(value: Any, limit: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= limit


def _valid_gk(value: Any) -> bool:
    if value is None:
        return True
    return (
        isinstance(value, dict)
        and value.get("outcome") in _GK_OUTCOMES
        and all(isinstance(value.get(key), str) for key in ("question", "directive", "claimed_at"))
    )


def read_turn_ctx(state: Any, turn_id: str, known_tools: Collection[str]) -> Optional[dict]:
    """A checked copy of this turn's saved context, or None if any part of it isn't valid."""
    ctx = state.get("turn_ctx") if isinstance(state, dict) else None
    if not isinstance(ctx, dict) or not turn_id:
        return None
    tools = ctx.get("allowed_tools")
    event_id = ctx.get("event_id")
    valid = (
        ctx.get("v") == TURN_CTX_VERSION and not isinstance(ctx.get("v"), bool)
        and ctx.get("turn_id") == turn_id
        and isinstance(ctx.get("turn_class"), str) and ctx["turn_class"] in _TURN_CLASSES
        and isinstance(tools, list)
        and all(isinstance(name, str) and name in known_tools for name in tools)
        and all(isinstance(ctx.get(key), bool) for key in _BOOL_FIELDS)
        and isinstance(ctx.get("effective_request"), str)
        and _valid_gk(ctx.get("gk"))
        and _is_count(ctx.get("extra_calls"), _MAX_COUNT)
        and (event_id is None or (_is_count(event_id, 2**63) and event_id > 0))
        and all(ctx.get(key) is None or isinstance(ctx[key], str)
                for key in ("final_message_id", "final_kind"))
    )
    return copy.deepcopy(ctx) if valid else None


def merge_turn_ctx(saved: Optional[dict], cached: Optional[dict]) -> Optional[dict]:
    """Combine checkpoint and request data for one turn, always taking the safer value."""
    if saved is None or cached is None:
        return copy.deepcopy(saved or cached)
    merged = copy.deepcopy(saved)
    merged["allowed_tools"] = [n for n in saved["allowed_tools"] if n in cached["allowed_tools"]]
    for key in ("trusted", "lesson_write", "draft_fallback"):
        merged[key] = saved[key] and cached[key]
    for key in ("skip_prefetch", "used_fallback", "read_only_used", "tool_free_used"):
        merged[key] = saved[key] or cached[key]
    merged["extra_calls"] = max(saved["extra_calls"], cached["extra_calls"])
    merged["event_id"] = cached["event_id"] or saved["event_id"]
    return merged


# --- One HTTP request ------------------------------------------------------------------

@dataclass
class TurnRequest:
    """Survives an exception or a database retry inside one request. Never checkpointed."""

    turn_id: str
    thread_id: str
    started_at: float = field(default_factory=time.monotonic)
    lock: Lock = field(default_factory=Lock, repr=False)
    cached_state: Optional[dict] = None
    extra_calls: int = 0
    read_only_used: bool = False
    tool_free_used: bool = False
    event_id: Optional[int] = None
    # The routing verdict that goes with `cached_state`, so a retry doesn't route (or claim a
    # one-time general-knowledge consent) a second time.
    cached_router: Optional[dict] = None
    # Chat workspace (app/utils/chat_workspace.py). lesson_mode "new": this turn makes a new
    # lesson, so the first lesson write opens a new lesson instead of editing the active one.
    lesson_mode: Optional[str] = None
    lesson_source: Optional[dict] = None
    lesson_new_written: bool = False
    # The evidence gathered before the first model call of this turn. The model's later passes
    # (after tool calls) and the quality gate need it too; it is too large for the checkpoint.
    prefetch_blob: Optional[str] = None
    # Multi-step messages ("summarize page 5 and make a lesson from it"): this turn answers only
    # `step_text`; `pending_steps` are the later steps, each run afterwards as its own turn.
    step_text: Optional[str] = None
    pending_steps: list = field(default_factory=list)


_TURN_REQUEST: "contextvars.ContextVar[Optional[TurnRequest]]" = contextvars.ContextVar(
    "chat_turn_request", default=None
)


def begin_turn_request(turn_id: str, thread_id: str) -> contextvars.Token:
    return _TURN_REQUEST.set(TurnRequest(turn_id, str(thread_id)))


def get_turn_request(turn_id: str, thread_id: Optional[str]) -> Optional[TurnRequest]:
    request = _TURN_REQUEST.get()
    if request is None or request.turn_id != turn_id or request.thread_id != str(thread_id):
        return None
    return request


def current_turn_request(thread_id: Optional[str]) -> Optional[TurnRequest]:
    """This request's turn data when it belongs to `thread_id` (tools know only the thread)."""
    request = _TURN_REQUEST.get()
    if request is None or thread_id is None or request.thread_id != str(thread_id):
        return None
    return request


def end_turn_request(token: contextvars.Token) -> None:
    try:
        _TURN_REQUEST.reset(token)
    except RuntimeError:
        pass                      # this token was already used: nothing of this request is left to clear
    except (ValueError, LookupError):
        _TURN_REQUEST.set(None)


def load_turn_ctx(
    state: Any, turn_id: str, thread_id: Optional[str], known_tools: Collection[str]
) -> tuple[Optional[dict], Optional[dict]]:
    """
    This turn's saved context and routing verdict, from the checkpoint and/or this request.

    When both exist the safer value of each field is used (see `merge_turn_ctx`) and the larger
    counters win. Returns (None, None) for a fresh turn.
    """
    saved = read_turn_ctx(state, turn_id, known_tools)
    request = get_turn_request(turn_id, thread_id)
    if request is None:
        return saved, None
    with request.lock:
        cached = read_turn_ctx({"turn_ctx": request.cached_state}, turn_id, known_tools)
        router = copy.deepcopy(request.cached_router)
        counters = (request.extra_calls, request.read_only_used, request.tool_free_used, request.event_id)
    merged = merge_turn_ctx(saved, cached)
    if merged is not None:
        merged["extra_calls"] = max(merged["extra_calls"], min(max(counters[0], 0), _MAX_COUNT))
        merged["read_only_used"] = merged["read_only_used"] or counters[1]
        merged["tool_free_used"] = merged["tool_free_used"] or counters[2]
        merged["event_id"] = merged["event_id"] or counters[3]
    return merged, router


def remember_turn_ctx(
    turn_id: str, thread_id: Optional[str], ctx: Optional[dict], router: Optional[dict] = None
) -> None:
    """Keep a copy of the turn data in this request, in case the checkpoint write fails."""
    request = get_turn_request(turn_id, thread_id)
    if request is None or not isinstance(ctx, dict):
        return
    with request.lock:
        request.cached_state = copy.deepcopy(ctx)
        if router is not None:
            request.cached_router = copy.deepcopy(router)
        request.extra_calls = max(request.extra_calls, int(ctx.get("extra_calls") or 0))
        request.read_only_used = request.read_only_used or bool(ctx.get("read_only_used"))
        request.tool_free_used = request.tool_free_used or bool(ctx.get("tool_free_used"))
        request.event_id = request.event_id or ctx.get("event_id")


# --- Tool policy and the checks on a model's tool calls --------------------------------

@dataclass(frozen=True)
class ToolPolicy:
    allowed: tuple[str, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class CallCheck:
    has_call_data: bool
    pairable: bool
    calls: tuple[dict, ...] = ()
    reason: str = ""


def narrow_policy(saved: ToolPolicy, requested: Iterable[str], reason: str) -> ToolPolicy:
    """A policy can only lose tools: the result is `saved` limited to `requested`, in order."""
    wanted = set(requested or ())
    return ToolPolicy(tuple(name for name in saved.allowed if name in wanted), reason)


def _raw_matches_parsed(raw: Any, calls: Sequence[dict]) -> bool:
    """DN1: a raw copy is fine only if it says exactly what the parsed calls say."""
    if not isinstance(raw, list) or len(raw) != len(calls):
        return False
    for item, parsed in zip(raw, calls):
        if not isinstance(item, dict) or set(item) - {"id", "type", "function"}:
            return False
        function = item.get("function")
        if (
            item.get("id") != parsed.get("id") or item.get("type") != "function"
            or not isinstance(function, dict) or set(function) - {"name", "arguments"}
            or function.get("name") != parsed.get("name")
        ):
            return False
        arguments = function.get("arguments")
        try:
            decoded = json.loads(arguments) if isinstance(arguments, str) else None
        except (ValueError, RecursionError):
            return False
        if decoded != parsed.get("args"):
            return False
    return True


def _is_call_shape(call: Any) -> bool:
    return (
        isinstance(call, dict) and isinstance(call.get("name"), str) and bool(call["name"])
        and isinstance(call.get("args"), dict)
    )


_CALL_PART_TYPES = frozenset({"tool_use", "tool_call", "function_call", "server_tool_use"})


def inspect_calls(message: AIMessage) -> CallCheck:
    """Say whether a model message carries call data and whether it is clean enough to run."""
    parsed = getattr(message, "tool_calls", None) or []
    invalid = getattr(message, "invalid_tool_calls", None) or []
    extra = getattr(message, "additional_kwargs", None)
    extra = extra if isinstance(extra, dict) else {}
    raw = extra.get("tool_calls")
    function_call = extra.get("function_call")
    content = getattr(message, "content", None)
    content_calls = isinstance(content, list) and any(
        isinstance(part, dict) and part.get("type") in _CALL_PART_TYPES for part in content
    )
    has_raw = raw not in (None, [], ())
    has_data = bool(parsed or invalid or has_raw or function_call or content_calls)
    if not has_data:
        return CallCheck(False, True)
    calls = tuple(copy.deepcopy(call) for call in parsed if isinstance(call, dict))
    if invalid:
        return CallCheck(True, False, calls, "invalid_calls")
    if function_call or content_calls:
        return CallCheck(True, False, calls, "function_call")
    if len(calls) != len(parsed):
        return CallCheck(True, False, calls, "malformed_calls")
    ids = [call.get("id") for call in calls]
    if not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != len(ids):
        return CallCheck(True, False, calls, "bad_ids")
    if has_raw and not _raw_matches_parsed(raw, calls):
        return CallCheck(True, False, calls, "raw_mismatch")
    return CallCheck(True, True, calls, "")


def calls_allowed(check: CallCheck, policy: ToolPolicy) -> bool:
    """True if there are no calls, or every call is well formed and named in the policy."""
    if not check.has_call_data:
        return True
    if not check.pairable or not check.calls or not all(_is_call_shape(c) for c in check.calls):
        return False
    return all(call["name"] in policy.allowed for call in check.calls)


# --- Lesson results --------------------------------------------------------------------

LESSON_UPDATED_REPLY = "Your lesson draft was updated."


@dataclass(frozen=True)
class LessonOutcome:
    finalize: str = "none"     # none | success | failed | unknown (the last result)
    update: str = "none"
    earlier_finalize_success: bool = False
    earlier_update_success: bool = False
    unresolved_finalize: bool = False
    unresolved_update: bool = False
    finalize_reason: Optional[str] = None

    @property
    def any_write(self) -> bool:
        return (
            self.finalize != "none" or self.update != "none"
            or self.unresolved_finalize or self.unresolved_update
        )


_MAX_REASON = 500


def _result_state(result: ToolMessage) -> tuple[str, Optional[str]]:
    """(success | failed | unknown | rejected, reason). Only valid JSON with a real boolean counts."""
    if get_message_kind(result) == "guard_rejection":
        return "rejected", None
    if getattr(result, "status", None) == "error":
        return "unknown", None
    try:
        data = json.loads(message_text(result))
    except (ValueError, RecursionError):
        return "unknown", None
    if not isinstance(data, dict) or not isinstance(data.get("success"), bool):
        return "unknown", None
    reason = data.get("reason")
    reason = reason if isinstance(reason, str) and len(reason) <= _MAX_REASON else None
    return ("success" if data["success"] else "failed"), reason


def read_lesson_outcome(raw_messages: Sequence[BaseMessage], turn_id: str) -> LessonOutcome:
    """
    What this turn's lesson writes did, from the full saved messages after the turn's user message.

    A result counts only if it follows the AI call it answers, matches its ID and tool name, and is
    the only result for that ID. Normal text is never a result.
    """
    key, _, human_index, _ = turn_identity(raw_messages)
    if not turn_id or key != turn_id or human_index < 0:
        return LessonOutcome()
    tail = list(raw_messages[human_index + 1:])

    calls: list[tuple[str, str]] = []          # (id, tool name) in call order, write tools only
    seen: dict[str, int] = {}
    for message in tail:
        if isinstance(message, AIMessage):
            for call in getattr(message, "tool_calls", None) or []:
                if not isinstance(call, dict):
                    continue
                name, call_id = call.get("name"), call.get("id")
                if name in LESSON_WRITE_TOOL_NAMES and isinstance(call_id, str) and call_id:
                    seen[call_id] = seen.get(call_id, 0) + 1
                    calls.append((call_id, name))
    ambiguous = {call_id for call_id, count in seen.items() if count > 1}

    results: dict[str, list[ToolMessage]] = {}
    known_calls: set[str] = set()
    for message in tail:
        if isinstance(message, AIMessage):
            for call in getattr(message, "tool_calls", None) or []:
                if isinstance(call, dict) and isinstance(call.get("id"), str):
                    known_calls.add(call["id"])
        elif isinstance(message, ToolMessage) and message.tool_call_id in known_calls:
            results.setdefault(message.tool_call_id, []).append(message)

    states: dict[str, list[str]] = {"finalize_lesson_tool": [], "update_lesson_tool": []}
    reasons: dict[str, Optional[str]] = {}
    for call_id, name in calls:
        found = results.get(call_id, [])
        usable = (
            call_id not in ambiguous and len(found) == 1
            and (not found[0].name or found[0].name == name)
        )
        if not usable:
            states[name].append("pending")
            continue
        state, reason = _result_state(found[0])
        if state == "rejected":
            continue
        states[name].append(state)
        reasons[name] = reason if state == "failed" else None

    def summarize(name: str) -> tuple[str, bool, bool]:
        entries = states[name]
        done = [state for state in entries if state != "pending"]
        last = done[-1] if done else "none"
        return last, "success" in done[:-1], "pending" in entries

    finalize, earlier_finalize, pending_finalize = summarize("finalize_lesson_tool")
    update, earlier_update, pending_update = summarize("update_lesson_tool")
    return LessonOutcome(
        finalize=finalize, update=update,
        earlier_finalize_success=earlier_finalize, earlier_update_success=earlier_update,
        unresolved_finalize=pending_finalize, unresolved_update=pending_update,
        finalize_reason=reasons.get("finalize_lesson_tool") if finalize == "failed" else None,
    )


def lesson_outcome_message(
    outcome: LessonOutcome, *, at_error: bool, finalized_text: str, known_reasons: Collection[str]
) -> Optional[AIMessage]:
    """The fixed reply for this turn's lesson writes, or None to carry on normally."""
    def error(code: str) -> AIMessage:
        return make_error_message(code)

    def status(text: str) -> AIMessage:
        return set_message_kind(AIMessage(content=text), "status")

    if outcome.finalize != "none":
        if outcome.finalize == "success":
            return status(finalized_text)
        if outcome.finalize == "failed" and not at_error:
            return None
        if outcome.finalize == "failed":
            if outcome.earlier_finalize_success:
                return error("lesson_save_mixed")
            if outcome.finalize_reason and outcome.finalize_reason in known_reasons:
                return status(outcome.finalize_reason)
            return error("lesson_save_failed")
        return error("lesson_save_unconfirmed")
    if outcome.unresolved_finalize:
        return error("lesson_save_unconfirmed")

    uncertain = outcome.update == "unknown" or outcome.unresolved_update
    if outcome.update == "none" and not outcome.unresolved_update:
        return None
    if not at_error and not uncertain:
        return None
    if outcome.update == "success" and not outcome.unresolved_update:
        return status(LESSON_UPDATED_REPLY)
    if outcome.update == "success" or outcome.earlier_update_success:
        return error("lesson_change_mixed")
    if outcome.update == "failed":
        return error("lesson_not_changed")
    return error("lesson_change_unconfirmed")


# --- Extra model calls ------------------------------------------------------------------

@dataclass(frozen=True)
class ExtraCall:
    mode: str                    # same | read_only | tool_free
    policy: ToolPolicy


_NO_RECOVERY = frozenset({"auth", "daily_limit", "connection", "bad_request", "state_error", "unrecoverable"})
_EXTRA_LIMIT = {"no_tool": 1, "write": 1, "qa": 2}


def _counter(counters: Union[TurnRequest, dict], name: str) -> Any:
    if isinstance(counters, dict):
        return counters.get(name)
    return getattr(counters, name, None)


def next_extra_call(
    *, turn_class: str, current: ToolPolicy, failure: str, counters: Union[TurnRequest, dict],
    has_evidence: bool, has_consent: bool, recovery_enabled: bool, forced_plain: bool,
) -> Optional[ExtraCall]:
    """Choose the one allowed extra call after a failure, or None. Never repeats a mode."""
    limit = _EXTRA_LIMIT.get(turn_class)
    used = _counter(counters, "extra_calls")
    used = used if isinstance(used, int) and not isinstance(used, bool) and used >= 0 else _EXTRA_LIMIT.get(turn_class, 0)
    if not recovery_enabled or limit is None or used >= limit or failure in _NO_RECOVERY:
        return None
    plain_only = failure == "template_error" or forced_plain
    if turn_class == "write":
        if plain_only or not current.allowed:
            return None
        return ExtraCall("same", current)
    if turn_class == "no_tool":
        return None if _counter(counters, "tool_free_used") else ExtraCall("tool_free", ToolPolicy((), "tool_free"))
    read_only = tuple(name for name in current.allowed if name in READ_ONLY_TOOL_NAMES)
    if read_only and not plain_only and not _counter(counters, "read_only_used"):
        return ExtraCall("read_only", ToolPolicy(read_only, "read_only"))
    if not _counter(counters, "tool_free_used") and (has_evidence or has_consent):
        return ExtraCall("tool_free", ToolPolicy((), "tool_free"))
    return None
