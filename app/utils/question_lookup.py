"""
Find a numbered question ("question no 10", "Q10", "sawal 10") in a document's own text.

Nearest-neighbour search cannot do this: "question no 10" is not close in meaning to a chunk
that merely contains "Q10. The decimal form of ...", so it returned the answer key and other
pages instead, and the assistant said the question was not in the document.
"""
import re
from typing import Any, Dict, List

_WORD = r"(?:questions?|ques|qs?|mcqs?|sawaa?l(?:aat|at)?|swal|سوالات|سوال)"
_NO = r"(?:\s*(?:number|numbers|num|nos?|نمبر)\b)?"
_REQUEST_RE = re.compile(
    rf"(?<!\w){_WORD}\b{_NO}\s*[.:#-]?\s*(\d{{1,3}}(?:\s*(?:,|&|and|aur|or|اور)\s*\d{{1,3}})*)(?![\d.]*\w)",
    re.IGNORECASE,
)
# "Q10" has no word boundary between the letter and the digits.
_SHORT_REQUEST_RE = re.compile(r"(?<!\w)q\s*[.#-]?\s*(\d{1,3})(?![\d.]*\w)", re.IGNORECASE)
_ORDINAL_REQUEST_RE = re.compile(r"(?<!\w)(\d{1,3})(?:st|nd|rd|th)\s+(?:question|mcq|sawaa?l)\b", re.IGNORECASE)

_MAX_NUMBERS = 5
_MAX_CHUNKS_PER_QUESTION = 3


def requested_question_numbers(text: str) -> List[int]:
    """Question numbers the user asked for, in order; [] when the message names none."""
    found: List[int] = []
    for pattern in (_REQUEST_RE, _SHORT_REQUEST_RE, _ORDINAL_REQUEST_RE):
        for match in pattern.finditer(text or ""):
            for number in re.findall(r"\d+", match.group(1)):
                value = int(number)
                if value and value not in found:
                    found.append(value)
    return found[:_MAX_NUMBERS]


def _labelled(number: str) -> "re.Pattern":
    """A line starting "Q10.", "Question 10:", "**Q. No. 10**"."""
    return re.compile(
        rf"^[ \t>*#|_-]*{_WORD}{_NO}\s*[.:#-]?\s*{number}(?!\d|\.\d)", re.IGNORECASE | re.MULTILINE
    )


def _plain(number: str) -> "re.Pattern":
    """A numbered list line: "10. ...", "10) ..."."""
    return re.compile(rf"^[ \t>*#_]*\(?{number}[.)][ \t*_]+\S", re.MULTILINE)


def find_question_chunks(chunks: List[Dict[str, Any]], number: int) -> List[Dict[str, Any]]:
    """
    Chunks (in document order) that contain question `number`.

    Labelled questions win over plain numbered lines, which may be any list. When the question
    starts last in its chunk, the next chunk is added because its options may continue there.
    """
    for build in (_labelled, _plain):
        start = build(str(number))
        following = build(str(number + 1))
        hits: List[int] = []
        for index, chunk in enumerate(chunks):
            match = start.search(chunk.get("text") or "")
            if not match:
                continue
            if index not in hits:
                hits.append(index)
            ends_here = following.search(chunk["text"], match.end())
            if not ends_here and index + 1 < len(chunks) and index + 1 not in hits:
                hits.append(index + 1)
            if len(hits) >= _MAX_CHUNKS_PER_QUESTION:
                break
        if hits:
            return [chunks[i] for i in hits[:_MAX_CHUNKS_PER_QUESTION]]
    return []
