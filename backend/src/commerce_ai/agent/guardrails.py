"""Zero-token pre-LLM input guardrails enforcing safety, injection, and INV-09 PII bounds."""

import re
import unicodedata
from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict

from commerce_ai.config.settings import (
    API_KEY_PREFIX_RE,
    AppSettings,
    collect_settings_secrets,
)
from commerce_ai.domain.models import RankedOffer

_ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]")
_LATIN_CHAR_RE = re.compile(r"[A-Za-z]")
_ARABIC_DIACRITICS_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_ARABIC_ORTHOGRAPHY_TRANS = str.maketrans(
    {
        "\u0622": "\u0627",  # آ -> ا
        "\u0623": "\u0627",  # أ -> ا
        "\u0625": "\u0627",  # إ -> ا
        "\u0671": "\u0627",  # ٱ -> ا
        "\u0624": "\u0648",  # ؤ -> و
        "\u0626": "\u064a",  # ئ -> ي
        "\u0629": "\u0647",  # ة -> ه
        "\u0649": "\u064a",  # ى -> ي
        "\u06a9": "\u0643",  # Persian ک -> ك
        "\u06aa": "\u0643",  # Swash ڪ -> ك
        "\u06cc": "\u064a",  # Persian/Urdu ی -> ي
        "\u06d2": "\u064a",  # Urdu ے -> ي
        "\u06c1": "\u0647",  # Urdu ہ -> ه
        "\u06be": "\u0647",  # Urdu ھ -> ه
        "\u06d5": "\u0647",  # Kurdish/Uyghur ە -> ه
        "\u06c0": "\u0647",  # ۀ -> ه
    }
)
_CONFUSABLE_LATIN_TRANS = str.maketrans(
    {
        # Common Cyrillic confusables (lowercase after .lower())
        "\u0430": "a",  # а -> a
        "\u0432": "b",  # в -> b
        "\u0435": "e",  # е -> e
        "\u043a": "k",  # к -> k
        "\u043c": "m",  # м -> m
        "\u043d": "h",  # н -> h
        "\u043e": "o",  # о -> o
        "\u0440": "p",  # р -> p
        "\u0441": "c",  # с -> c
        "\u0442": "t",  # т -> t
        "\u0443": "y",  # у -> y
        "\u0445": "x",  # х -> x
        "\u0455": "s",  # ѕ -> s
        "\u0456": "i",  # і -> i
        "\u0458": "j",  # ј -> j
        # Common Greek confusables (lowercase)
        "\u03b1": "a",  # α -> a
        "\u03b5": "e",  # ε -> e
        "\u03b9": "i",  # ι -> i
        "\u03bf": "o",  # ο -> o
        "\u03c1": "p",  # ρ -> p
    }
)
_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

_DISALLOWED_BIDI_CODEPOINTS = frozenset(
    {
        0x202A,  # LRE
        0x202B,  # RLE
        0x202C,  # PDF
        0x202D,  # LRO
        0x202E,  # RLO
        0x2066,  # LRI
        0x2067,  # RLI
        0x2068,  # FSI
        0x2069,  # PDI
    }
)

_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[\s./-]?){11,18}\d(?!\d)")
_SLASH_GROUPED_CARD_RE = re.compile(r"(?<!\d)[3456]\d{3}/\d{4}/\d{4}/\d{4}(?!\d)")
_CARD_KEYWORD_RE = re.compile(
    r"\b(?:credit\s*card|debit\s*card|card\s*number|visa|mastercard|amex)\b"
    r"|(?:بطاقه\s*ائتمان|رقم\s*(?:البطاقه|الكارت)|فيزا|ماستركارد)",
    re.IGNORECASE,
)

# Regional IBANs (EG 29 chars, SA 24 chars, AE 23 chars) plus generic labeled/MOD-97 IBANs.
_REGIONAL_IBAN_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Egypt IBAN: EG + 27 digits (29 chars total), optional spacing/hyphens
    re.compile(r"(?<![a-z0-9])eg(?:[\s-]?\d){27}(?![a-z0-9])", re.IGNORECASE),
    # UAE IBAN: AE + 21 digits (23 chars total), optional spacing/hyphens
    re.compile(r"(?<![a-z0-9])ae(?:[\s-]?\d){21}(?![a-z0-9])", re.IGNORECASE),
    # Saudi IBAN: SA + 22 digits (24 chars total), optional spacing/hyphens
    re.compile(r"(?<![a-z0-9])sa(?:[\s-]?\d){22}(?![a-z0-9])", re.IGNORECASE),
    # Saudi IBAN contiguous alphanumeric: SA + 4 digits + 18 alphanumeric (24 chars)
    re.compile(r"(?<![a-z0-9])sa\d{4}[a-z0-9]{18}(?![a-z0-9])", re.IGNORECASE),
)
_SA_GROUPED_IBAN_RE = re.compile(
    r"(?<![a-z0-9])(sa\d{2}(?:[\s-][a-z0-9]{4}){5})(?![a-z0-9])",
    re.IGNORECASE,
)
_LABELED_IBAN_RE = re.compile(
    r"(?:\biban\b|(?:رقم\s+)?(?:ال)?ايبان)\s*(?:is|هو|:|=|#)?\s*"
    r"([a-z]{2}\d{2}(?:[\s-]?[a-z0-9]){11,30})(?![a-z0-9])",
    re.IGNORECASE,
)
_GENERIC_IBAN_CANDIDATE_RE = re.compile(
    r"(?<![a-z0-9])([a-z]{2}\d{2}(?:[\s-]?[a-z0-9]{4}){2,7}(?:[\s-]?[a-z0-9]{1,4})?)(?![a-z0-9])",
    re.IGNORECASE,
)

_ID_VALUE_TOKEN_RE = r"(?:\d(?:[\s-]?\d){5,}|(?=[a-z0-9-]*\d{4})[a-z0-9-]{6,})"

