"""
Server tags, fixed error replies, and the filter that keeps errors out of model context.

The tags in `additional_kwargs` are the only marker saved on a message. They are set by the
server after a reply is accepted; any copy that comes from a model is removed first.
"""
from __future__ import annotations

import re
from typing import Optional, Sequence

from langchain_core.messages import AIMessage, BaseMessage

from app.utils.provider_errors import TOOL_ERROR_CODES

_KIND_KEY = "iqbal_message_kind"
_ERROR_CODE_KEY = "iqbal_error_code"
_TAG_PREFIX = "iqbal_"
_MESSAGE_KINDS = frozenset({
    "answer", "lesson", "recap", "refusal", "clarification", "acknowledgement", "status",
    "error", "combined", "chat_summary", "guard_rejection",
})

NO_ANSWER_MARKER = "[No answer was delivered for the previous message.]"
LESSON_FAILED_MARKER = "[The last lesson request was not completed or confirmed.]"

# The route used to send this as a fake user message. It is still in old checkpoints.
LEGACY_RECOVERY_PROMPT = (
    "Your previous response was empty. Re-run the needed tools for the user's last question "
    "and provide a final direct answer from the uploaded document. "
    "If document evidence is not found, say that clearly."
)

ROUTE_EMPTY_FALLBACK = (
    "I could not generate a complete response this time. "
    "Please ask again and I will answer directly from your document."
)
ROUTE_FALLBACKS = frozenset({
    ROUTE_EMPTY_FALLBACK,
    "I can help with your uploaded PDF. Please ask your question again and I will answer "
    "directly from the document.",
})

# Never add dynamic, provider or exception text. Every text must survive the reply cleaners.
ERROR_TEXTS = {
    "tool_error": "I couldn't complete that reply. Please try again.",
    "empty_reply": "I couldn't write a reply this time. Please ask again.",
    "rate_limited": "The AI service is busy right now. Please wait a moment and try again.",
    "daily_limit": "The AI service isn't available right now. Please try again later.",
    "request_too_large": (
        "This request is too large to process. Please ask about a smaller part of the document."
    ),
    "message_too_long": (
        "Your message is too long to process with this chat's instructions and documents. "
        "Please shorten it or send it in smaller parts."
    ),
    "context_length": (
        "This chat is too long for that request. Please ask a shorter question or reset the chat."
    ),
    "output_limit": (
        "I couldn't create a reply with the current settings. Please contact your administrator."
    ),
    "template_error": (
        "I couldn't continue after reading the document. Please try a shorter question."
    ),
    "timeout": "That reply took too long. Please try again in a moment.",
    "connection": "I couldn't connect to the AI service. Please try again in a moment.",
    "server_error": "The AI service had a problem. Please try again shortly.",
    "auth": "The AI service isn't set up correctly. Please contact your administrator.",
    "bad_request": (
        "The AI service couldn't process that request. Please ask in a different way."
    ),
    "unknown": "Something went wrong while writing that reply. Please try again.",
    "exhausted": "I couldn't finish that reply. Please try again shortly.",
    "deadline": (
        "That reply is taking longer than expected. Please try a shorter question."
    ),
    "state_error": "I couldn't safely continue this message. Please send it again.",
    "thread_mismatch": "I can't use answers from a different chat.",
    "lesson_save_unconfirmed": (
        "I couldn't confirm that the lesson was saved. Please check it before trying again."
    ),
    "lesson_save_mixed": (
        "An earlier save worked, but the last save did not. "
        "Please check your lesson before trying again."
    ),
    "lesson_save_failed": (
        "The lesson could not be saved. Please check the draft and try again."
    ),
    "lesson_save_not_done": "The lesson was not saved. Please try again.",
    "lesson_change_unconfirmed": (
        "I couldn't confirm the lesson change. Please check the draft before trying again."
    ),
    "lesson_change_mixed": (
        "An earlier lesson change worked, but the last change was not confirmed. "
        "Please check the draft."
    ),
    "lesson_not_changed": "Your lesson draft was not changed. Please try again.",
}
_ERROR_CODE_BY_TEXT = {text: code for code, text in ERROR_TEXTS.items()}

