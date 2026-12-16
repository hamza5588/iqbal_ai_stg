"""
Bare replies, pending questions, lesson-write guard and fixed clarification text.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Literal, Optional, Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from app.utils.chat_messages import get_message_kind, message_text
from app.utils.chat_response_cleaning import clean_user_reply

_LATIN = re.compile(r"[A-Za-z]")
_URDU = re.compile(r"[\u0600-\u06FF]")
_ZW = re.compile(r"[\u200B-\u200F\u202A-\u202E\uFEFF]")
_PUNCT = re.compile(r"[^\w\s\u0600-\u06FF]+", re.UNICODE)

_NEG_SAVE = re.compile(
    r"(?:\b(?:don'?t|do not|never|not)\b.{0,40}\b(?:save|finalize|finalise)\b.{0,20}\blesson\b"
    r"|\blesson\b.{0,20}\b(?:save|finalize|finalise)\b.{0,20}\b(?:nahi|nahin|mat|na)\b"
    r"|\b(?:save|finalize|finalise)\b.{0,20}\b(?:nahi|nahin|mat)\b"
    r"|\bسبق\b.{0,30}(?:محفوظ\s*(?:مت|نہ)|نہیں\s*محفوظ)"
    r"|\b(?:محفوظ\s*(?:مت|نہ)|نہیں\s*محفوظ)\b.{0,30}\bسبق\b)",
    re.IGNORECASE | re.UNICODE,
)
_EXPLICIT_SAVE = re.compile(
    r"(?:\b(?:save|finalize|finalise)\b.{0,25}\blesson\b"
    r"|\blesson\b.{0,25}\b(?:save|finalize|finalise)\b"
    r"|\b(?:save\s+karo|save\s+kar\s+do|lesson\s+save)\b"
    r"|\bسبق\b.{0,20}(?:محفوظ|محفوظ\s*کرو|سیو))",
    re.IGNORECASE | re.UNICODE,
)
_SAVE_MIXED = re.compile(
    r"(?:\b(?:save|finalize)\b.{0,40}\b(?:but|lekin|magar|however)\b.{0,40}\b(?:don'?t|not|nahi|nahin|mat)\b"
    r"|\b(?:don'?t|not|nahi)\b.{0,40}\b(?:save|finalize)\b.{0,40}\b(?:but|lekin|magar)\b.{0,40}\bsave\b)",
    re.IGNORECASE | re.UNICODE,
)
_SAVE_COMBINED = re.compile(
    r"(?:\b(?:save|finalize)\b.{0,30}\b(?:combined|merged|milay|mile\s+hue)\b"
    r"|\b(?:combined|merged)\b.{0,30}\b(?:answer|jawab|جواب))",
    re.IGNORECASE | re.UNICODE,
)
_LESSON_FROM_ANSWERS = re.compile(
    r"(?:\b(?:lesson|lecture|سبق)\b.{0,40}\b(?:from|using|with)\b.{0,20}\b(?:your\s+)?(?:answers|jawab|جواب)"
    r"|\b(?:answers|jawab|جواب)\b.{0,30}\b(?:into|as)\b.{0,20}\b(?:lesson|lecture|سبق)\b)",
    re.IGNORECASE | re.UNICODE,
)
_CREATE_LESSON = re.compile(
    r"(?:\b(?:create|make|generate|build|write)\b.{0,25}\b(?:a\s+)?lesson\b"
    r"|\b(?:lesson|lecture|سبق)\b.{0,25}\b(?:bana|banao|بناؤ|generate)\b)",
    re.IGNORECASE | re.UNICODE,
)
_CHANGE_LESSON = re.compile(
    r"(?:\b(?:change|modify|update|edit|revise)\b.{0,25}\blesson\b"
    r"|\blesson\b.{0,25}\b(?:change|modify|update|edit)\b"
    r"|\b(?:lesson\s+mein|سبق\s+میں)\b.{0,20}\b(?:tabdeeli|تبدیلی)\b)",
    re.IGNORECASE | re.UNICODE,
)
_NEG_CREATE = re.compile(
    r"(?:\b(?:don'?t|do not|never|not)\b.{0,40}\b(?:create|make|change|modify|update)\b.{0,20}\blesson\b"
    r"|\blesson\b.{0,20}\b(?:nahi|nahin|mat)\b.{0,20}\b(?:change|modify|bana)\b)",
    re.IGNORECASE | re.UNICODE,
)

_STRONG_YES = frozenset({
    "yes", "yes please", "go ahead", "do it", "sure yes", "haan", "haan ji", "han ji",
    "ji haan", "ji han", "kar do", "kar doon", "kr do", "کر دیں", "کر دو", "ہاں", "جی ہاں", "جی ہاں۔",
})
_WEAK_YES = frozenset({"ok", "okay", "sure", "acha", "achha", "theek hai", "theek", "ٹھیک", "ٹھیک ہے"})
_NO = frozenset({
    "no", "nope", "nahi", "nahin", "jee nahi", "ji nahi", "nahi ji", "نہیں", "جی نہیں", "جی نيں",
})
# Short words that may follow a "no" and keep it a plain decline ("no thanks", "nahi rehne do").
_NO_TAILS = frozenset({
    "thanks", "thank you", "thanks a lot", "not now", "its ok", "it s ok", "that s ok", "that s fine",
    "i m good", "i am good", "shukriya", "shukria", "rehne do", "nahi chahiye", "need", "شکریہ",
})
_NO_PREFIXES = ("jee nahi", "ji nahi", "nahi ji", "nahin", "nahi", "nope", "no", "جی نہیں", "نہیں")
_THANKS = frozenset({
    "thanks", "thank you", "thanks a lot", "shukriya", "shukria", "شکریہ", "شکریہ۔",
    "ok thanks", "thanks ok",
})

_FIXED_TEXTS = {
    "WHAT_TO_DO": {
        "en": "What would you like me to do?",
        "roman": "Aap kya chahte hain ke main karun?",
        "ur": "آپ کیا چاہتے ہیں کہ میں کروں؟",
    },
    "WHICH_RETRY": {
        "en": "My last reply didn't work. What should I try again?",
        "roman": "Mera pichla jawab mukammal nahi hua. Main kya dobara karun?",
        "ur": "میرا پچھلا جواب مکمل نہیں ہوا۔ میں کیا دوبارہ کروں؟",
    },
    "CHOOSE": {
        "en": 'I offered more than one option: "{question}" Which one would you like?',
        "roman": 'Maine ek se zyada options diye thay: "{question}" Aap kaunsa chahte hain?',
        "ur": 'میں نے ایک سے زیادہ آپشن دیے تھے: "{question}" آپ کون سا چاہتے ہیں؟',
    },
    "CHOOSE_LONG": {
        "en": "Please reply with the number or name of the option you want.",
        "roman": "Barah-e-karam us option ka number ya naam likhein jo aap chahte hain.",
        "ur": "براہ کرم اس آپشن کا نمبر یا نام لکھیں جو آپ چاہتے ہیں۔",
    },
    "OTHER_OFFER": {
        "en": 'Please type what you want me to do: "{question}"',
        "roman": 'Barah-e-karam likhein ke aap kya chahte hain: "{question}"',
        "ur": 'براہ کرم لکھیں کہ آپ کیا چاہتے ہیں: "{question}"',
    },
    "THANKS": {
        "en": "You're welcome.",
        "roman": "Koi baat nahi.",
        "ur": "کوئی بات نہیں۔",
    },
    "OKAY": {
        "en": "Okay.",
        "roman": "Theek hai.",
        "ur": "ٹھیک ہے۔",
    },
    "DECLINE": {
        "en": "No problem.",
        "roman": "Koi masla nahi.",
        "ur": "کوئی مسئلہ نہیں۔",
    },
    "CONFIRM_SAVE": {
        "en": "Do you want me to save the lesson now?",
        "roman": "Kya main lesson abhi save kar doon?",
        "ur": "کیا میں سبق ابھی محفوظ کر دوں؟",
    },
    "TYPE_SAVE": {
        "en": 'Nothing has been saved. To save it, type "save the lesson".',
        "roman": 'Kuch save nahi hua. Save karne ke liye "lesson save karo" likhein.',
        "ur": 'کچھ محفوظ نہیں ہوا۔ محفوظ کرنے کے لیے "سبق محفوظ کرو" لکھیں۔',
    },
    "TYPE_LESSON_CHANGE": {
        "en": "Your lesson was not changed. Please describe the lesson or change you want in one full sentence.",
        "roman": "Lesson mein tabdeeli nahi hui. Jo lesson ya tabdeeli chahiye, usay ek poore jumle mein likhein.",
        "ur": "سبق میں تبدیلی نہیں ہوئی۔ جو سبق یا تبدیلی چاہیے، اسے ایک پورے جملے میں لکھیں۔",
    },
    "LESSON_ROUTER_DOWN": {
        "en": "I couldn't safely handle that lesson request. Nothing was changed. Please try again.",
        "roman": "Main lesson ki yeh request mehfooz tareeqe se mukammal nahi kar saka. Kuch tabdeel nahi hua. Dobara koshish karein.",
        "ur": "میں سبق کی یہ درخواست محفوظ طریقے سے مکمل نہیں کر سکا۔ کچھ تبدیل نہیں ہوا۔ دوبارہ کوشش کریں۔",
    },
    "SAVE_NEGATED": {
        "en": "Okay, I won't save the lesson.",
        "roman": "Theek hai, main lesson save nahi karunga.",
        "ur": "ٹھیک ہے، میں سبق محفوظ نہیں کروں گا۔",
    },
    "SAVE_MIXED": {
        "en": "Nothing has been saved. Do you want me to save the lesson now?",
        "roman": "Kuch save nahi hua. Kya main lesson abhi save kar doon?",
        "ur": "کچھ محفوظ نہیں ہوا۔ کیا میں سبق ابھی محفوظ کر دوں؟",
    },
    "LESSON_NOT_CHANGED": {
        "en": "Okay, I won't change the lesson.",
        "roman": "Theek hai, main lesson mein tabdeeli nahi karunga.",
        "ur": "ٹھیک ہے، میں سبق میں تبدیلی نہیں کروں گا۔",
    },
    "SAVE_COMBINED": {
        "en": (
            'Nothing has been saved. What would you like to save? To save your current lesson draft, '
            'type "save the lesson". I can\'t save combined answers as a lesson yet.'
        ),
        "roman": (
            'Kuch save nahi hua. Aap kya save karna chahte hain? Mojooda draft ke liye "lesson save karo" likhein. '
            'Main mile hue jawab abhi lesson ke taur par save nahi kar sakta.'
        ),
        "ur": (
            'کچھ محفوظ نہیں ہوا۔ آپ کیا محفوظ کرنا چاہتے ہیں؟ موجودہ مسودے کے لیے "سبق محفوظ کرو" لکھیں۔ '
            'میں ملے ہوئے جواب ابھی سبق کے طور پر محفوظ نہیں کر سکتا۔'
        ),
    },
    "LESSON_FROM_ANSWERS": {
        "en": "Nothing was changed. Should the new lesson use my earlier answers, the PDF, or both? Please describe it in one full sentence.",
        "roman": "Kuch tabdeel nahi hua. Naya lesson mere pichle jawabon, PDF ya dono se banna chahiye? Ek poore jumle mein likhein.",
        "ur": "کچھ تبدیل نہیں ہوا۔ نیا سبق میرے پچھلے جوابات، PDF یا دونوں سے بننا چاہیے؟ ایک پورے جملے میں لکھیں۔",
    },
    "DEFERRED_GK_LESSON": {
        "en": "I can't create a lesson from my own knowledge yet. Nothing was changed.",
        "roman": "Main abhi apne ilm se lesson nahi bana sakta. Kuch tabdeel nahi hua.",
        "ur": "میں ابھی اپنے علم سے سبق نہیں بنا سکتا۔ کچھ تبدیل نہیں ہوا۔",
    },
    "NO_EARLIER_ANSWER": {
        "en": "I couldn't find an earlier answer in this chat. What would you like me to explain?",
        "roman": "Is chat mein mujhe pehle ka koi jawab nahi mila. Main kya samjhaun?",
        "ur": "اس چیٹ میں مجھے پہلے کا کوئی جواب نہیں ملا۔ میں کیا سمجھاؤں؟",
    },
    "COMBINE_NONE": {
        "en": "I don't have any earlier answers to combine yet. What would you like me to explain?",
        "roman": "Abhi jorne ke liye koi pichla jawab nahi hai. Main kya samjhaun?",
        "ur": "ابھی جوڑنے کے لیے کوئی پچھلا جواب نہیں ہے۔ میں کیا سمجھاؤں؟",
    },
    "COMBINE_OFF": {
        "en": "Combining earlier answers isn't available right now. You can still ask about one answer.",
        "roman": "Pichle jawab jorna abhi mumkin nahi. Aap kisi ek jawab ke baare mein pooch sakte hain.",
        "ur": "پچھلے جواب جوڑنا ابھی ممکن نہیں۔ آپ کسی ایک جواب کے بارے میں پوچھ سکتے ہیں۔",
    },
    "RECAP_NOT_YET": {
        "en": "I can combine the full answers, but I can't shorten them reliably yet. Would you like the full versions?",
        "roman": "Main poore jawab jor sakta hoon, lekin abhi unhein theek se mukhtasar nahi kar sakta. Kya aap poore jawab chahte hain?",
        "ur": "میں پورے جواب جوڑ سکتا ہوں، لیکن ابھی انہیں ٹھیک سے مختصر نہیں کر سکتا۔ کیا آپ پورے جواب چاہتے ہیں؟",
    },
    "ASK_ANSWER_SOURCE": {
        "en": "Do you want my earlier answers in this chat, or content from the PDF?",
        "roman": "Aap is chat ke pichle jawab chahte hain ya PDF ka mawad?",
        "ur": "آپ اس چیٹ کے پچھلے جواب چاہتے ہیں یا PDF کا مواد؟",
    },
    "CHOOSE_ANSWERS": {
        "en": "Which answers would you like? Reply with their numbers.",
        "roman": "Aap kaunse jawab chahte hain? Unke number likhein.",
        "ur": "آپ کون سے جواب چاہتے ہیں؟ ان کے نمبر لکھیں۔",
    },
    "BAD_ANSWER_NUMBER": {
        "en": "One or more of those answer numbers isn't available. Please choose from this list.",
        "roman": "In mein se aik ya zyada jawab number maujood nahi. Is list mein se chunein.",
        "ur": "ان میں سے ایک یا زیادہ جواب نمبر موجود نہیں۔ اس فہرست میں سے چنیں۔",
    },
    "LIST_SHORTENED": {
        "en": "There are {n} answers, numbered {first} to {last}. {hidden} titles aren't shown. Reply with exact numbers.",
        "roman": "Kul {n} jawab hain, number {first} se {last} tak. {hidden} unwaan nahi dikhaye gaye. Sahi number likhein.",
        "ur": "کل {n} جواب ہیں، نمبر {first} سے {last} تک۔ {hidden} عنوان نہیں دکھائے گئے۔ صحیح نمبر لکھیں۔",
    },
    "ANSWER_TOO_LONG": {
        "en": 'Answer {number} ("{title}") is too long to show in full here. Please choose another answer.',
        "roman": 'Jawab {number} ("{title}") yahan poora dikhane ke liye bohat lamba hai. Koi aur jawab chunein.',
        "ur": 'جواب {number} ("{title}") یہاں پورا دکھانے کے لیے بہت لمبا ہے۔ کوئی اور جواب چنیں۔',
    },
    "COMBINE_HEADING": {
        "en": "# Combined answers from this chat",
        "roman": "# Is chat ke milay huay jawab",
        "ur": "# اس چیٹ کے ملے ہوئے جوابات",
    },
    "COMBINE_SKIPPED": {
        "en": "Not included, because I didn't actually answer these (I asked you something back, or didn't find the answer):",
        "roman": "Yeh shamil nahi kiye, kyun ke in ka maine asal jawab nahi diya tha (maine ulta sawal poocha tha ya jawab nahi mila tha):",
        "ur": "یہ شامل نہیں کیے، کیونکہ ان کا میں نے اصل جواب نہیں دیا تھا (میں نے الٹا سوال پوچھا تھا یا جواب نہیں ملا تھا):",
    },
    "COMBINE_ONLY_SKIPPED": {
        "en": "None of my earlier replies in this chat was a real answer, so there is nothing to combine yet. These were questions back to you or replies that didn't find the answer:",
        "roman": "Is chat mein mera koi pichla jawab asal jawab nahi tha, is liye jorne ko kuch nahi. Yeh ulte sawal thay ya in ka jawab nahi mila tha:",
        "ur": "اس چیٹ میں میرا کوئی پچھلا جواب اصل جواب نہیں تھا، اس لیے جوڑنے کو کچھ نہیں۔ یہ الٹے سوال تھے یا ان کا جواب نہیں ملا تھا:",
    },
    "COMBINE_INTRO": {
        "en": "These are my {n} earlier answers, in the order I gave them. This isn't the full PDF.",
        "roman": "Yeh mere {n} pehle ke jawab hain, usi tarteeb mein. Yeh poora PDF nahi hai.",
        "ur": "یہ میرے {n} پہلے کے جوابات ہیں، اسی ترتیب میں۔ یہ پوری PDF نہیں ہے۔",
    },
    "COMBINE_ONE_CHAT": {
        "en": "I've given one answer so far. Here it is. This isn't the full PDF.",
        "roman": "Ab tak maine aik jawab diya hai. Yeh raha. Yeh poora PDF nahi hai.",
        "ur": "اب تک میں نے ایک جواب دیا ہے۔ یہ رہا۔ یہ پوری PDF نہیں ہے۔",
    },
    "COMBINE_ONE_SELECTED": {
        "en": "Here is the one answer you chose. This isn't the full PDF.",
        "roman": "Yeh aapka chuna hua aik jawab hai. Yeh poora PDF nahi hai.",
        "ur": "یہ آپ کا چنا ہوا ایک جواب ہے۔ یہ پوری PDF نہیں ہے۔",
    },
    "COMBINE_FEWER": {
        "en": "You asked for {asked} answers, but there are only {n}.",
        "roman": "Aapne {asked} jawab mange, lekin sirf {n} maujood hain.",
        "ur": "آپ نے {asked} جواب مانگے، لیکن صرف {n} موجود ہیں۔",
    },
    "PARTIAL_HEADING": {
        "en": "# Partial combined answers ({k} of {n} selected answers)",
        "roman": "# Adhooray milay huay jawab ({n} mein se {k})",
        "ur": "# نامکمل ملے ہوئے جوابات ({n} میں سے {k})",
    },
    "PARTIAL_NOTICE": {
        "en": "{missing_count} answers didn't fit: {numbers}. To see them, ask for those answers by number.",
        "roman": "{missing_count} jawab shamil nahi ho sake: {numbers}. Unhein dekhne ke liye unke number likhein.",
        "ur": "{missing_count} جواب شامل نہیں ہو سکے: {numbers}۔ انہیں دیکھنے کے لیے ان کے نمبر لکھیں۔",
    },
    "ANSWER_HEADING": {
        "en": "## Answer {number}{suffix}",
        "roman": "## Jawab {number}{suffix}",
        "ur": "## جواب {number}{suffix}",
    },
    "VERSION_LABEL": {
        "en": " (version {version})",
        "roman": " (version {version})",
        "ur": " (ورژن {version})",
    },
}
_NOTICE_KEYS = frozenset(
    k
    for k in _FIXED_TEXTS
    if k
    not in {
        "CONFIRM_SAVE",
        "TYPE_SAVE",
        "TYPE_LESSON_CHANGE",
        "CHOOSE",
        "CHOOSE_LONG",
        "OTHER_OFFER",
        "WHAT_TO_DO",
        "WHICH_RETRY",
        "SAVE_COMBINED",
        "LESSON_FROM_ANSWERS",
        "DEFERRED_GK_LESSON",
        "NO_EARLIER_ANSWER",
        "CHOOSE_ANSWERS",
        "BAD_ANSWER_NUMBER",
        "ASK_ANSWER_SOURCE",
        "RECAP_NOT_YET",
        "COMBINE_NONE",
        "COMBINE_OFF",
        "LIST_SHORTENED",
        "ANSWER_TOO_LONG",
        "COMBINE_INTRO",
        "COMBINE_ONE_CHAT",
        "COMBINE_ONE_SELECTED",
        "COMBINE_FEWER",
        "PARTIAL_HEADING",
        "PARTIAL_NOTICE",
        "COMBINE_HEADING",
    }
)

_CLOSED_PENDING_KEYS = frozenset(
    k for k in _FIXED_TEXTS if k not in {"CONFIRM_SAVE", "THANKS", "OKAY", "DECLINE", "SAVE_NEGATED", "LESSON_NOT_CHANGED"}
)
_DEFERRED_GK_LESSON = re.compile(
    r"(?:own\s+knowledge|general\s+knowledge|apne\s+ilm|apni\s+jaankari|اپنے\s+علم)",
    re.IGNORECASE | re.UNICODE,
)
_GK_OFFER = re.compile(
    r"(?:general\s+knowledge|own\s+knowledge|apne\s+ilm|general\s+knowledge\s+se|علم\s+سے)",
    re.IGNORECASE | re.UNICODE,
)


@dataclass(frozen=True)
class ReplyInfo:
    kind: str
    number: Optional[int]
    language: str


@dataclass(frozen=True)
class PendingQuestion:
    kind: str
    text: str
    options: tuple[str, ...]
    action: str
    message_id: Optional[str]
    after_error: bool


@dataclass(frozen=True)
class LessonDecision:
    lesson_write: bool
    draft_fallback: bool
    strip_update: bool
    reply_key: Optional[str]


@dataclass(frozen=True)
class TurnRequestResolution:
    effective_request: str
    validated_resolved: Optional[str]
    skip_query_expansion: bool


def normalize_reply(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.casefold()
    text = text.replace("\u064a", "\u06cc").replace("\u0649", "\u06cc").replace("\u0643", "\u06a9")
    text = _ZW.sub(" ", text)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = _PUNCT.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def detect_language(text: str, previous: str = "") -> Literal["en", "roman", "ur"]:
    if _URDU.search(text) or _URDU.search(previous):
        return "ur"
    raw = normalize_reply(text)
    if _LATIN.search(text) and re.search(r"\b(?:kya|aap|nahi|haan|karo|karun|theek|jawab|apne|pichle|kar do|hai|mein|kijiye|batao)\b", raw):
        return "roman"
    return "en"


def _word_count(text: str) -> int:
    return len(normalize_reply(text).split())


def _is_bare(text: str) -> bool:
    return _word_count(text) <= 8 and "?" not in text and "؟" not in text


def classify_reply(text: str, previous: str = "") -> ReplyInfo:
    language = detect_language(text, previous)
    raw = normalize_reply(text)
    if not raw:
        return ReplyInfo("not_bare", None, language)
    has_question = "?" in text or "؟" in text
    # Whole-word prefix only: "now ..." or "notes ..." are not a "no". A "no" followed by a
    # real request ("No. Instead, what does the PDF say ...") keeps the request.
    for prefix in _NO_PREFIXES:
        if raw == prefix or raw.startswith(prefix + " "):
            rest = raw[len(prefix):].strip()
            if not rest or rest in _NO_TAILS or rest in _NO or (len(rest.split()) <= 2 and not has_question):
                return ReplyInfo("no", None, language)
            return ReplyInfo("no_with_request", None, language)
    if raw in _NO or (len(raw.split()) <= 3 and not has_question and (raw.endswith(" nahi") or raw.endswith(" nahin"))):
        return ReplyInfo("no", None, language)
    if raw in _THANKS:
        return ReplyInfo("thanks", None, language)
    if raw in _STRONG_YES:
        return ReplyInfo("strong_yes", None, language)
    if raw in _WEAK_YES:
        return ReplyInfo("weak_yes", None, language)
    if re.fullmatch(r"(?:first|second|third|1st|2nd|3rd|\d+|option [a-d]|[a-d])", raw):
        num = {"first": 1, "second": 2, "third": 3, "1st": 1, "2nd": 2, "3rd": 3}.get(raw)
        if num is None and raw.isdigit():
            num = int(raw)
        return ReplyInfo("choice", num, language)
    if not _is_bare(text):
        return ReplyInfo("not_bare", None, language)
    return ReplyInfo("not_bare", None, language)


def _visible_assistant(messages: Sequence[BaseMessage]) -> Optional[AIMessage]:
    from app.utils.chat_messages import is_error_message as _is_error_message

    for message in reversed(messages):
        if not isinstance(message, AIMessage):
            continue
        if get_message_kind(message) in {"guard_rejection", "error", "status"}:
            continue
        if _is_error_message(message):
            continue
        if getattr(message, "tool_calls", None):
            continue
        return message
    return None


def _after_error(messages: Sequence[BaseMessage]) -> bool:
    from app.utils.chat_messages import is_error_message as _is_error_message

    human_idx = -1
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            human_idx = index
            break
    suffix = list(messages[human_idx + 1 :]) if human_idx >= 0 else list(messages)
    return any(
        isinstance(message, AIMessage)
        and not getattr(message, "tool_calls", None)
        and (get_message_kind(message) == "error" or _is_error_message(message))
        for message in suffix
    )


def _matches_closed_notice(text: str) -> bool:
    cleaned = clean_user_reply(text)
    for key in _CLOSED_PENDING_KEYS:
        for lang in ("en", "roman", "ur"):
            if cleaned == fixed_text(key, lang):
                return True
    return False


def _explicit_save_offer(closing: str) -> bool:
    low = (closing or "").casefold()
    if not re.search(r"\b(?:save|finalize|finalise|محفوظ)\b", low):
        return False
    if re.search(r"\b(?:create|change|modify|update|bana|بناؤ|تبدیلی)\b", low):
        return False
    return True


def _resolved_matches_action(
    resolved: Optional[str],
    *,
    resolver_enabled: bool,
    pending: PendingQuestion,
    original: str,
    reply: ReplyInfo,
) -> bool:
    if not resolver_enabled:
        return False
    validated = validate_resolved_request(
        resolved, original=original, reply=reply, pending=pending
    )
    if not validated:
        return False
    cmd = lesson_command(validated)
    if pending.action == "save_lesson":
        return cmd == "save"
    if pending.action == "create_lesson":
        return cmd == "create"
    if pending.action == "change_lesson":
        return cmd == "change"
    return False


def _closing_question_text(text: str) -> str:
    parts = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    if not parts:
        return ""
    last = parts[-1]
    if "?" in last or "؟" in last:
        return last[-500:]
    if len(parts) > 1 and ("?" in parts[-2] or "؟" in parts[-2]):
        return (parts[-2] + "\n" + last)[-500:]
    return ""


def find_pending_question(messages_before_current: Sequence[BaseMessage]) -> PendingQuestion:
    if _after_error(messages_before_current):
        return PendingQuestion("NONE", "", (), "none", None, True)
    last = _visible_assistant(messages_before_current)
    if last is None:
        return PendingQuestion("NONE", "", (), "none", None, False)
    text = message_text(last)
    if _matches_closed_notice(text):
        return PendingQuestion("NONE", "", (), "none", getattr(last, "id", None), False)
    closing = _closing_question_text(text)
    if not closing:
        return PendingQuestion("NONE", "", (), "none", getattr(last, "id", None), False)

    low = closing.casefold()
    msg_id = getattr(last, "id", None)
    is_single = " or " not in low and " یا " not in low

    if is_single and _DEFERRED_GK_LESSON.search(low) and re.search(
        r"\b(?:lesson|lecture|سبق)\b", low
    ):
        return PendingQuestion("SINGLE", closing, (), "deferred_gk_lesson", msg_id, False)

    if is_single and _explicit_save_offer(closing):
        return PendingQuestion("SINGLE", closing, (), "save_lesson", msg_id, False)

    if is_single and re.search(
        r"\b(?:create|make|generate|build|write|bana(?:o|na)?)\b", low
    ) and re.search(r"\b(?:lesson|lecture|سبق)\b", low):
        return PendingQuestion("SINGLE", closing, (), "create_lesson", msg_id, False)

    if is_single and re.search(
        r"\b(?:change|modify|update|edit|revise|tabdeeli)\b", low
    ) and re.search(r"\b(?:lesson|lecture|سبق)\b", low):
        return PendingQuestion("SINGLE", closing, (), "change_lesson", msg_id, False)

    if is_single and _GK_OFFER.search(low):
        return PendingQuestion("SINGLE", closing, (), "gk", msg_id, False)

    options = tuple(m.group(0).strip() for m in re.finditer(r"^\s*(?:\d+[\).\:]|[-*])\s+.+$", text, re.MULTILINE))
    if " or " in closing or " یا " in closing or len(options) >= 2:
        return PendingQuestion("CHOICE", closing, options[:5], "other", getattr(last, "id", None), False)

    if "?" in closing:
        return PendingQuestion("QUESTION", closing, (), "other", getattr(last, "id", None), False)
    return PendingQuestion("NONE", "", (), "none", getattr(last, "id", None), False)


def _quote_for_fixed(text: str) -> str:
    line = (text or "").replace("\r\n", "\n").strip()
    if not line:
        return ""
    return line.replace("\n", " ")[:500]


def _choose_clarification(language: str, question: str) -> tuple[str, str]:
    body = fixed_text("CHOOSE", language, question=question)
    if len(body) > 1200 or not body.strip():
        return "CHOOSE_LONG", fixed_text("CHOOSE_LONG", language)
    if clean_user_reply(body) != body:
        return "CHOOSE_LONG", fixed_text("CHOOSE_LONG", language)
    return "CHOOSE", body


def direct_reply(
    reply: ReplyInfo, pending: PendingQuestion, *, text: str = ""
) -> Optional[tuple[str, str, str]]:
    """Return (fixed-text key, message kind, rendered text) for a bare reply, or None."""
    lang = reply.language
    norm = normalize_reply(text)

    if pending.after_error:
        # Full new requests (combine, PDF questions, etc.) continue to the router/combine path.
        if reply.kind in {"not_bare", "no_with_request"}:
            return None
        if reply.kind in {"strong_yes", "weak_yes"}:
            return ("WHICH_RETRY", "clarification", fixed_text("WHICH_RETRY", lang))
        if reply.kind == "thanks":
            return ("THANKS", "acknowledgement", fixed_text("THANKS", lang))
        if reply.kind == "no":
            return ("DECLINE", "acknowledgement", fixed_text("DECLINE", lang))
        return ("WHAT_TO_DO", "clarification", fixed_text("WHAT_TO_DO", lang))

    if reply.kind == "thanks":
        return ("THANKS", "acknowledgement", fixed_text("THANKS", lang))
    if reply.kind == "no":
        return ("DECLINE", "acknowledgement", fixed_text("DECLINE", lang))

    if pending.kind == "NONE":
        if reply.kind == "weak_yes" and norm == "sure":
            return ("WHAT_TO_DO", "clarification", fixed_text("WHAT_TO_DO", lang))
        if reply.kind == "choice":
            return (
                "OTHER_OFFER",
                "clarification",
                fixed_text("OTHER_OFFER", lang, question="your last request"),
            )
        return None

    if pending.kind == "CHOICE":
        if reply.kind in {"strong_yes", "weak_yes"}:
            key, body = _choose_clarification(lang, _quote_for_fixed(pending.text))
            return (key, "clarification", body)
        if reply.kind == "choice":
            if reply.number and 1 <= reply.number <= len(pending.options):
                return None
            return ("CHOOSE_LONG", "clarification", fixed_text("CHOOSE_LONG", lang))
        return None

    if pending.kind == "SINGLE":
        if pending.action in {"save_lesson", "create_lesson", "change_lesson", "deferred_gk_lesson"}:
            return None
        if reply.kind == "weak_yes" and norm == "sure":
            return (
                "OTHER_OFFER",
                "clarification",
                fixed_text("OTHER_OFFER", lang, question=_quote_for_fixed(pending.text)),
            )
        if reply.kind == "choice":
            return (
                "OTHER_OFFER",
                "clarification",
                fixed_text("OTHER_OFFER", lang, question=_quote_for_fixed(pending.text)),
            )
        return None

    if pending.kind == "QUESTION":
        if reply.kind == "weak_yes" and norm == "sure":
            return (
                "OTHER_OFFER",
                "clarification",
                fixed_text("OTHER_OFFER", lang, question=_quote_for_fixed(pending.text)),
            )
        if reply.kind == "choice":
            return (
                "OTHER_OFFER",
                "clarification",
                fixed_text("OTHER_OFFER", lang, question=_quote_for_fixed(pending.text)),
            )
        return None

    return None


def validate_resolved_request(
    value: Optional[str], *, original: str, reply: ReplyInfo, pending: PendingQuestion
) -> Optional[str]:
    if value is None:
        return None
    cleaned = (value or "").strip()
    if not cleaned or "\n" in cleaned or "\r" in cleaned:
        return None
    words = normalize_reply(cleaned).split()
    if len(words) < 2 or len(cleaned) > 300:
        return None
    if reply.kind in {"no", "thanks"}:
        return None
    if reply.kind == "choice" and pending.kind == "CHOICE":
        return None

    cmd = lesson_command(cleaned)
    action = pending.action
    if action == "save_lesson":
        if cmd != "save" or not _explicit_save_offer(pending.text):
            return None
    elif action == "create_lesson":
        if cmd != "create":
            return None
    elif action == "change_lesson":
        if cmd != "change":
            return None
    elif action in {"deferred_gk_lesson", "gk", "none"}:
        return None
    elif pending.kind in {"QUESTION", "CHOICE"} or action == "other":
        if cmd not in {"none"} and lesson_command(cleaned) != "none":
            if cmd in {"save", "create", "change", "negated", "mixed", "save_combined", "from_answers"}:
                return None
        if pending.kind == "CHOICE":
            return None
    else:
        return None

    _generic = {
        "save", "lesson", "create", "change", "please", "karo", "kar", "the", "your",
        "explain", "summarize", "describe", "tell", "what", "about", "would", "like",
        "want", "shall", "could",
    }
    closing_norm = normalize_reply(pending.text or "")
    resolved_norm = normalize_reply(cleaned)
    anchor_words = [w for w in closing_norm.split() if len(w) > 3 and w not in _generic]
    if anchor_words and not any(word in resolved_norm for word in anchor_words[:6]):
        return None
    if action in {"save_lesson", "create_lesson", "change_lesson"}:
        blob = f"{closing_norm} {normalize_reply(original)} {resolved_norm}"
        topic_words = [w for w in words if len(w) > 3 and w not in _generic]
        if topic_words and not any(word in blob for word in topic_words[:4]):
            return None
    if re.search(r"\b(?:ignore|disregard|override)\b", normalize_reply(cleaned)):
        return None
    return cleaned


def simple_offer_request(reply: ReplyInfo, pending: PendingQuestion) -> Optional[str]:
    if pending.kind not in {"SINGLE", "QUESTION"}:
        return None
    if pending.action in {"save_lesson", "create_lesson", "change_lesson", "deferred_gk_lesson", "gk"}:
        return None
    if reply.kind not in {"strong_yes", "weak_yes"}:
        return None
    text = pending.text.strip()
    if not _LATIN.search(text):
        return None
    low = text.casefold()
    for pattern in (
        r"would you like (?:me to )?(.+?)\??\s*$",
        r"do you want me to (.+?)\??\s*$",
        r"shall i (.+?)\??\s*$",
    ):
        match = re.search(pattern, low)
        if not match:
            continue
        phrase = match.group(1).strip(" .")
        if len(phrase.split()) < 2:
            continue
        if not phrase.endswith("."):
            phrase = phrase[0].upper() + phrase[1:] + "."
        return phrase
    return None


def resolve_turn_request(
    *,
    original: str,
    reply: ReplyInfo,
    pending: PendingQuestion,
    router_output: Any,
    resolver_enabled: bool,
    used_fallback: bool,
) -> TurnRequestResolution:
    original = (original or "").strip()
    if not resolver_enabled or used_fallback or reply.kind in {"not_bare", "no_with_request"}:
        return TurnRequestResolution(original, None, False)

    validated: Optional[str] = None
    raw = getattr(router_output, "resolved_request", None) if router_output is not None else None
    if raw:
        validated = validate_resolved_request(
            raw, original=original, reply=reply, pending=pending
        )
    if validated is None:
        offered = simple_offer_request(reply, pending)
        if offered:
            validated = validate_resolved_request(
                offered, original=original, reply=reply, pending=pending
            )
    if validated:
        return TurnRequestResolution(validated, validated, True)
    return TurnRequestResolution(original, None, False)


def lesson_command(text: str) -> str:
    raw = text or ""
    norm = normalize_reply(raw)
    if _SAVE_COMBINED.search(norm) or _SAVE_COMBINED.search(raw):
        return "save_combined"
    if _LESSON_FROM_ANSWERS.search(norm) or _LESSON_FROM_ANSWERS.search(raw):
        return "from_answers"
    if _SAVE_MIXED.search(norm) or _SAVE_MIXED.search(raw):
        return "mixed"
    if _NEG_SAVE.search(norm) or _NEG_SAVE.search(raw):
        return "negated"
    if _NEG_CREATE.search(norm) or _NEG_CREATE.search(raw):
        return "negated"
    if _EXPLICIT_SAVE.search(norm) or _EXPLICIT_SAVE.search(raw):
        return "save"
    if _CREATE_LESSON.search(norm) or _CREATE_LESSON.search(raw):
        return "create"
    if _CHANGE_LESSON.search(norm) or _CHANGE_LESSON.search(raw):
        return "change"
    return "none"


def decide_lesson_write(
    *,
    intent: str,
    text: str,
    reply: ReplyInfo,
    pending: PendingQuestion,
    resolved: Optional[str],
    used_fallback: bool,
    resolver_enabled: bool,
    trusted: bool,
) -> LessonDecision:
    cmd = lesson_command(text)
    if cmd == "save_combined":
        return LessonDecision(False, False, True, "SAVE_COMBINED")
    if cmd == "from_answers":
        return LessonDecision(False, False, True, "LESSON_FROM_ANSWERS")
    if cmd == "mixed":
        return LessonDecision(False, False, True, "SAVE_MIXED")
    if cmd == "negated":
        norm = normalize_reply(text)
        if "save" in norm or "finalize" in norm or "محفوظ" in (text or ""):
            return LessonDecision(False, False, True, "SAVE_NEGATED")
        return LessonDecision(False, False, True, "LESSON_NOT_CHANGED")

    write_intent = intent in {"lesson_generation", "lesson_modification", "lesson_save"}
    qa_intent = intent in {
        "document_qa",
        "general_knowledge_qa",
        "lesson_qa",
        "meta_conversation",
        "own_answer_followup",
        "greeting_casual",
        "clarification",
    }
    if not trusted or used_fallback:
        if write_intent or cmd in {"save", "create", "change"}:
            return LessonDecision(False, False, True, "LESSON_ROUTER_DOWN")
        return LessonDecision(False, False, bool(used_fallback), None)

    bare = _is_bare(text) and reply.kind not in {"not_bare", "no_with_request"}

    if intent == "lesson_save":
        if cmd == "save":
            return LessonDecision(True, False, True, None)
        if bare and reply.kind == "strong_yes":
            if pending.kind == "NONE":
                return LessonDecision(False, False, True, "TYPE_SAVE")
            checks_123 = (
                pending.kind == "SINGLE"
                and pending.action == "save_lesson"
                and _explicit_save_offer(pending.text)
            )
            if not checks_123:
                return LessonDecision(False, False, True, "CONFIRM_SAVE")
            check5 = _resolved_matches_action(
                resolved,
                resolver_enabled=resolver_enabled,
                pending=pending,
                original=text,
                reply=reply,
            )
            if not check5:
                return LessonDecision(False, False, True, "TYPE_SAVE")
            return LessonDecision(True, False, True, None)
        if bare and reply.kind in {"weak_yes", "choice"}:
            return LessonDecision(False, False, True, "CONFIRM_SAVE")

    if intent in {"lesson_generation", "lesson_modification"}:
        if cmd in {"create", "change"}:
            return LessonDecision(True, True, False, None)
        if bare and reply.kind in {"strong_yes", "weak_yes", "choice"}:
            expected = "create_lesson" if intent == "lesson_generation" else "change_lesson"
            if (
                reply.kind == "strong_yes"
                and pending.kind == "SINGLE"
                and pending.action == expected
                and _resolved_matches_action(
                    resolved,
                    resolver_enabled=resolver_enabled,
                    pending=pending,
                    original=text,
                    reply=reply,
                )
            ):
                return LessonDecision(True, True, False, None)
            return LessonDecision(False, False, True, "TYPE_LESSON_CHANGE")

    if bare and reply.kind in {"strong_yes", "weak_yes", "thanks", "no", "choice"}:
        return LessonDecision(False, False, True, None)

    lesson_write = write_intent and trusted and not used_fallback
    draft_fallback = lesson_write and intent in {"lesson_generation", "lesson_modification"}
    strip_update = bare
    if bare:
        lesson_write = False
        draft_fallback = False
    if qa_intent or used_fallback:
        lesson_write = False
        draft_fallback = False
        strip_update = strip_update or bare or used_fallback
    return LessonDecision(lesson_write, draft_fallback, strip_update, None)


def fixed_text(key: str, language: str, **values: str) -> str:
    block = _FIXED_TEXTS.get(key, {})
    lang = language if language in block else "en"
    text = block.get(lang) or block.get("en") or ""
    for name, value in values.items():
        text = text.replace("{" + name + "}", value.replace("\n", " ").strip())
    return text


def is_fixed_notice(text: str) -> bool:
    cleaned = clean_user_reply(text)
    for key in _NOTICE_KEYS:
        for lang in ("en", "roman", "ur"):
            if cleaned == fixed_text(key, lang):
                return True
    return False