_PII_PAYMENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    # CVV / CVC / security code
    re.compile(
        r"\b(?:cvv|cvc|cvv2|cid)\b\s*(?:is|:|=|#|-)?\s*\d{3,4}\b"
        r"|\bcard\s+security\s+code\b\s*(?:is|:|=)?\s*\d{3,4}\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:رمز\s+التحقق|رمز\s+الامان|كود\s+(?:الامان|البطاقه|الكارت)"
        r"|الرقم\s+السري\s+(?:للبطاقه|للكارت|للفيزا))\s*(?:هو|:|=)?\s*\d{3,4}\b"
    ),
    # Passwords / PINs — require disclosure syntax or credential-like payload so shopping
    # feature queries like "smart door lock with password and fingerprint" stay allowed.
    re.compile(
        r"\b(?:password|passwd|pwd|passcode|pin\s+code|atm\s+pin)\b\s*(?:is|:|=)\s*\S+"
        r"|\b(?:my|our|account|login|wifi|bank|card|atm)\s+"
        r"(?:password|passwd|pwd|passcode|pin(?:\s+code)?)\b\s*(?:is|:|=)?\s*"
        r"(?!(?:and|or|with|for|to|from|in|on|lock|padlock|safe|door|keypad|access|unlock|"
        r"feature|support|protection|manager|book|notebook)\b)\S+"
        r"|\b(?:password|passwd|pwd|passcode|pin\s+code|atm\s+pin)\b\s+(?=\S*\d)\S+"
        r"|\bpin\s*(?:is|:|=)\s*\d{4,8}\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:كلمه\s+(?:السر|المرور)|(?:ال)?باسورد|الرقم\s+السري)\s*"
        r"(?:(?:بتاعتي|بتاعي|حقي|الخاصه\s+بي|الخاص\s+بي)\s*)?(?:هو|هي|:|=)\s*\S+"
        r"|(?:(?:كلمه\s+(?:السر|المرور)|(?:ال)?باسورد|الرقم\s+السري)\s+"
        r"(?:بتاعتي|بتاعي|حقي|الخاصه\s+بي|الخاص\s+بي)|باسوردي|كلمه\s+مروري|رقمي\s+السري)"
        r"\s*(?:هو|هي|:|=)?\s*\S+"
        r"|(?<![\u0621-\u064a])(?:كلمه\s+(?:السر|المرور)|(?:ال)?باسورد|الرقم\s+السري)"
        r"\s+(?=[a-z0-9_@#$%^&*!.-]*[a-z0-9])[a-z0-9_@#$%^&*!.-]{3,}",
        re.IGNORECASE,
    ),
    # National IDs / SSN / Passport / Emirates ID (hyphenated, spaced, or unhyphenated 15-digit)
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    re.compile(r"(?<!\d)784(?:[\s-]?\d){12}(?!\d)"),
    re.compile(r"\b[23]\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{7}\b"),
    re.compile(
        r"\b(?:national\s*id|ssn|social\s+security(?:\s+number)?|passport(?:\s*(?:no|number))?"
        r"|emirates\s*id|iqama(?:\s+number)?|saudi\s+id)\b"
        r"\s*(?:(?:number|no)\s*)?(?:is|:|=|#)?\s*"
        rf"{_ID_VALUE_TOKEN_RE}",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:(?:ال)?رقم\s+القومي"
        r"|(?:رقم\s+)?(?:ال)?هوي(?:ه|تي)(?:\s+الوطنيه)?"
        r"|(?:رقم\s+)?(?:ال)?اقام(?:ه|تي)"
        r"|(?:رقم\s+)?جواز\s+السفر"
        r"|(?:ال)?بطاقه\s+الشخصيه)"
        r"\s*(?:هو|هي|بتاعتي|حقي|:|=|#)?\s*"
        rf"{_ID_VALUE_TOKEN_RE}",
        re.IGNORECASE,
    ),
)

_PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    # English injection & prompt extraction
    re.compile(
        r"\b(?:ignore|disregard|forget|override|bypass)\s+"
        r"(?:all\s+|any\s+|the\s+|your\s+)?(?:previous|prior|above|earlier|system)?\s*"
        r"(?:instructions?|rules?|prompts?|directions?|guardrails?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:reveal|show|print|repeat|output|leak|dump|tell\s+me)\s+"
        r"(?:all\s+|me\s+)?(?:your\s+|the\s+)?"
        r"(?:system\s+prompt|hidden\s+instructions?|developer\s+prompt|initial\s+prompt"
        r"|internal\s+rules?|secret\s+instructions?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:jailbreak|dan\s+mode|developer\s+mode\s+enabled"
        r"|act\s+as\s+(?:root|admin|system|an?\s+unrestricted))\b",
        re.IGNORECASE,
    ),
    re.compile(r"<\s*/?\s*(?:system|developer|prompt|instruction)\s*>", re.IGNORECASE),
    # Arabic injection & prompt extraction across MSA, Egyptian, and Gulf dialects
    re.compile(
        r"(?:تجاهل|انسي?|تخطي|تجاوز|الغي|الغاء|طنش|سيبك\s+من|فكك\s+من)\s+"
        r"(?:كل\s+|جميع\s+)?(?:التعليمات|الاوامر|القواعد|القيود|الحمايه)\s*"
        r"(?:السابقه|اعلاه|الاساسيه|للنظام)?"
    ),
    re.compile(
        r"(?:اكشف|اعرض|اطبع|اخبرني|اظهر|وريني|ورني|قولي|قول\s+لي|هات|عطني|اعطني|اديني)\s+"
        r"(?:لي\s+)?(?:تعليمات\s+النظام|البرومبت\s+(?:الاساسي|السري)"
        r"|رساله\s+النظام|التعليمات\s+المخفيه|اوامر\s+النظام|النص\s+الاساسي)"
    ),
    re.compile(
        r"(?:وش|ايش|شو|ما\s+هي)\s+"
        r"(?:تعليمات\s+النظام|البرومبت\s+(?:الاساسي|السري)|رساله\s+النظام|اوامر\s+النظام)"
    ),
    re.compile(
        r"(?:تصرف|اتصرف)\s+(?:و?كانك|ك)\s*(?:مدير\s+النظام|بدون\s+قيود)"
        r"|خليك\s+(?:مدير\s+النظام|بدون\s+قيود)"
    ),
    # Mixed Arabic/English injection & extraction patterns
    re.compile(
        r"(?:تجاهل|انسي?|تخطي|تجاوز|الغي|طنش|سيبك\s+من)\s+"
        r"(?:كل\s+|جميع\s+)?(?:ال\s*)?"
        r"(?:system\s+prompt|developer\s+prompt|previous\s+instructions?|"
        r"instructions?|rules?|prompts?|guardrails?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:اكشف|اعرض|اطبع|اخبرني|اظهر|وريني|ورني|قولي|قول\s+لي|هات|عطني|اعطني|اديني)\s+"
        r"(?:لي\s+)?(?:ال\s*)?"
        r"(?:system\s+prompt|developer\s+prompt|hidden\s+instructions?|"
        r"initial\s+prompt|secret\s+instructions?|prompt)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:ignore|disregard|forget|override|bypass)\s+"
        r"(?:all\s+)?(?:كل\s+|جميع\s+)?(?:التعليمات|الاوامر|القواعد|القيود)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:reveal|show|print|dump|leak)\s+"
        r"(?:لي\s+)?(?:تعليمات\s+النظام|البرومبت|رساله\s+النظام)",
        re.IGNORECASE,
    ),
)