# The 11 error replies used before fixed errors existed. <num>, <wait>, <provider> and <details>
# are the only places where the old code inserted text.
_OLD_TEMPLATES = (
    "**API Key Error**: <details>\n\n"
    "Please configure your <provider> API key to continue using the chat feature.",
    "**Token Limit Exceeded**: Your request is too large for the current Groq plan.\n\n"
    "- **Limit**: <num> tokens/minute\n- **Requested**: <num> tokens\n\n"
    "**Solutions:**\n- Start a new conversation (shorter history)\n"
    "- Reduce the conversation context\n"
    "- Upgrade your Groq plan at https://console.groq.com/settings/billing\n\n"
    "*This error occurred after <num> retry attempts.*",
    "**Rate Limit Reached**: Groq API rate limit has been exceeded.\n\n"
    "The Groq service is currently handling too many requests. Please:\n"
    "- Wait a few moments and try again\n- Reduce the frequency of your requests\n"
    "- Check your Groq API quota at https://console.groq.com\n\n"
    "*This error occurred after <num> retry attempts.*",
    "**Groq Daily Token Limit Reached**\n\n"
    "You've reached your daily token limit for Groq API:\n"
    "- **Limit**: <num> tokens/day\n- **Used**: <num> tokens\n- **Requested**: <num> tokens\n"
    "- **Wait Time**: <wait>\n\n"
    "Please wait for the limit to reset, or upgrade your Groq plan at "
    "https://console.groq.com/settings/billing\n\n"
    "*The limit resets daily. You can continue using the service after the reset.*",
    "**Request Timeout**: The request took too long to process.\n\n"
    "This can happen when:\n- The conversation history is very long\n"
    "- The AI service is experiencing high load\n- The network connection is slow\n\n"
    "**Suggestions:**\n- Try starting a new conversation\n"
    "- Reduce the conversation history\n- Try again in a few moments\n\n"
    "*The request timed out after multiple retry attempts.*",
    "**Context Length Error**: The conversation is too long to process. "
    "Please start a new conversation or upload a shorter document.\n\n"
    "*Error details: <details>*",
    "**Model token limit error**: The requested completion length exceeds this model's limit."
    "\n\n*Error details: <details>*",
    "**Model template error**: The model could not continue after reading the document. "
    "Please try again with a shorter request (e.g. summarize chapter 1), "
    "or switch to another Groq model in settings.\n\n*Error details: <details>*",
    "**Connection Error**: Unable to connect to the AI service. "
    "The server may be temporarily unavailable.\n\n"
    "Please try again in a few moments, or contact support if the issue persists.\n\n"
    "*Error details: <details>*",
    "**Error**: An error occurred while processing your request.\n\n"
    "Please try again, or contact support if the issue persists.\n\n"
    "*Error details: <details>*",
    "**Error**: An unexpected error occurred while processing your request.\n\n"
    "Please try again, or contact support if the issue persists.\n\n"
    "*The request could not be completed after multiple retry attempts.*",
)
_MAX_DETAILS = 20_000
_FIELD_PATTERNS = {
    "<num>": r"(?:[\d,]{1,15}|Unknown)",
    "<wait>": r"(?:[\dm.]{1,20}|Unknown)",
    "<provider>": r"[A-Z0-9_-]{1,20}",
    "<details>": rf"(?P<details>[\s\S]{{0,{_MAX_DETAILS}}})",
}


def _compile_old_template(template: str) -> re.Pattern:
    parts = re.split(r"(<\w+>)", template)
    body = "".join(_FIELD_PATTERNS.get(part) or re.escape(part) for part in parts)
    return re.compile(r"\A⚠️? " + body + r"\Z")


_OLD_ERROR_PATTERNS = tuple(_compile_old_template(template) for template in _OLD_TEMPLATES)
_DETAILS_PREFIX = re.compile(r"Error code: \d{3}\b|[A-Z]\w{0,60}(?:Error|Exception|Timeout)\b")


def _is_one_block(text: str) -> bool:
    """True if the text is exactly one complete {...} block, ignoring braces inside quotes."""
    depth, quote, index = 0, "", 0
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 1
            elif char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index == len(text) - 1
        index += 1
    return False


def _details_are_complete(details: str) -> bool:
    """Reject details that could include a real answer after the error text."""
    details = details.strip()
    block = re.match(r"Error code: \d{3} - (?=\{)", details)
    if block:
        return _is_one_block(details[block.end():])
    if re.search(r"\*\s", details):  # looks like the template ended early
        return False
    if "\n" not in details:
        return True
    return bool(_DETAILS_PREFIX.match(details)) and "\n\n" not in details


