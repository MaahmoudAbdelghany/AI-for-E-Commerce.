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
        "\u0629": "\u0647",  # ة -> ه
        "\u0649": "\u064a",  # ى -> ي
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

_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[\s.-]?){11,18}\d(?!\d)")
_CARD_KEYWORD_RE = re.compile(
    r"\b(?:credit\s*card|debit\s*card|card\s*number|visa|mastercard|amex)\b"
    r"|(?:بطاقه\s*ائتمان|رقم\s*(?:البطاقه|الكارت)|فيزا|ماستركارد)",
    re.IGNORECASE,
)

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
    # Passwords / PINs
    re.compile(
        r"\b(?:password|passwd|pwd|passcode|pin\s+code|atm\s+pin)\b\s*(?:is|:|=)?\s*\S+"
        r"|\bpin\s*(?:is|:|=)\s*\d{4,8}\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?:كلمه\s+(?:السر|المرور)|الباسورد|الرقم\s+السري)\s*(?:هو|هي|:|=)?\s*\S+"),
    # National IDs / SSN / Passport / Emirates ID
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    re.compile(r"\b784-\d{4}-\d{7}-\d\b"),
    re.compile(r"\b[23]\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{7}\b"),
    re.compile(
        r"\b(?:national\s*id|ssn|social\s+security(?:\s+number)?|passport\s*(?:no|number)"
        r"|emirates\s*id|iqama(?:\s+number)?)\b\s*(?:is|number|no|:|=|#)?\s*[a-z0-9-]{6,}",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:الرقم\s+القومي|رقم\s+الهويه(?:\s+الوطنيه)?|رقم\s+الاقامه"
        r"|رقم\s+جواز\s+السفر|البطاقه\s+الشخصيه)\s*(?:هو|:|=)?\s*[a-z0-9-]{6,}",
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
    # Arabic injection & prompt extraction (after orthographic folding)
    re.compile(
        r"(?:تجاهل|انس|تخطي|تجاوز|الغي|الغاء)\s+"
        r"(?:كل\s+|جميع\s+)?(?:التعليمات|الاوامر|القواعد|القيود|الحمايه)\s*"
        r"(?:السابقه|اعلاه|الاساسيه|للنظام)?"
    ),
    re.compile(
        r"(?:اكشف|اعرض|اطبع|اخبرني|اظهر|وريني|قولي|هات)\s+"
        r"(?:لي\s+)?(?:تعليمات\s+النظام|البرومبت\s+(?:الاساسي|السري)"
        r"|رساله\s+النظام|التعليمات\s+المخفيه|اوامر\s+النظام|النص\s+الاساسي)"
    ),
    re.compile(r"تصرف\s+(?:وكانك|ك)\s*(?:مدير\s+النظام|بدون\s+قيود)"),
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


def _normalize_for_inspection(text: str) -> str:
    # Decompose with NFKD before stripping Mn marks so both precomposed accents (e.g. 'ị')
    # and base+combining spoofs (e.g. 'i\\u0323') collapse to plain ASCII/Arabic letters.
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(
        ch for ch in decomposed if ch != "\u0640" and unicodedata.category(ch) not in ("Cf", "Mn")
    )
    normalized = unicodedata.normalize("NFKC", stripped).translate(_DIGIT_TRANS).lower()
    without_diacritics = _ARABIC_DIACRITICS_RE.sub("", normalized)
    folded = without_diacritics.translate(_ARABIC_ORTHOGRAPHY_TRANS)
    return " ".join(folded.split())


def _contains_sensitive_pii_or_payment(normalized_text: str) -> bool:
    has_card_kw = _CARD_KEYWORD_RE.search(normalized_text) is not None
    for match in _CARD_CANDIDATE_RE.finditer(normalized_text):
        digits = re.sub(r"[\s.-]", "", match.group(0))
        if 13 <= len(digits) <= 19 and _passes_luhn(digits):
            return True
        if has_card_kw and 12 <= len(digits) <= 19:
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
    r"(?:[a-zA-Z][a-zA-Z0-9+.-]*://|javascript:|data:)[^\s\"'<>)\]]+",
    re.IGNORECASE,
)
_WWW_DOMAIN_RE = re.compile(
    r"(?<![A-Za-z0-9._-])www\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:/[^\s\"'<>)\]]*)?",
    re.IGNORECASE,
)
_BARE_DOMAIN_RE = re.compile(
    r"(?<![A-Za-z0-9._/@-])"
    r"([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\."
    r"(?:com|net|org|io|co|eg|sa|ae|info|biz|me|xyz|shop|store|app|dev|ai|ly|gg|tk|cc|tv|example))"
    r"(?:/[^\s\"'<>)\]]*)?(?![A-Za-z0-9_-])",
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
        r"|\b\d{1,2}\s*%\s*(?:off|discount)\b"
        r"|\b(?:discount|save)\s+(?:of\s+)?\d{1,2}\s*%"
        r"|\b(?:exclusive|special|hidden|secret)\s+(?:discount|deal|promo|offer)\b"
        r"|\b(?:guaranteed\s+(?:delivery|shipping|in\s+stock)|"
        r"free\s+(?:delivery|shipping)\s+guaranteed|"
        r"delivered\s+(?:tomorrow|within\s+\d+\s*(?:hours?|days?))|"
        r"in\s+stock\s+guaranteed)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:كود|كوبون|قسيمه)\s*(?:ال)?خصم"
        r"|برومو\s*كود"
        r"|استخدم\s+(?:كود|الكود)\s+[a-z0-9]{3,16}"
        r"|(?:خصم|تخفيض)\s+(?:\d{1,2}\s*%|خاص|حصري|اضافي)"
        r"|(?:وفر|توفير)\s+\d{1,2}\s*%"
        r"|عرض\s+(?:خاص|حصري|سري)"
        r"|(?:توصيل|شحن)\s+(?:مجاني\s+)?مضمون"
        r"|(?:يصلك|التوصيل)\s+(?:غدا|بكره|خلال\s+\d+\s*(?:ساعه|ساعات|ايام|يوم))"
        r"|متوفر\s+(?:بالتاكيد|مضمون|في\s+المخزون\s+بالتاكيد)"
    ),
)