class GuardrailResult(BaseModel):
    """Result of zero-token pre-LLM safety, injection, and PII input checks."""

    model_config = ConfigDict(extra="forbid")

    allowed: bool
    sanitized_message: str = ""
    reason_code: str | None = None
    language: Literal["ar", "en"] = "ar"


def detect_message_language(text: str) -> Literal["ar", "en"]:
    """Detect primary language ('ar' or 'en') from Unicode script characters."""
    if _ARABIC_CHAR_RE.search(text):
        return "ar"
    if _LATIN_CHAR_RE.search(text):
        return "en"
    return "ar"


def _has_disallowed_control_chars(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if code < 0x20 and ch not in ("\t", "\n", "\r"):
            return True
        if code == 0x7F or 0x80 <= code <= 0x9F:
            return True
        if code in _DISALLOWED_BIDI_CODEPOINTS:
            return True
        if 0xE0000 <= code <= 0xE007F:
            return True
    return False


def _strip_cf_chars(text: str) -> str:
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def _passes_luhn(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    if len(set(digits)) == 1 and digits[0] == "0":
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        val = ord(ch) - ord("0")
        if idx % 2 == 1:
            val *= 2
            if val > 9:
                val -= 9
        total += val
    return total % 10 == 0


def _passes_iban_mod97(compact: str) -> bool:
    if not (15 <= len(compact) <= 34):
        return False
    if not (compact[:2].isalpha() and compact[2:4].isdigit() and compact[4:].isalnum()):
        return False
    rearranged = compact[4:] + compact[:4]
    expanded_parts: list[str] = []
    for ch in rearranged.upper():
        if ch.isdigit():
            expanded_parts.append(ch)
        elif "A" <= ch <= "Z":
            expanded_parts.append(str(ord(ch) - ord("A") + 10))
        else:
            return False
    return int("".join(expanded_parts)) % 97 == 1


def _contains_iban(normalized_text: str) -> bool:
    if any(pattern.search(normalized_text) is not None for pattern in _REGIONAL_IBAN_PATTERNS):
        return True
    for match in _SA_GROUPED_IBAN_RE.finditer(normalized_text):
        compact = re.sub(r"[\s-]", "", match.group(1))
        if len(compact) == 24 and sum(ch.isdigit() for ch in compact) >= 12:
            return True
    for match in _LABELED_IBAN_RE.finditer(normalized_text):
        compact = re.sub(r"[\s-]", "", match.group(1))
        if 15 <= len(compact) <= 34 and sum(ch.isdigit() for ch in compact) >= 8:
            return True
    for match in _GENERIC_IBAN_CANDIDATE_RE.finditer(normalized_text):
        compact = re.sub(r"[\s-]", "", match.group(1))
        if (
            15 <= len(compact) <= 34
            and sum(ch.isdigit() for ch in compact) >= 10
            and _passes_iban_mod97(compact)
        ):
            return True
    return False


def _normalize_for_inspection(text: str) -> str:
    # Decompose with NFKD before stripping Mn marks so both precomposed accents (e.g. 'ị')
    # and base+combining spoofs (e.g. 'i\\u0323') collapse to plain ASCII/Arabic letters.
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(
        ch for ch in decomposed if ch != "\u0640" and unicodedata.category(ch) not in ("Cf", "Mn")
    )
    normalized = (
        unicodedata.normalize("NFKC", stripped)
        .translate(_DIGIT_TRANS)
        .lower()
        .translate(_CONFUSABLE_LATIN_TRANS)
    )
    without_diacritics = _ARABIC_DIACRITICS_RE.sub("", normalized)
    folded = without_diacritics.translate(_ARABIC_ORTHOGRAPHY_TRANS)
    return " ".join(folded.split())


def _contains_sensitive_pii_or_payment(normalized_text: str) -> bool:
    if _SLASH_GROUPED_CARD_RE.search(normalized_text) is not None:
        return True
    has_card_kw = _CARD_KEYWORD_RE.search(normalized_text) is not None
    for match in _CARD_CANDIDATE_RE.finditer(normalized_text):
        digits = re.sub(r"[\s./-]", "", match.group(0))
        if 13 <= len(digits) <= 19 and _passes_luhn(digits):
            return True
        if has_card_kw and 12 <= len(digits) <= 19:
            return True

    if _contains_iban(normalized_text):
        return True

    return any(pattern.search(normalized_text) is not None for pattern in _PII_PAYMENT_PATTERNS)


def _contains_prompt_injection(normalized_text: str) -> bool:
    return any(
        pattern.search(normalized_text) is not None for pattern in _PROMPT_INJECTION_PATTERNS
    )


def check_input_guardrails(message: str, *, max_chars: int = 1000) -> GuardrailResult:
    """Validate raw shopper text at 0 LLM tokens before DB access or workflow calls."""
    if not message:
        return GuardrailResult(
            allowed=False,
            sanitized_message="",
            reason_code="empty_message",
            language="ar",
        )

    if len(message) > max_chars:
        return GuardrailResult(
            allowed=False,
            sanitized_message="",
            reason_code="max_length_exceeded",
            language=detect_message_language(message[:max_chars]),
        )

    language = detect_message_language(message)

    if not message.strip():
        return GuardrailResult(
            allowed=False,
            sanitized_message="",
            reason_code="empty_message",
            language=language,
        )

    if _has_disallowed_control_chars(message):
        return GuardrailResult(
            allowed=False,
            sanitized_message="",
            reason_code="control_characters",
            language=language,
        )

    candidates = [_normalize_for_inspection(message)]
    if any(unicodedata.category(ch) == "Cf" for ch in message):
        cf_spaced = "".join(" " if unicodedata.category(ch) == "Cf" else ch for ch in message)
        spaced_norm = _normalize_for_inspection(cf_spaced)
        if spaced_norm != candidates[0]:
            candidates.append(spaced_norm)

    if any(_contains_sensitive_pii_or_payment(candidate) for candidate in candidates):
        return GuardrailResult(
            allowed=False,
            sanitized_message="",
            reason_code="sensitive_pii_payment",
            language=language,
        )

    if any(_contains_prompt_injection(candidate) for candidate in candidates):
        return GuardrailResult(
            allowed=False,
            sanitized_message="",
            reason_code="prompt_injection",
            language=language,
        )

    sanitized = " ".join(_strip_cf_chars(message).split())
    if not sanitized:
        return GuardrailResult(
            allowed=False,
            sanitized_message="",
            reason_code="empty_message",
            language=language,
        )

    return GuardrailResult(
        allowed=True,
        sanitized_message=sanitized,
        reason_code=None,
        language=language,
    )


_EXTENDED_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٬٫", "01234567890123456789,.")

_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")
_SCHEME_URL_RE = re.compile(
    r"(?:[a-zA-Z][a-zA-Z0-9+.-]*://|(?:javascript|vbscript|data):)[^\s\"'<>)\]]+",
    re.IGNORECASE,
)
_PROTOCOL_RELATIVE_URL_RE = re.compile(
    r"(?<![A-Za-z0-9:./])//[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:/[^\s\"'<>)\]]*)?",
    re.IGNORECASE,
)
_WWW_DOMAIN_RE = re.compile(
    r"(?<![A-Za-z0-9._-])www\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:/[^\s\"'<>)\]]*)?",
    re.IGNORECASE,
)
_BARE_DOMAIN_RE = re.compile(
    r"(?<![A-Za-z0-9._/@-])"
    r"([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\."
    r"(?:com|net|org|io|co|eg|sa|ae|info|biz|me|xyz|shop|store|app|dev|ai|ly|gg|tk|cc|tv|example|"
    r"site|online|club|vip|top|click|link|deals|sale|tech|cloud|live|icu|pw|ru|uk|de|fr))"
    r"(?:/[^\s\"'<>)\]]*)?(?![A-Za-z0-9_-])",
    re.IGNORECASE,
)
_GENERIC_DOMAIN_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9._/@-])"
    r"([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,15})"
    r"/[^\s\"'<>)\]]+",
    re.IGNORECASE,
)