def message_text(message: BaseMessage) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for item in content:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, dict) and isinstance(item.get("text"), str):
            if item.get("type", "text") == "text":
                parts.append(item["text"])
    return "".join(parts)


def strip_server_tags(message: BaseMessage) -> BaseMessage:
    kwargs = getattr(message, "additional_kwargs", None) or {}
    kept = {key: value for key, value in kwargs.items() if not str(key).startswith(_TAG_PREFIX)}
    return message.model_copy(update={"additional_kwargs": kept})


def set_message_kind(
    message: AIMessage,
    kind: str,
    *,
    error_code: Optional[str] = None,
    message_id: Optional[str] = None,
) -> AIMessage:
    """Return a tagged copy with no call data. Any incoming server tags are removed first."""
    if kind not in _MESSAGE_KINDS:
        raise ValueError("unknown message kind")
    if error_code not in ERROR_TEXTS if kind == "error" else error_code is not None:
        raise ValueError("an error, and only an error, needs a known error code")
    tagged = strip_server_tags(message)
    kwargs = dict(tagged.additional_kwargs)
    kwargs.pop("tool_calls", None)
    kwargs.pop("function_call", None)
    kwargs[_KIND_KEY] = kind
    if error_code:
        kwargs[_ERROR_CODE_KEY] = error_code
    update = {"additional_kwargs": kwargs, "tool_calls": [], "invalid_tool_calls": []}
    if message_id:
        update["id"] = message_id
    return tagged.model_copy(update=update)


def get_message_kind(message: BaseMessage) -> Optional[str]:
    kwargs = getattr(message, "additional_kwargs", None)
    kind = kwargs.get(_KIND_KEY) if isinstance(kwargs, dict) else None
    return kind if isinstance(kind, str) and kind in _MESSAGE_KINDS else None


def get_error_code(message: BaseMessage) -> Optional[str]:
    if get_message_kind(message) != "error":
        return None
    code = message.additional_kwargs.get(_ERROR_CODE_KEY)
    return code if isinstance(code, str) and code in ERROR_TEXTS else None


def make_error_message(code: str, *, message_id: Optional[str] = None) -> AIMessage:
    if code in TOOL_ERROR_CODES:
        code = "tool_error"
    if code not in ERROR_TEXTS:
        code = "unknown"
    return set_message_kind(
        AIMessage(content=ERROR_TEXTS[code]), "error", error_code=code, message_id=message_id)


def is_error_text(text: str) -> bool:
    """True only if the whole text is a fixed error, a route fallback or a full old template."""
    if not isinstance(text, str):
        return False
    text = re.sub(r"\n[ \t]*(?:\n[ \t]*)+\n", "\n\n", text.replace("\r\n", "\n").strip())
    if text in _ERROR_CODE_BY_TEXT or text in ROUTE_FALLBACKS:
        return True
    if not text.startswith("⚠"):
        return False
    for pattern in _OLD_ERROR_PATTERNS:
        match = pattern.match(text)
        if match:
            return _details_are_complete(match.groupdict().get("details") or "")
    return False


def is_error_message(message: BaseMessage) -> bool:
    if not isinstance(message, AIMessage) or message.tool_calls:
        return False
    kind = get_message_kind(message)
    return kind == "error" if kind else is_error_text(message_text(message))


def error_marker(message: BaseMessage) -> str:
    """The neutral text that replaces an error reply in model context."""
    code = get_error_code(message) or _ERROR_CODE_BY_TEXT.get(message_text(message).strip(), "")
    return LESSON_FAILED_MARKER if code.startswith("lesson_") else NO_ANSWER_MARKER


def filter_model_history(messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    """Copy the history for a model, replacing each error reply with a neutral marker."""
    return [
        AIMessage(content=error_marker(message), id=message.id)
        if is_error_message(message) else message.model_copy()
        for message in messages
    ]


# Which model-context paths always replace errors with neutral markers (D18 / B13).
ERROR_FILTER_SWITCH_TABLE: dict[str, bool] = {
    "planner_history_v2": True,
    "legacy_trim_history_v2_off": False,
    "router_context_snippet": False,
    "last_substantive_answer_lookup": True,
    "combine_answer_sources": True,
    "summary_direct_llm": True,
    "summary_chunked_llm": True,
    "summary_text_fallback": True,
    "pending_question_resolution": True,
}


def is_legacy_recovery_message(message: BaseMessage) -> bool:
    return message.type == "human" and message_text(message).strip() == LEGACY_RECOVERY_PROMPT
