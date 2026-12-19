"""Clean-up applied once to every normal chat reply before it is shown or saved."""

import re


def strip_lesson_finalization(text):
    """
    Remove internal lesson-finalization lines from AI response so they are never
    shown on the frontend or stored in chat history.
    """
    if not text or not isinstance(text, str):
        return text
    import re
    # Remove lines like "Lesson Finalized", "lesson_finalized = true", "lesson_title = \"...\""
    cleaned = re.sub(r'^\s*Lesson\s+Finalized\s*$', '', text, flags=re.IGNORECASE | re.MULTILINE)
    cleaned = re.sub(r'^\s*lesson_finalized\s*=\s*(?:true|false)\s*$', '', cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r'^\s*lesson_title\s*=\s*["\'][^"\']*["\']\s*$', '', cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r'^\s*last_lesson_text\s*=\s*.*$', '', cleaned, flags=re.MULTILINE)
    # Collapse multiple blank lines and trim
    cleaned = re.sub(r'\n\s*\n\s*\n+', '\n\n', cleaned).strip()
    return cleaned


def strip_tool_names(text):
    """Remove tool names from AI response so they are never shown in chat."""
    if not text or not isinstance(text, str):
        return text
    import re
    # Tool names used by RAG (do not expose to user)
    tool_names = [
        r"rag_tool", r"get_page_tool", r"list_topics_whole_doc_tool",
        r"count_pdf_words_tool", r"count_words_in_text_tool", r"calculator",
        r"duckduckgo_search", r"stock_price",
    ]
    cleaned = text
    for name in tool_names:
        # Remove phrases like "I'll use rag_tool", "Calling get_page_tool", "using rag_tool"
        cleaned = re.sub(rf"\b(?:using|use|call(?:ing)?|invok(?:e|ing)|via)\s+{name}\b", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(rf"\b{name}\s*(?:to|for)\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\n\s*\n\s*\n+", "\n\n", cleaned)
    return cleaned.strip()


def strip_internal_reasoning(text):
    """
    Remove leaked internal planning/rules blocks from model output.
    This is a defensive filter for prompt-leak style responses.
    """
    if not text or not isinstance(text, str):
        return text
    import re

    cleaned = text
    t,h,i,n,k = map(chr, (116,104,105,110,107))
    think = t+h+i+n+k
    think_o = chr(60) + think + chr(62)
    think_c = chr(60) + chr(47) + think + chr(62)
    red = "redacted_thinking"
    red_o = chr(60) + red + chr(62)
    red_c = chr(60) + chr(47) + red + chr(62)
    pattern = think_o + r"[\s\S]*?" + think_c + "|" + red_o + r"[\s\S]*?" + red_c
    cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE).strip()
    # Orphan closers/openers still mean leaked reasoning, including "hidden</think>".
    cleaned = re.sub(r"[\s\S]*?" + think_c, "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"[\s\S]*?" + red_c, "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(think_o + r"[\s\S]*$", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(red_o + r"[\s\S]*$", "", cleaned, flags=re.IGNORECASE).strip()

    # Common leaked headings/sections that should never be shown to end users.
    leak_markers = [
        "Assistant's Rules Summary for This Conversation",
        "Document Access Tools",
        "Word Count Rules",
        "Page-specific queries:",
        "General queries:",
        "I need to figure out how to handle their queries",
        "Just the final answer based on the tool outputs provided.",
    ]

    # If a leak marker appears, drop everything from the marker onward.
    marker_positions = [cleaned.find(marker) for marker in leak_markers if marker in cleaned]
    if marker_positions:
        cut_at = min(marker_positions)
        cleaned = cleaned[:cut_at]

    # Remove obvious preamble labels often produced in leaked meta output.
    cleaned = re.sub(r"^\s*AI Assistant\s*\n", "", cleaned, flags=re.IGNORECASE)

    # Remove known chain-of-thought style opener when it appears as standalone prose.
    cleaned = re.sub(
        r"^\s*Okay,\s*let'?s\s+see\.[\s\S]{0,280}?(?=\n\n|\n[A-Z][^\n]*:|$)",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    # Remove common meta/reasoning paragraphs if they leak.
    meta_phrases = [
        "the user uploaded a pdf called",
        "i need to figure out how to handle",
        "if they ask",
        "for generating lessons",
        "when finalizing",
        "if the user's question isn't related to the pdf",
        "do not mention internal tools or processes",
        "based on the tool outputs",
    ]
    parts = [p.strip() for p in re.split(r"\n\s*\n", cleaned) if p.strip()]
    if parts:
        filtered_parts = [
            p for p in parts
            if not any(phrase in p.lower() for phrase in meta_phrases)
        ]
        if filtered_parts:
            cleaned = "\n\n".join(filtered_parts)

    cleaned = re.sub(r"\n\s*\n\s*\n+", "\n\n", cleaned).strip()

    # Ensure we do not return an empty message after sanitization.
    if not cleaned:
        return "I can help with your uploaded PDF. Please ask your question again and I will answer directly from the document."
    return cleaned


_TABLE_RULE_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")


def drop_extra_table_rules(text: str) -> str:
    """Keep only the rule under a table's header row.

    The model sometimes writes "| --- | --- |" between every row; each one showed
    as a row of dashes in the chat (QA 19-12-2026).
    """
    if not isinstance(text, str) or "|" not in text:
        return text
    out = []
    for line in text.split("\n"):
        if "|" in line and _TABLE_RULE_RE.match(line) and out and out[-1].lstrip().startswith("|"):
            header_rule = len(out) < 2 or not out[-2].lstrip().startswith("|")
            if not header_rule:
                continue
        out.append(line)
    return "\n".join(out)


def clean_user_reply(text: str) -> str:
    """Run all the cleaners in the order the chat route has always used."""
    return drop_extra_table_rules(strip_internal_reasoning(strip_tool_names(strip_lesson_finalization(text))))