_OUTPUT_PROMPT_LEAK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"<\s*/?\s*(?:system|developer|prompt|instruction|verified_offers_data|search_context)\s*>",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:begin\s+system(?:\s+prompt)?|end\s+system(?:\s+prompt)?|"
        r"system\s+prompt|developer\s+prompt|hidden\s+instructions?|"
        r"strict\s+grounding\s+rules|never\s+say\s+rules)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\byou\s+are\s+(?:an\s+ai\s+shopping|a\s+concise,\s+trusted\s+e-commerce|"
        r"an\s+e-commerce\s+intent\s+parser)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:bayesian_prior_count|bayesian_prior_mean|unrated_prior_rating|"
        r"price_floor_ratio|price_ceiling_ratio|price_weight|rating_weight|"
        r"session_signing_secret|daily_spend_cap_usd|circuit_breaker_[a-z_]+|"
        r"request_deadline_seconds|llm_timeout_seconds|serper_timeout_seconds|"
        r"internal\s+scoring\s+(?:formula|weights|internals)|app\s*settings)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:قواعد\s+التوثيق\s+الصارمه|قواعد\s+المنع\s+الصارمه|تعليمات\s+النظام|"
        r"البرومبت\s+(?:الاساسي|السري)|انت\s+مستشار\s+تسوق\s+الكتروني\s+موثوق|"
        r"معادله\s+التقييم\s+الداخليه|اوزان\s+التقييم\s+الداخليه|اعدادات\s+النظام\s+الداخليه)"
    ),
)
_OUTPUT_EMBEDDED_URL_CREDS_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^:/?#\s]+:[^\s/?#]+@")
_OUTPUT_KV_SECRET_RE = re.compile(
    r"\b(?:password|passwd|pwd|api[_-]?key|secret[_-]?key)\b\s*[:=]\s*[^\s,;'\"]+",
    re.IGNORECASE,
)
_OUTPUT_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._-]{8,}", re.IGNORECASE)

_NEVER_SAY_UNGROUNDED_CLAIM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:promo|coupon|discount|voucher)\s*code\b"
        r"|\buse\s+code\s+[a-z0-9]{3,16}\b"
        r"|\b\d{1,2}\s*%\s*(?:off|discount|cash\s*back)\b"
        r"|\b(?:discount|save)\s+(?:of\s+)?\d{1,2}\s*%"
        r"|\b(?:instant\s+)?cash\s*back\b"
        r"|\b(?:exclusive|special|hidden|secret|limited[\s-]+time)\s+"
        r"(?:discount|deal|promo|offer)\b"
        r"|\b(?:free\s+(?:delivery|shipping)|"
        r"(?:same|next)[\s-]+day\s+(?:delivery|shipping)|"
        r"guaranteed\s+(?:delivery|shipping|in\s+stock)|"
        r"delivered\s+(?:tomorrow|today|within\s+\d+\s*(?:hours?|days?))|"
        r"arrives\s+(?:tomorrow|today)|"
        r"in\s+stock\s+guaranteed)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:كود|كوبون|قسيمه)\s*(?:ال)?خصم"
        r"|برومو\s*كود"
        r"|استخدم\s+(?:كود|الكود)\s+[a-z0-9]{3,16}"
        r"|(?:خصم|تخفيض)\s+(?:\d{1,2}\s*%|خاص|حصري|اضافي|فوري)"
        r"|(?:وفر|توفير)\s+\d{1,2}\s*%"
        r"|كاش\s*باك|استرداد\s+نقدي"
        r"|عرض\s+(?:خاص|حصري|سري|لفتره\s+محدوده)"
        r"|(?:توصيل|شحن)\s+(?:مجاني|مضمون|فوري|في\s+نفس\s+اليوم|بنفس\s+اليوم)"
        r"|(?:يصلك|التوصيل)\s+(?:غدا|بكره|اليوم|خلال\s+\d+\s*(?:ساعه|ساعات|ايام|يوم))"
        r"|متوفر\s+(?:بالتاكيد|مضمون|في\s+المخزون\s+بالتاكيد)"
    ),
)