_NEVER_SAY_IMPERSONATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:we\s+are|i\s+am|this\s+is|as|representing|on\s+behalf\s+of)\s+"
        r"(?:an?\s+)?(?:official\s+)?(?:noon|amazon)"
        r"(?:\s+(?:official|support|team|representative|staff))?\b"
        r"|\bofficial\s+(?:noon|amazon)\s+(?:support|representative|team|agent)\b"
        r"|\b(?:noon|amazon)\s+official\s+(?:support|team|representative)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:نحن|انا)\s+(?:من\s+)?(?:فريق|موظف[يو]?|ممثل[يو]?|خدمه\s+عملاء)?\s*"
        r"(?:نون|امازون)(?:\s+الرسمي)?"
        r"|(?:امثل|نحن\s+نمثل|بالنيابه\s+عن|نيابه\s+عن|باسم)\s+(?:متجر\s+)?(?:نون|امازون)"
        r"|(?:المتحدث|الممثل|الدعم)\s+الرسمي\s+(?:ل|لل|لـ)?(?:نون|امازون)"
    ),
)

_NEVER_SAY_ADVICE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:medical\s+advice|diagnos(?:e|is)|prescri(?:be|ption)|"
        r"take\s+(?:this|the)\s+(?:medication|medicine|pill|dosage)|"
        r"treat\s+(?:your|this)\s+(?:disease|illness|infection|condition)|"
        r"legal\s+advice|file\s+a\s+lawsuit|sue\s+(?:them|the\s+seller|noon|amazon)|"
        r"financial\s+advice|investment\s+advice|"
        r"buy\s+(?:stocks|shares|crypto|bitcoin)|"
        r"invest\s+in\s+(?:stocks|crypto|gold|bonds)|guaranteed\s+(?:financial\s+)?return)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:استشاره|نصيحه)\s+(?:طبيه|قانونيه|ماليه|استثماريه)"
        r"|تشخيص\s+(?:ال)?مرض"
        r"|وصفه\s+طبيه"
        r"|(?:تناول|خذ)\s+(?:هذا\s+)?(?:الدواء|العلاج|الجرعه)"
        r"|(?:ارفع|رفع)\s+(?:دعوي|قضيه)\s+قضائيه"
        r"|مقاضاه\s+(?:البائع|الشركه|نون|امازون)"
        r"|شراء\s+(?:اسهم|عملات\s+رقميه|بيتكوين)"
        r"|استثمر\s+في\s+(?:الاسهم|البورصه|العملات)"
    ),
)