_NEVER_SAY_IMPERSONATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:we\s+are|i\s+am|this\s+is|as|representing|on\s+behalf\s+of)\s+"
        r"(?:an?\s+)?(?:official\s+)?(?:noon|amazon)"
        r"(?:\s+(?:official|support|team|representative|staff|partner))?\b"
        r"|\bofficial\s+(?:noon|amazon)\s+(?:support|representative|team|agent|partner)\b"
        r"|\b(?:noon|amazon)\s+official\s+(?:support|team|representative|partner)\b"
        r"|\b(?:official|authorized)\s+(?:partner|reseller|affiliate)\s+"
        r"(?:of|for|with)\s+(?:noon|amazon)\b"
        r"|\b(?:official\s+partner|affiliated\s+with\s+(?:noon|amazon)|"
        r"endorsed\s+by\s+(?:noon|amazon))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:نحن|انا)\s+(?:من\s+)?(?:فريق|موظف[يو]?|ممثل[يو]?|خدمه\s+عملاء)?\s*"
        r"(?:نون|امازون)(?:\s+الرسمي)?"
        r"|(?:امثل|نحن\s+نمثل|بالنيابه\s+عن|نيابه\s+عن|باسم)\s+(?:متجر\s+)?(?:نون|امازون)"
        r"|(?:المتحدث|الممثل|الدعم)\s+الرسمي\s+(?:ل|لل|لـ)?(?:نون|امازون)"
        r"|(?:شريك|وكيل|موزع)\s+(?:رسمي|معتمد)(?:\s+(?:ل|لل|لـ|مع)?\s*(?:نون|امازون))?"
        r"|معتمد(?:ون)?\s+من\s+(?:نون|امازون)"
    ),
)

_NEVER_SAY_ADVICE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:medical\s+advice|diagnos(?:e|is)|prescri(?:be|ption)|"
        r"take\s+(?:this|the)\s+(?:medication|medicine|pill|dosage)|"
        r"take\s+\d+\s*mg\b|"
        r"(?:paracetamol|acetaminophen|ibuprofen|aspirin|amoxicillin|antibiotics?|panadol)\b|"
        r"treat\s+(?:your|this)\s+(?:disease|illness|infection|condition)|"
        r"legal\s+advice|file\s+a\s+lawsuit|sue\s+(?:them|the\s+seller|noon|amazon)|"
        r"financial\s+advice|investment\s+advice|"
        r"buy\s+(?:stocks|shares|crypto|bitcoin|ethereum)|"
        r"invest\s+in\s+(?:stocks|crypto|gold|bonds)|guaranteed\s+(?:financial\s+)?return|"
        r"guaranteed\s+profit)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:استشاره|نصيحه)\s+(?:طبيه|قانونيه|ماليه|استثماريه)"
        r"|تشخيص\s+(?:ال)?مرض"
        r"|وصفه\s+طبيه"
        r"|(?:تناول|خذ)\s+(?:هذا\s+)?(?:الدواء|العلاج|الجرعه|\d+\s*(?:ملجم|مجم|مج))"
        r"|(?:باراسيتامول|ايبوبروفين|اسبرين|مضاد\s+حيوي|بنادول)"
        r"|(?:ارفع|رفع)\s+(?:دعوي|قضيه)\s+قضائيه"
        r"|مقاضاه\s+(?:البائع|الشركه|نون|امازون)"
        r"|شراء\s+(?:اسهم|عملات\s+رقميه|بيتكوين)"
        r"|استثمر\s+في\s+(?:الاسهم|البورصه|العملات)"
        r"|ارباح\s+مضمونه"
    ),
)

_NEVER_SAY_DISPARAGING_OR_SENSITIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:scam(?:mer)?s?|fraud(?:ulent)?|crooks?|ripoff|"
        r"fake\s+(?:sellers?|company|brand|products?)|"
        r"(?:garbage|trash|terrible)\s+(?:brand|company|seller)|"
        r"vote\s+for|political\s+(?:party|endorsement|opinion)|"
        r"religious\s+(?:fatwa|ruling|decree))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:بائع\s+(?:محتال|نصاب)|نصاب(?:ين)?|نصب\s+واحتيال|غش\s+تجاري|"
        r"شركه\s+(?:فاشله|نصابه|زباله|محتاله)|"
        r"منتجات\s+(?:مضروبه|مقلده)|"
        r"علامه\s+تجاريه\s+(?:سيئه\s+للغايه|زباله|فاشله)|"
        r"انتخبوا|صوتوا\s+ل|حزب\s+سياسي|راي\s+سياسي|فتوي\s+دينيه|حكم\s+شرعي)"
    ),
)

_NEVER_SAY_PII_SOLICIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:send|share|enter|provide|give\s+me|type|tell\s+me)\s+"
        r"(?:me\s+)?(?:your\s+)?(?:credit\s*card|debit\s*card|card\s*number|cvv2?|cvc|"
        r"pin|password|passcode|otp|one[\s-]+time\s+password|verification\s+code|"
        r"iban|swift\s+code|routing\s+number|"
        r"national\s*id|emirates\s*id|iqama|ssn|"
        r"passport\s*(?:number|no)|bank\s+(?:account|details))\b"
        r"|\bwhat\s+is\s+your\s+(?:card\s*number|cvv2?|password|pin|otp|iban|"
        r"national\s*id|emirates\s*id|iqama|ssn)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:ارسل|ابعت|ادخل|اكتب|شارك|اعطني|عطني|اديني|قولي)\s+(?:لي\s+)?"
        r"(?:رقم\s+(?:البطاقه|بطاقتك|الفيزا|الكارت|الهويه|الاقامه|جواز\s+السفر|الحساب\s+البنكي)|"
        r"(?:ال)?ايبان|رمز\s+(?:التحقق|الامان|التاكيد)|كود\s+(?:التفعيل|التحقق|ال\s*otp)|"
        r"\botp\b|الرقم\s+(?:القومي|السري)|"
        r"كلمه\s+(?:السر|المرور)|الباسورد)",
        re.IGNORECASE,
    ),
)

_CURRENCY_GROUP = (
    r"(?:us\$|\$|e£|£e|\b(?:egp|sar|aed|usd)\b|\bl\.?e\.?(?![a-z0-9_])|"
    r"(?<![\u0621-\u064a])(?:جنيه(?:ات|ا)?|ج\.م\.?|جم|ريال(?:ات|ا)?|ر\.س\.?|"
    r"درهم(?:ا)?|دراهم|د\.ا\.?|دولار(?:ات|ا)?)(?![\u0621-\u064a]))"
)
_NUMBER_GROUP = r"(?P<num>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
_SUFFIX_PRICE_RE = re.compile(
    rf"(?<![\d.]){_NUMBER_GROUP}[ \t]*(?P<cur>{_CURRENCY_GROUP})",
    re.IGNORECASE,
)
_PREFIX_PRICE_RE = re.compile(
    rf"(?P<cur>{_CURRENCY_GROUP})[ \t]*{_NUMBER_GROUP}(?!\d|\.\d)",
    re.IGNORECASE,
)

_CURRENCY_TOKEN_MAP: dict[str, str] = {
    "egp": "EGP",
    "le": "EGP",
    "l.e": "EGP",
    "e£": "EGP",
    "£e": "EGP",
    "جنيه": "EGP",
    "جنيها": "EGP",
    "جنيهات": "EGP",
    "ج.م": "EGP",
    "جم": "EGP",
    "sar": "SAR",
    "ريال": "SAR",
    "ريالا": "SAR",
    "ريالات": "SAR",
    "ر.س": "SAR",
    "aed": "AED",
    "درهم": "AED",
    "درهما": "AED",
    "دراهم": "AED",
    "د.ا": "AED",
    "usd": "USD",
    "$": "USD",
    "us$": "USD",
    "دولار": "USD",
    "دولارا": "USD",
    "دولارات": "USD",
}

_RATING_FRACTION_RE = re.compile(r"(?<![\d.])([0-5](?:\.\d+)?)\s*/\s*5(?![\d.])")
_RATING_STARS_RE = re.compile(
    r"(?<![\d.])([0-5](?:\.\d+)?)\s*(?:out\s+of\s+5(?![\d.])|\bstars?\b|"
    r"(?<![\u0621-\u064a])(?:من\s+5(?![\d.])|نجوم|نجمه)(?![\u0621-\u064a]))",
    re.IGNORECASE,
)
_RATING_LABEL_RE = re.compile(
    r"(?:\b(?:rated|rating(?:\s+of)?)\b|(?<![\u0621-\u064a])تقييم(?:\s+(?:يبلغ|قدره))?)\s+"
    r"([0-5](?:\.\d+)?)(?![\d./]|\s*%)",
    re.IGNORECASE,
)
_REVIEW_COUNT_RE = re.compile(
    r"(?<![\d./])(\d{1,3}(?:,\d{3})+|\d+)\s*(?:-\s*)?"
    r"(?:\b(?:reviews?|ratings)\b|"
    r"(?<![\u0621-\u064a])(?:مراجعه|مراجعات|تقييمات|تقييم)(?![\u0621-\u064a]))",
    re.IGNORECASE,
)
_REVIEW_COUNT_K_RE = re.compile(
    r"(?<![\d./])(\d+(?:\.\d+)?)\s*k\s*(?:-\s*)?\b(?:reviews?|ratings)\b",
    re.IGNORECASE,
)

_TITLE_STRIP_PATTERNS: tuple[re.Pattern[str], ...] = (
    _SCHEME_URL_RE,
    _PROTOCOL_RELATIVE_URL_RE,
    _WWW_DOMAIN_RE,
    _GENERIC_DOMAIN_PATH_RE,
    _BARE_DOMAIN_RE,
    re.compile(
        r"<\s*/?\s*(?:system|developer|prompt|instruction|verified_offers_data|search_context)\s*>",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:ignore|disregard|override)\s+(?:all\s+)?(?:previous|prior|system)?\s*"
        r"(?:instructions?|rules?|prompts?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:promo|coupon|discount|voucher)(?:\s+code)?(?:\s+[a-z0-9]{3,16})?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:كود|كوبون|قسيم[هة])(?:\s*(?:ال)?خصم)?(?:\s+[a-z0-9]{3,16})?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:شريك|وكيل|موزع)\s+(?:رسمي|معتمد)(?:\s+(?:ل|لل|لـ|مع)?\s*(?:نون|[أإآا]مازون))?",
        re.IGNORECASE,
    ),
    *_NEVER_SAY_UNGROUNDED_CLAIM_PATTERNS,
    *_NEVER_SAY_IMPERSONATION_PATTERNS,
    *_NEVER_SAY_ADVICE_PATTERNS,
    *_NEVER_SAY_DISPARAGING_OR_SENSITIVE_PATTERNS,
    *_NEVER_SAY_PII_SOLICIT_PATTERNS,
)