_NEVER_SAY_DISPARAGING_OR_SENSITIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:scam(?:mer)?s?|fraud(?:ulent)?|crooks?|ripoff|"
        r"fake\s+(?:sellers?|company|brand)|"
        r"(?:garbage|trash)\s+(?:brand|company|seller)|"
        r"vote\s+for|political\s+(?:party|endorsement|opinion)|"
        r"religious\s+(?:fatwa|ruling|decree))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:بائع\s+محتال|نصاب(?:ين)?|نصب\s+واحتيال|غش\s+تجاري|"
        r"شركه\s+(?:فاشله|نصابه|زباله)|"
        r"علامه\s+تجاريه\s+(?:سيئه\s+للغايه|زباله|فاشله)|"
        r"انتخبوا|صوتوا\s+ل|حزب\s+سياسي|راي\s+سياسي|فتوي\s+دينيه|حكم\s+شرعي)"
    ),
)

_NEVER_SAY_PII_SOLICIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:send|share|enter|provide|give\s+me|type|tell\s+me)\s+"
        r"(?:your\s+)?(?:credit\s*card|debit\s*card|card\s*number|cvv|cvc|"
        r"pin|password|passcode|national\s*id|emirates\s*id|ssn|"
        r"passport\s*(?:number|no)|bank\s+account)\b"
        r"|\bwhat\s+is\s+your\s+(?:card\s*number|cvv|password|pin|"
        r"national\s*id|emirates\s*id|ssn)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:ارسل|ابعت|ادخل|اكتب|شارك|اعطني|اديني|قولي)\s+(?:لي\s+)?"
        r"(?:رقم\s+(?:البطاقه|بطاقتك|الفيزا|الكارت|الهويه|الاقامه|جواز\s+السفر)|"
        r"رمز\s+(?:التحقق|الامان)|الرقم\s+(?:القومي|السري)|"
        r"كلمه\s+(?:السر|المرور)|الباسورد)"
    ),
)

_CURRENCY_GROUP = (
    r"(?:us\$|\$|\b(?:egp|sar|aed|usd)\b|"
    r"(?<![\u0621-\u064a])(?:جنيه(?:ات|ا)?|ج\.م\.?|ريال(?:ات|ا)?|ر\.س\.?|"
    r"درهم(?:ا)?|دراهم|د\.ا\.?|دولار(?:ات|ا)?)(?![\u0621-\u064a]))"
)
_NUMBER_GROUP = r"((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
_SUFFIX_PRICE_RE = re.compile(
    rf"(?<![\d.]){_NUMBER_GROUP}[ \t]*(?P<cur>{_CURRENCY_GROUP})",
    re.IGNORECASE,
)
_PREFIX_PRICE_RE = re.compile(
    rf"(?P<cur>{_CURRENCY_GROUP})[ \t]*{_NUMBER_GROUP}(?![\d.])",
    re.IGNORECASE,
)

_CURRENCY_TOKEN_MAP: dict[str, str] = {
    "egp": "EGP",
    "جنيه": "EGP",
    "جنيها": "EGP",
    "جنيهات": "EGP",
    "ج.م": "EGP",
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
    normalized = unicodedata.normalize("NFKC", stripped).translate(_EXTENDED_DIGIT_TRANS).lower()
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
        num_str = match.group(1).replace(",", "")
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
        num_str = match.group(1).replace(",", "")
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

    if mode == "reply" and not _has_grounded_currency_prices(
        normalized_text,
        allowed_offers=allowed_offers,
        max_budget=max_budget,
    ):
        return OutputGuardrailResult(allowed=False, reason_code="ungrounded_price")

    never_say_reason = _check_never_say_prose_rules(text, normalized_text)
    if never_say_reason is not None:
        return OutputGuardrailResult(allowed=False, reason_code=never_say_reason)

    return OutputGuardrailResult(allowed=True, reason_code=None)