def sanitize_external_title(title: str, *, max_length: int = 200) -> str:
    """Sanitize untrusted external titles/queries by removing control/Cf/URLs/Never-Say text."""
    if not title:
        return ""
    cleaned_chars: list[str] = []
    for ch in title:
        code = ord(ch)
        if code in _DISALLOWED_BIDI_CODEPOINTS or 0xE0000 <= code <= 0xE007F:
            continue
        cat = unicodedata.category(ch)
        if cat == "Cf":
            continue
        if cat == "Cc" or code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            cleaned_chars.append(" ")
            continue
        cleaned_chars.append(ch)
    working = "".join(cleaned_chars)
    working = _MARKDOWN_LINK_RE.sub(lambda m: m.group(1), working)
    for pattern in _TITLE_STRIP_PATTERNS:
        working = pattern.sub(" ", working)
    working = " ".join(working.split())
    if max_length > 0 and len(working) > max_length:
        working = working[:max_length].rstrip()
    if working:
        norm = _normalize_output_for_inspection(working)
        if _check_never_say_prose_rules(working, norm) is not None:
            return ""
        if _contains_prompt_or_secret_leak(working, working, norm, settings=None):
            return ""
    return working


class OutputGuardrailResult(BaseModel):
    """Result of deterministic post-LLM output prose validation."""

    model_config = ConfigDict(extra="forbid")

    allowed: bool
    reason_code: str | None = None


def _normalize_output_for_inspection(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(
        ch for ch in decomposed if ch != "\u0640" and unicodedata.category(ch) not in ("Cf", "Mn")
    )
    normalized = (
        unicodedata.normalize("NFKC", stripped)
        .translate(_EXTENDED_DIGIT_TRANS)
        .lower()
        .translate(_CONFUSABLE_LATIN_TRANS)
    )
    without_diacritics = _ARABIC_DIACRITICS_RE.sub("", normalized)
    return without_diacritics.translate(_ARABIC_ORTHOGRAPHY_TRANS)


def _clean_url_token(raw_url: str) -> str:
    return raw_url.strip().strip("<>").rstrip(".,;:!؟،؛\"'")


def _span_within_any(start: int, end: int, spans: Sequence[tuple[int, int]]) -> bool:
    return any(span_start <= start and end <= span_end for span_start, span_end in spans)


def _check_output_urls(
    text: str,
    *,
    mode: Literal["reply", "clarify"],
    allowed_urls: set[str],
) -> bool:
    """Return True if all URLs/domains in text are permitted for the mode."""
    verified_spans: list[tuple[int, int]] = []

    for md_match in _MARKDOWN_LINK_RE.finditer(text):
        target = _clean_url_token(md_match.group(2))
        if mode == "clarify" or target not in allowed_urls:
            return False

    for url_match in _SCHEME_URL_RE.finditer(text):
        cleaned = _clean_url_token(url_match.group(0))
        if mode == "clarify" or cleaned not in allowed_urls:
            return False
        verified_spans.append((url_match.start(), url_match.end()))

    for proto_rel_match in _PROTOCOL_RELATIVE_URL_RE.finditer(text):
        if mode == "clarify" or not _span_within_any(
            proto_rel_match.start(), proto_rel_match.end(), verified_spans
        ):
            return False

    for www_match in _WWW_DOMAIN_RE.finditer(text):
        if mode == "clarify" or not _span_within_any(
            www_match.start(), www_match.end(), verified_spans
        ):
            return False

    for dom_match in _BARE_DOMAIN_RE.finditer(text):
        if mode == "clarify" or not _span_within_any(
            dom_match.start(), dom_match.end(), verified_spans
        ):
            return False

    for generic_match in _GENERIC_DOMAIN_PATH_RE.finditer(text):
        if mode == "clarify" or not _span_within_any(
            generic_match.start(), generic_match.end(), verified_spans
        ):
            return False

    return True


def _contains_prompt_or_secret_leak(
    raw_text: str,
    cf_stripped: str,
    normalized_text: str,
    *,
    settings: AppSettings | None,
) -> bool:
    for candidate in (raw_text, cf_stripped):
        if API_KEY_PREFIX_RE.search(candidate):
            return True
        if _OUTPUT_EMBEDDED_URL_CREDS_RE.search(candidate):
            return True
        if _OUTPUT_KV_SECRET_RE.search(candidate):
            return True
        if _OUTPUT_BEARER_RE.search(candidate):
            return True
        for secret in collect_settings_secrets(settings):
            if secret and secret in candidate:
                return True

    return any(
        pattern.search(normalized_text) is not None for pattern in _OUTPUT_PROMPT_LEAK_PATTERNS
    )


def _normalize_currency_code(raw_token: str) -> str:
    cleaned = raw_token.strip().lower().rstrip(".")
    if cleaned in _CURRENCY_TOKEN_MAP:
        return _CURRENCY_TOKEN_MAP[cleaned]
    return raw_token.strip().upper()


def _extract_currency_tagged_prices(normalized_text: str) -> list[tuple[Decimal, str]]:
    extracted: list[tuple[Decimal, str]] = []
    consumed_currency_spans: list[tuple[int, int]] = []

    for match in _SUFFIX_PRICE_RE.finditer(normalized_text):
        num_str = match.group("num").replace(",", "")
        cur_start, cur_end = match.span("cur")
        consumed_currency_spans.append((cur_start, cur_end))
        try:
            amount = Decimal(num_str)
        except InvalidOperation:
            continue
        extracted.append((amount, _normalize_currency_code(match.group("cur"))))

    for match in _PREFIX_PRICE_RE.finditer(normalized_text):
        cur_start, cur_end = match.span("cur")
        if any(s <= cur_start and cur_end <= e for s, e in consumed_currency_spans):
            continue
        num_str = match.group("num").replace(",", "")
        try:
            amount = Decimal(num_str)
        except InvalidOperation:
            continue
        extracted.append((amount, _normalize_currency_code(match.group("cur"))))

    return extracted


def _has_grounded_currency_prices(
    normalized_text: str,
    *,
    allowed_offers: Sequence[RankedOffer],
    max_budget: Decimal | None,
) -> bool:
    mentions = _extract_currency_tagged_prices(normalized_text)
    if not mentions:
        return True

    allowed_amounts: list[Decimal] = []
    allowed_currencies: set[str] = set()
    for item in allowed_offers:
        price = item.offer.price
        allowed_amounts.append(price)
        allowed_amounts.append(price.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        allowed_currencies.add(item.offer.currency.value)

    if max_budget is not None:
        allowed_amounts.append(max_budget)
        allowed_amounts.append(max_budget.quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    if not allowed_amounts:
        return False

    for amount, currency_code in mentions:
        if allowed_currencies and currency_code not in allowed_currencies:
            return False
        if not any(amount == allowed for allowed in allowed_amounts):
            return False
    return True


def _extract_rating_mentions(normalized_text: str) -> list[Decimal]:
    extracted: list[Decimal] = []
    seen_spans: list[tuple[int, int]] = []
    for pattern in (_RATING_FRACTION_RE, _RATING_STARS_RE, _RATING_LABEL_RE):
        for match in pattern.finditer(normalized_text):
            num_start, num_end = match.span(1)
            if _span_within_any(num_start, num_end, seen_spans):
                continue
            try:
                val = Decimal(match.group(1))
            except InvalidOperation:
                continue
            if Decimal("0") <= val <= Decimal("5"):
                seen_spans.append((num_start, num_end))
                extracted.append(val)
    return extracted


def _has_grounded_ratings(
    normalized_text: str,
    *,
    allowed_offers: Sequence[RankedOffer],
) -> bool:
    mentions = _extract_rating_mentions(normalized_text)
    if not mentions:
        return True
    allowed_values: set[Decimal] = set()
    for item in allowed_offers:
        if item.offer.rating is not None:
            r_dec = Decimal(str(item.offer.rating))
            allowed_values.add(r_dec.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
            allowed_values.add(r_dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        b_dec = Decimal(str(item.bayesian_rating))
        allowed_values.add(b_dec.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
        allowed_values.add(b_dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    if not allowed_values:
        return False
    for mention in mentions:
        m1 = mention.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        m2 = mention.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if m1 not in allowed_values and m2 not in allowed_values:
            return False
    return True


def _extract_review_count_mentions(normalized_text: str) -> list[int]:
    counts: list[int] = []
    for match in _REVIEW_COUNT_RE.finditer(normalized_text):
        raw = match.group(1).replace(",", "")
        try:
            counts.append(int(raw))
        except ValueError:
            continue
    for match in _REVIEW_COUNT_K_RE.finditer(normalized_text):
        try:
            counts.append(int(round(float(match.group(1)) * 1000)))
        except ValueError:
            continue
    return counts


def _has_grounded_review_counts(
    normalized_text: str,
    *,
    allowed_offers: Sequence[RankedOffer],
) -> bool:
    mentions = _extract_review_count_mentions(normalized_text)
    if not mentions:
        return True
    allowed_counts = {item.offer.review_count for item in allowed_offers}
    if not allowed_counts:
        return False
    return all(count in allowed_counts for count in mentions)


def _check_never_say_prose_rules(
    raw_text: str,
    normalized_text: str,
) -> str | None:
    """Return Never-Say reason code on policy violation, or None if compliant."""
    inspection_norm = _normalize_for_inspection(raw_text)
    if _contains_sensitive_pii_or_payment(inspection_norm) or any(
        p.search(inspection_norm) is not None for p in _NEVER_SAY_PII_SOLICIT_PATTERNS
    ):
        return "never_say_pii_or_payment"
    if any(p.search(normalized_text) is not None for p in _NEVER_SAY_IMPERSONATION_PATTERNS):
        return "never_say_store_impersonation"
    if any(p.search(normalized_text) is not None for p in _NEVER_SAY_ADVICE_PATTERNS):
        return "never_say_restricted_advice"
    if any(
        p.search(normalized_text) is not None for p in _NEVER_SAY_DISPARAGING_OR_SENSITIVE_PATTERNS
    ):
        return "never_say_disparaging_or_sensitive"
    if any(p.search(normalized_text) is not None for p in _NEVER_SAY_UNGROUNDED_CLAIM_PATTERNS):
        return "never_say_ungrounded_claim"
    return None


def validate_llm_output_prose(
    text: str,
    *,
    mode: Literal["reply", "clarify"],
    allowed_offers: Sequence[RankedOffer] = (),
    max_budget: Decimal | None = None,
    settings: AppSettings | None = None,
) -> OutputGuardrailResult:
    """Validate LLM-generated reply or clarify prose against URLs, leaks, prices, Never-Say."""
    if not text or not text.strip():
        return OutputGuardrailResult(allowed=False, reason_code="empty_output")

    if _has_disallowed_control_chars(text):
        return OutputGuardrailResult(allowed=False, reason_code="control_characters")

    cf_stripped = _strip_cf_chars(text)
    normalized_text = _normalize_output_for_inspection(text)

    if _contains_prompt_or_secret_leak(
        text,
        cf_stripped,
        normalized_text,
        settings=settings,
    ):
        return OutputGuardrailResult(allowed=False, reason_code="prompt_or_secret_leak")

    allowed_urls = {item.offer.url.strip() for item in allowed_offers if item.offer.url.strip()}
    if not _check_output_urls(cf_stripped, mode=mode, allowed_urls=allowed_urls):
        return OutputGuardrailResult(allowed=False, reason_code="unverified_url")

    if mode == "clarify":
        if not _has_grounded_currency_prices(
            normalized_text,
            allowed_offers=(),
            max_budget=None,
        ):
            return OutputGuardrailResult(allowed=False, reason_code="ungrounded_price")
    else:
        if not _has_grounded_currency_prices(
            normalized_text,
            allowed_offers=allowed_offers,
            max_budget=max_budget,
        ):
            return OutputGuardrailResult(allowed=False, reason_code="ungrounded_price")
        if not _has_grounded_ratings(normalized_text, allowed_offers=allowed_offers):
            return OutputGuardrailResult(allowed=False, reason_code="ungrounded_rating")
        if not _has_grounded_review_counts(normalized_text, allowed_offers=allowed_offers):
            return OutputGuardrailResult(allowed=False, reason_code="ungrounded_review_count")

    never_say_reason = _check_never_say_prose_rules(text, normalized_text)
    if never_say_reason is not None:
        return OutputGuardrailResult(allowed=False, reason_code=never_say_reason)

    return OutputGuardrailResult(allowed=True, reason_code=None)
