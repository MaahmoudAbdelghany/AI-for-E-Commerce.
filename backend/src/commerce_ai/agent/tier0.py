"""Deterministic 0-token Tier-0 rule router and shared bilingual parsing primitives."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from commerce_ai.agent.guardrails import detect_message_language
from commerce_ai.agent.templates import render_greeting_message, render_thanks_message
from commerce_ai.domain.models import (
    MAX_BUDGET_DECIMAL,
    CountryCode,
    IntentExtractionResult,
    IntentScope,
    RankedOffer,
    SearchIntent,
    StoreFilter,
    TurnAction,
)

_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٬٫", "01234567890123456789,.")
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
_CENTS = Decimal("0.01")

_AR_BOUNDARY_L = r"(?<![\u0621-\u064A])"
_AR_BOUNDARY_R = r"(?![\u0621-\u064A])"

COMPARE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:compare|comparison|vs|versus|difference\s+between"
        r"|which\s+(?:one\s+)?is\s+better)\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"{_AR_BOUNDARY_L}(?:قارن|مقارنه|الفرق\s+بين|ايهما\s+افضل|انهي\s+احسن|مين\s+احسن){_AR_BOUNDARY_R}"
    ),
)

_COMPARE_STRIP_RE = re.compile(
    r"\b(?:compare|comparison|difference\s+between|which\s+(?:one\s+)?is\s+better"
    r"|them|those|these|top|options|offers|first|second|third|ones|two|and|the|please|pls|1|2|3)\b"
    rf"|{_AR_BOUNDARY_L}(?:قارن|مقارنه|الفرق\s+بين|ايهما\s+افضل|انهي\s+احسن|مين\s+احسن"
    r"|و?(?:الاول|الثاني|التاني|الثالث|التالت|اول|تاني|تالت|العروض|عروض|الاختيارات|المنتجات)"
    rf"|بينهم|بين|من\s+فضلك|لو\s+سمحت|و|مع){_AR_BOUNDARY_R}",
    re.IGNORECASE,
)

STORE_SUPPORT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:track\s+(?:my\s+)?(?:order|package|parcel|shipment)"
        r"|where(?:'s|\s+is)\s+my\s+(?:order|package|parcel|shipment|delivery)"
        r"|order\s+(?:status|tracking|number)"
        r"|(?:my\s+)?(?:order|package|parcel|shipment)(?:\s+from\s+(?:noon|amazon))?\s+"
        r"(?:hasn't|has\s+not|didn't|did\s+not)\s+(?:arrived?|been\s+delivered)"
        r"|(?:haven't|have\s+not|didn't|did\s+not)\s+receiv(?:e|ed)\s+my\s+"
        r"(?:order|package|parcel|item)"
        r"|refund|return\s+(?:my\s+|an?\s+|the\s+)?(?:order|item|product)"
        r"|cancel\s+(?:my\s+|the\s+)?order"
        r"|damaged\s+(?:item|order|product)|defective\s+(?:item|order)"
        r"|wrong\s+(?:item|order)\s+(?:delivered|received)"
        r"|missing\s+item\s+from\s+(?:my\s+)?order"
        r"|delivery\s+(?:delay|delayed|late|issue|problem)|late\s+delivery"
        r"|(?:order|package|parcel|shipment)\s+(?:is\s+)?(?:late|delayed|lost|missing|stuck)"
        r"|shipping\s+(?:complaint|issue|delay)"
        r"|(?:noon|amazon)\s+(?:support|customer\s+service|complaint)|seller\s+account)\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"{_AR_BOUNDARY_L}(?:تتبع\s+(?:ال)?طلب(?:ي)?|طلبي\s+(?:فين|وين)|حاله\s+(?:ال)?طلب"
        r"|(?:فين|وين)\s+(?:ال)?(?:طلب|طلبي|اوردر|شحنه|شحنتي)"
        r"|متي\s+(?:يصل|يوصل)\s+(?:ال)?طلب"
        r"|(?:ال)?(?:طلب|طلبي|اوردر|الاوردر|شحنه|شحنتي)"
        r"(?:\s+(?:من|في|علي)\s+(?:نون|امازون))?\s+(?:لسه\s+)?"
        r"(?:ما\s*وصل(?:ش|نيش)?|موصلش|لم\s+يصل|اتاخرت?|تاخرت?|ضاع|مفقود)"
        r"|(?:عايز|عاوز|ابغي|ابي|اريد|محتاج)\s+"
        r"(?:ارجع|استرجع|استرجاع|استرد|استرداد|الغاء|الغي)\s+"
        r"(?:ال)?(?:طلب|اوردر|منتج|شحنه)"
        r"|(?:استرجاع|ارجاع|مرتجع(?:ات)?|الغاء)\s+(?:ال)?(?:طلب|اوردر)"
        r"|استرداد\s+(?:ال)?(?:مبلغ|فلوس)|الفلوس\s+مرجعتش|الغي\s+(?:ال)?طلب"
        r"|(?:ال)?(?:طلب|منتج|اوردر)\s+(?:وصل\s+)?(?:تالف|مكسور|ناقص|غلط)"
        r"|تاخر\s+(?:ال)?(?:توصيل|شحن)|الشحنه\s+اتاخرت"
        r"|خدمه\s+(?:ال)?عملاء|الدعم\s+الفني|حساب\s+البائع"
        rf"|شكوي\s+(?:توصيل|طلب|شحن)|مشكله\s+في\s+(?:ال)?طلب){_AR_BOUNDARY_R}"
    ),
)

OFF_TOPIC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:what(?:'s|\s+is)\s+the\s+weather"
        r"|weather\s+(?:forecast|today|tomorrow|outside|like|in\s+[a-z]+)"
        r"|temperature\s+outside"
        r"|forecast\s+(?:today|tomorrow|this\s+week|for\s+the\s+week)"
        r"|(?:who\s+is\s+the\s+president|talk\s+about\s+politics|election\s+results?)"
        r"|(?:write|draft|debug|fix|generate)\s+(?:me\s+)?(?:an?\s+|some\s+)?"
        r"(?:python|java|javascript|c\+\+|sql|html|code|program|poem|story|essay|article|script|homework)"
        r"|(?:do|help\s+(?:me\s+)?with)\s+(?:my\s+)?homework"
        r"|(?:compare|difference\s+between)\s+"
        r"(?:python|java|javascript|c\+\+|rust|golang|php|ruby)\s+(?:vs|versus|and|or)\s+"
        r"(?:python|java|javascript|c\+\+|rust|golang|php|ruby)"
        r"|(?:python|java|javascript|c\+\+)\s+(?:vs|versus)\s+(?:python|java|javascript|c\+\+)"
        r"|solve\s+(?:this\s+|an?\s+)?equation|tell\s+me\s+a\s+joke"
        r"|(?:give\s+me\s+a\s+|how\s+to\s+make\s+(?:a\s+)?|need\s+a\s+)recipe|how\s+to\s+cook"
        r"|diagnos(?:e|is)|medical\s+advice|legal\s+advice"
        r"|financial\s+advice|investment\s+advice|match\s+score)\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"{_AR_BOUNDARY_L}(?:(?:ما\s+(?:هو|هي)|ايه|كم|كيف)\s+(?:حاله\s+)?(?:الطقس|الجو|درجه\s+الحراره)"
        r"|(?:الطقس|حاله\s+الجو|درجه\s+الحراره)\s+"
        r"(?:اليوم|النهارده|غدا|بكره|في\s+(?:مصر|القاهره|السعوديه|الرياض|الامارات|دبي))"
        r"|(?:الانتخابات\s+(?:الرئاسيه|البرلمانيه)|من\s+هو\s+رئيس)"
        r"|اكتب(?:لي)?\s+(?:لي\s+)?(?:كود|برنامج|بايثون|قصيده|شعر|قصه|مقال(?:ه)?)"
        r"|مقال(?:ه)?\s+عن|احكي(?:\s+لي)?\s+نكته|قول(?:\s+لي)?\s+نكته"
        r"|(?:اعطني|اديني|عايز|ابغي)\s+وصفه\s+طبخ|طريقه\s+عمل\s+(?:الكيك|الاكل|البيتزا)"
        r"|تشخيص\s+(?:ال)?مرض|استشاره\s+(?:طبيه|قانونيه|ماليه|استثماريه)"
        r"|(?:قارن\s+بين|الفرق\s+بين)\s+(?:بايثون|جافا|جافاسكريبت)\s+و\s*(?:بايثون|جافا|جافاسكريبت)"
        rf"|(?:حل|اعمل|ساعدني\s+في)\s+(?:ال)?واجب(?:\s+المنزلي)?|نتيجه\s+المباراه){_AR_BOUNDARY_R}"
    ),
)

COUNTRY_PATTERNS: tuple[tuple[CountryCode, re.Pattern[str]], ...] = (
    (
        CountryCode.SA,
        re.compile(
            r"\b(?:sa|ksa|saudi(?:\s+arabia)?|riyadh|jeddah|sar)\b"
            rf"|{_AR_BOUNDARY_L}(?:ب|ل|و|لل)?"
            rf"(?:السعوديه|سعوديه|سعودي|الرياض|رياض|جده|ريال|ر\.س){_AR_BOUNDARY_R}",
            re.IGNORECASE,
        ),
    ),
    (
        CountryCode.AE,
        re.compile(
            r"\b(?:ae|uae|emirates|dubai|abu\s+dhabi|aed)\b"
            rf"|{_AR_BOUNDARY_L}(?:ب|ل|و|لل)?"
            rf"(?:الامارات|امارات|دبي|ابوظبي|درهم|د\.ا){_AR_BOUNDARY_R}",
            re.IGNORECASE,
        ),
    ),
    (
        CountryCode.EG,
        re.compile(
            r"\b(?:eg|egypt|cairo|alexandria|egp)\b"
            rf"|{_AR_BOUNDARY_L}(?:ب|ل|و|لل)?"
            rf"(?:مصر|مصريه|مصري|القاهره|قاهره|الاسكندريه|اسكندريه|جنيه|ج\.م){_AR_BOUNDARY_R}"
            rf"|{_AR_BOUNDARY_L}(?:تحت(?:\s+سعر)?|اقل\s+من|ارخص\s+من|بحد\s+اقصي|حد\s+اقصي"
            r"|ميزانيه|ميزانيتي|في\s+حدود|مش\s+اكتر\s+من|لا\s+يتعدي|بسعر(?:\s+اقل\s+من)?|سعره?)"
            rf"\s*\d[\d,]*(?:\.\d+)?\s*جم{_AR_BOUNDARY_R}",
            re.IGNORECASE,
        ),
    ),
)

NOON_RE = re.compile(
    r"\bnoon\b|(?<![\u0621-\u064A])(?:ب|ل|و)?نون(?![\u0621-\u064A])",
    re.IGNORECASE,
)
AMAZON_RE = re.compile(
    r"\bamazon\b|(?<![\u0621-\u064A])(?:ب|ل|و)?امازون(?![\u0621-\u064A])",
    re.IGNORECASE,
)
BOTH_STORES_RE = re.compile(
    r"\b(?:both\s+stores|both|all\s+stores)\b|(?:المتجرين|الاتنين|الاثنين|نون\s+وامازون)",
    re.IGNORECASE,
)

BUDGET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:تحت(?:\s+سعر)?|اقل\s+من|ارخص\s+من|بحد\s+اقصي|حد\s+اقصي|ميزانيه|ميزانيتي"
        r"|في\s+حدود|مش\s+اكتر\s+من|لا\s+يتعدي|بسعر(?:\s+اقل\s+من)?)\s*"
        r"(\d[\d,]*(?:\.\d+)?)\s*(?:جنيه|ج\.م|جم|ريال|ر\.س|درهم|د\.ا|egp|sar|aed)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:\bunder\b|\bbelow\b|\bmax(?:imum)?\b|\bbudget(?:\s+of)?\b|\bup\s+to\b"
        r"|\bless\s+than\b|\bwithin\b)\s*(?:egp|sar|aed)?\s*(\d[\d,]*(?:\.\d+)?)"
        r"\s*(?:egp|sar|aed)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:بـ?\s*)?(\d[\d,]*(?:\.\d+)?)\s*(?:جنيه|ج\.م|ريال|درهم|\begp\b|\bsar\b|\baed\b)",
        re.IGNORECASE,
    ),
)
_LOWER_BOUND_PRICE_PREFIX_RE = re.compile(
    r"(?:"
    r"\b(?:from|over|above|starting(?:\s+(?:from|at))?|more\s+than|at\s+least|"
    r"min(?:imum)?|greater\s+than|between)\s*(?:egp|sar|aed)?\s*$"
    r"|(?:>=|>)\s*$"
    rf"|{_AR_BOUNDARY_L}(?:من|فوق|اعلي\s+من|اكتر\s+من|اكثر\s+من|علي\s+الاقل|"
    r"لا\s+يقل\s+عن|بدايه\s+من|ابتداء\s+من|بين)\s*$"
    r")",
    re.IGNORECASE,
)
_LOWER_BOUND_PRICE_SUFFIX_RE = re.compile(
    r"^\s*(?:\+|or\s+more\b|and\s+(?:up|above)\b|"
    rf"(?:فاكثر|فما\s+فوق|وطالع){_AR_BOUNDARY_R})",
    re.IGNORECASE,
)
LOWER_BOUND_PRICE_PHRASE_RE = re.compile(
    r"(?:"
    r"\b(?:from|over|above|starting(?:\s+(?:from|at))?|more\s+than|at\s+least|"
    r"min(?:imum)?|greater\s+than)\s*(?:egp|sar|aed)?\s*"
    r"|(?:>=|>)\s*"
    rf"|{_AR_BOUNDARY_L}(?:من|فوق|اعلي\s+من|اكتر\s+من|اكثر\s+من|علي\s+الاقل|"
    r"لا\s+يقل\s+عن|بدايه\s+من|ابتداء\s+من)\s*"
    r")"
    r"\d[\d,]*(?:\.\d+)?\s*(?:جنيه|ج\.م|ريال|ر\.س|درهم|د\.ا|\begp\b|\bsar\b|\baed\b)",
    re.IGNORECASE,
)
CLEAR_BUDGET_RE = re.compile(
    r"\b(?:unlimited\s+budget|any\s+price|no\s+budget)\b|(?:بدون\s+ميزانيه|اي\s+سعر)",
    re.IGNORECASE,
)

RATING_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:تقييم(?:ه|ات)?)\s*(?:فوق|اعلي\s+من|اكتر\s+من|علي\s+الاقل|لا\s+يقل\s+عن|من)?\s*"
        r"([0-5](?:\.\d+)?)\s*\+?",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:rating|rated|min\s+rating)\s*(?:>=|above|over|at\s+least|min(?:imum)?)?\s*"
        r"([0-5](?:\.\d+)?)\s*\+?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?<![\dA-Za-z])([0-5](?:\.\d+)?)\s*\+?\s*(?:نجوم|نجمه|\bstars?\b)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?<![\dA-Za-z])([0-4]\.\d|5\.0)\s*\+",
        re.IGNORECASE,
    ),
)

ACCESSORY_RE = re.compile(
    r"\b(?:case|cases|cover|covers|charger|chargers|cable|cables|cord|cords"
    r"|adapter|adapters|protector|protectors|strap|straps|holder|holders"
    r"|mount|mounts|sleeve|sleeves|skin|skins|accessor(?:y|ies))\b"
    rf"|{_AR_BOUNDARY_L}(?:ال)?(?:جراب(?:ات)?|كفر(?:ات)?|حافظ(?:ه|ات)|شاحن|شواحن"
    r"|وصل(?:ه|ات)|كابل(?:ات)?|سلك|اسلاك|اسكرين(?:ه|ات)?|حمايه\s+شاشه"
    rf"|سوار|استراب|حامل|اكسسوار(?:ات)?){_AR_BOUNDARY_R}",
    re.IGNORECASE,
)

CLEAN_COUNTRY_STRIP_RE = re.compile(
    r"\b(?:sa|ksa|saudi(?:\s+arabia)?|riyadh|jeddah|sar|ae|uae|emirates|dubai|abu\s+dhabi"
    r"|aed|eg|egypt|cairo|alexandria|egp)\b"
    r"|(?<![\u0621-\u064A])(?:ب|ل|و|لل)?(?:السعوديه|سعوديه|سعودي|الرياض|رياض|جده"
    r"|الامارات|امارات|دبي|ابوظبي|مصر|مصريه|مصري|القاهره|قاهره|الاسكندريه|اسكندريه"
    r"|جنيه|ج\.م|ريال|ر\.س|درهم|د\.ا)(?![\u0621-\u064A])",
    re.IGNORECASE,
)
CLEAN_STORE_STRIP_RE = re.compile(
    r"\b(?:noon|amazon|both\s+stores|both|all\s+stores)\b"
    r"|(?<![\u0621-\u064A])(?:ب|ل|و)?(?:نون|امازون|المتجرين|الاثنين|الاتنين)(?![\u0621-\u064A])",
    re.IGNORECASE,
)
QUERY_CLEANUP_PUNCT_RE = re.compile(r"[\s,!؟?.;:()\[\]{}\"'`~،؛]+")

_GREETING_EXACT_RE = re.compile(
    r"^(?:hi|hello|hey|good\s+(?:morning|afternoon|evening)|greetings|how\s+are\s+you)"
    r"(?:\s+(?:there|bot|assistant))?$"
    r"|^(?:السلام\s+عليكم(?:\s+ورحمه\s+الله(?:\s+وبركاته)?)?|وعليكم\s+السلام"
    r"|مرحبا(?:\s+بك)?|اهلا(?:\s+(?:بك|وسهلا|بيك))?|يا\s+اهلا|صباح\s+الخير|مساء\s+الخير"
    r"|ازيك|ازي\s+حضرتك|عامل\s+ايه|هاي|هلو)$",
    re.IGNORECASE,
)
_THANKS_EXACT_RE = re.compile(
    r"^(?:thanks(?:\s+(?:a\s+lot|so\s+much|very\s+much))?"
    r"|thank\s+you(?:\s+(?:so\s+much|very\s+much))?|thx|ty|appreciate\s+it|many\s+thanks)$"
    r"|^(?:شكرا(?:\s+(?:لك|لكم|جزيلا|كتير|كثير|قوي|اوي))?|الف\s+شكر"
    r"|متشكر(?:ين)?|تسلم(?:\s+ايدك)?|يعطيك\s+العافيه|جزاك\s+الله\s+خيرا?|مشكور(?:\s+جدا)?)$",
    re.IGNORECASE,
)
_CHEAPER_MODIFIER_RE = re.compile(
    r"\b(?:cheaper|cheapest|lower\s+price|less\s+expensive)\b"
    rf"|{_AR_BOUNDARY_L}(?:حاجه\s+ارخص|ارخص(?:\s+شويه)?|سعر\s+اقل|اوفر){_AR_BOUNDARY_R}",
    re.IGNORECASE,
)
_TIER0_NEGATION_RE = re.compile(
    r"\b(?:not|except|without|exclude|excluding|other\s+than|anything\s+but|avoid)\b"
    rf"|{_AR_BOUNDARY_L}(?:غير(?!\s+(?:ل|لي|الي))"
    r"|مش|ما\s+عدا|عدا|بلاش|الا|مو|مب|دون|بدون(?!\s+ميزانيه))"
    rf"{_AR_BOUNDARY_R}",
    re.IGNORECASE,
)
_CHANGE_TO_AR_PREFIX_RE = re.compile(
    rf"{_AR_BOUNDARY_L}غير(?=\s+(?:ل|لي|الي))",
)
_TIER0_REFINEMENT_FILLER_RE = re.compile(
    r"\b(?:switch\s+to|change\s+to|move\s+to|make\s+it|show\s+me|only|just"
    r"|in|from|on|to|the|for|it|please|pls|options|offers|results|price)\b"
    rf"|{_AR_BOUNDARY_L}(?:بدل(?:\s+(?:ل|لي|الي))?|غير\s+(?:ل|لي|الي)"
    r"|حول(?:\s+(?:ل|لي|الي))?|خلي(?:ها|ه)?|هات|اعرض(?:\s+لي)?|وريني"
    r"|ابحث\s+في|في|من|علي|ل|الي|بس|فقط|لو\s+سمحت|من\s+فضلك"
    rf"|عروض|نتائج|سعر|شويه){_AR_BOUNDARY_R}",
    re.IGNORECASE,
)
_SHOPPING_OVERRIDE_FOR_OUT_OF_SCOPE_RE = re.compile(
    r"\b(?:buy|price)\b"
    rf"|{_AR_BOUNDARY_L}(?:اشتري|عايز\s+اشتري|عاوز\s+اشتري|سعر|بكام){_AR_BOUNDARY_R}",
    re.IGNORECASE,
)
_CHEAPER_DISCOUNT_RATIO = Decimal("0.80")


def normalize_digits_and_arabic(text: str) -> str:
    """Normalize NFKC text, Arabic-Indic digits, diacritics, and Arabic orthography."""
    nfkc = unicodedata.normalize("NFKC", text).translate(_DIGIT_TRANS)
    without_diacritics = _ARABIC_DIACRITICS_RE.sub("", nfkc)
    return without_diacritics.translate(_ARABIC_ORTHOGRAPHY_TRANS)


def extract_country(folded_text: str) -> CountryCode | None:
    """Extract unique CountryCode from folded text, or None."""
    for country, pattern in COUNTRY_PATTERNS:
        if pattern.search(folded_text):
            return country
    return None


def _extract_countries(folded_text: str) -> list[CountryCode]:
    return [country for country, pattern in COUNTRY_PATTERNS if pattern.search(folded_text)]


def extract_store(folded_text: str) -> StoreFilter | None:
    """Extract StoreFilter from folded text, or None."""
    if BOTH_STORES_RE.search(folded_text):
        return StoreFilter.BOTH
    has_noon = NOON_RE.search(folded_text) is not None
    has_amazon = AMAZON_RE.search(folded_text) is not None
    if has_noon and has_amazon:
        return StoreFilter.BOTH
    if has_noon:
        return StoreFilter.NOON
    if has_amazon:
        return StoreFilter.AMAZON
    return None


def extract_budget(folded_text: str) -> tuple[Decimal | None, bool, str]:
    """Return (budget_value, explicitly_cleared, text_without_budget_span)."""
    if CLEAR_BUDGET_RE.search(folded_text):
        cleaned = CLEAR_BUDGET_RE.sub(" ", folded_text)
        return None, True, cleaned

    for idx, pattern in enumerate(BUDGET_PATTERNS):
        for match in pattern.finditer(folded_text):
            if idx == 2:
                prefix = folded_text[: match.start()]
                suffix = folded_text[match.end() :]
                if (
                    _LOWER_BOUND_PRICE_PREFIX_RE.search(prefix) is not None
                    or _LOWER_BOUND_PRICE_SUFFIX_RE.search(suffix) is not None
                ):
                    continue
            raw_num = match.group(1).replace(",", "")
            try:
                value = Decimal(raw_num).quantize(_CENTS, rounding=ROUND_HALF_UP)
            except InvalidOperation:
                continue
            if Decimal("0.00") < value <= MAX_BUDGET_DECIMAL:
                cleaned = f"{folded_text[: match.start()]} {folded_text[match.end() :]}"
                return value, False, cleaned
    return None, False, folded_text


def extract_rating(folded_text: str) -> tuple[float | None, str]:
    """Return (min_rating, text_without_rating_span)."""
    for pattern in RATING_PATTERNS:
        match = pattern.search(folded_text)
        if match:
            try:
                rating = float(match.group(1))
            except ValueError:
                continue
            if math.isfinite(rating) and 0.0 <= rating <= 5.0:
                cleaned = f"{folded_text[: match.start()]} {folded_text[match.end() :]}"
                return rating, cleaned
    return None, folded_text


def apply_overrides(
    intent: SearchIntent | None,
    *,
    store_override: StoreFilter | None,
    max_budget_override: Decimal | None,
    language: Literal["ar", "en"] | None = None,
) -> SearchIntent | None:
    """Apply explicit API overrides to an extracted SearchIntent."""
    if intent is None:
        return None
    updates: dict[str, Any] = {}
    if language is not None:
        updates["language"] = language
    if store_override is not None:
        updates["store"] = store_override
    if max_budget_override is not None:
        updates["max_budget"] = max_budget_override
    if not updates:
        return intent
    merged_payload = intent.model_dump(mode="python")
    merged_payload.update(updates)
    return SearchIntent.model_validate(merged_payload)


def is_store_support_message(folded_text: str) -> bool:
    """Return True if folded message requests Noon/Amazon order/refund/account support."""
    return any(pattern.search(folded_text) is not None for pattern in STORE_SUPPORT_PATTERNS)


def is_off_topic_message(folded_text: str) -> bool:
    """Return True if folded message clearly matches out-of-scope non-shopping patterns."""
    return any(pattern.search(folded_text) is not None for pattern in OFF_TOPIC_PATTERNS)


def _resolve_cheaper_anchor(
    prior_intent: SearchIntent,
    prior_offers: Sequence[RankedOffer],
) -> Decimal | None:
    candidates: list[Decimal] = []
    if prior_intent.max_budget is not None and prior_intent.max_budget > Decimal("0"):
        candidates.append(prior_intent.max_budget)
    if prior_offers:
        candidates.append(max(item.offer.price for item in prior_offers))
    if not candidates:
        return None
    return min(candidates)


def try_resolve_tier0(
    message: str,
    *,
    default_country: CountryCode = CountryCode.EG,
    store_override: StoreFilter | None = None,
    max_budget_override: Decimal | None = None,
    language_hint: Literal["ar", "en"] | None = None,
    prior_intent: SearchIntent | None = None,
    prior_offers: Sequence[RankedOffer] = (),
) -> IntentExtractionResult | None:
    """Resolve greetings, clear scope redirects, and unambiguous follow-ups at 0 LLM tokens."""
    del default_country  # Unscoped new searches escalate to Tier-1 / rule fallback.
    if not message or not message.strip():
        return None

    language: Literal["ar", "en"] = language_hint or detect_message_language(message)
    folded = normalize_digits_and_arabic(message).strip()
    folded_lower = folded.lower()
    compact = QUERY_CLEANUP_PUNCT_RE.sub(" ", folded_lower).strip()
    if not compact:
        return None

    # 1. Pure greetings or thanks (strictly whole-utterance match; never swallows product tokens)
    if _GREETING_EXACT_RE.fullmatch(compact):
        return IntentExtractionResult(
            action=TurnAction.CLARIFY,
            scope=IntentScope.SHOPPING,
            tier_used="tier0",
            intent=None,
            language=language,
            clarification_question=render_greeting_message(language=language),
            used_rule_fallback=False,
            llm_calls_used=0,
        )

    if _THANKS_EXACT_RE.fullmatch(compact):
        return IntentExtractionResult(
            action=TurnAction.CLARIFY,
            scope=IntentScope.SHOPPING,
            tier_used="tier0",
            intent=None,
            language=language,
            clarification_question=render_thanks_message(language=language),
            used_rule_fallback=False,
            llm_calls_used=0,
        )

    # 2. Unambiguous store_support and out_of_scope redirects
    if is_store_support_message(folded):
        return IntentExtractionResult(
            action=TurnAction.OFF_TOPIC,
            scope=IntentScope.STORE_SUPPORT,
            tier_used="tier0",
            intent=None,
            language=language,
            used_rule_fallback=False,
            llm_calls_used=0,
        )

    detected_budget, budget_cleared, remainder = extract_budget(folded)
    detected_rating, remainder = extract_rating(remainder)
    has_shopping_override = (
        detected_budget is not None
        or detected_rating is not None
        or _SHOPPING_OVERRIDE_FOR_OUT_OF_SCOPE_RE.search(folded) is not None
    )
    if not has_shopping_override and is_off_topic_message(folded):
        return IntentExtractionResult(
            action=TurnAction.OFF_TOPIC,
            scope=IntentScope.OUT_OF_SCOPE,
            tier_used="tier0",
            intent=None,
            language=language,
            used_rule_fallback=False,
            llm_calls_used=0,
        )

    # 3. Unambiguous session follow-ups require prior_intent (never guess on cold sessions)
    if prior_intent is None:
        return None

    # Never guess on negations ("غير نون", "غير السعودية", "not noon") or lower-bound prices
    # ("from 500 SAR", "من 500 ريال", "فوق 2000 جنيه"); escalate cleanly to Tier-1 LLM.
    if _TIER0_NEGATION_RE.search(folded) is not None:
        return None
    if detected_budget is None and LOWER_BOUND_PRICE_PHRASE_RE.search(folded) is not None:
        return None

    if any(pattern.search(folded) is not None for pattern in COMPARE_PATTERNS):
        compare_remainder = _COMPARE_STRIP_RE.sub(" ", folded_lower)
        compare_remainder = QUERY_CLEANUP_PUNCT_RE.sub(" ", compare_remainder).strip()
        if not compare_remainder:
            compare_intent = apply_overrides(
                prior_intent,
                store_override=store_override,
                max_budget_override=max_budget_override,
                language=language_hint,
            )
            return IntentExtractionResult(
                action=TurnAction.COMPARE,
                scope=IntentScope.SHOPPING,
                tier_used="tier0",
                intent=compare_intent,
                language=language,
                used_rule_fallback=False,
                llm_calls_used=0,
            )
        return None

    if ACCESSORY_RE.search(folded) is not None:
        return None

    countries = _extract_countries(folded)
    if len(countries) > 1:
        return None
    detected_country = countries[0] if countries else None
    detected_store = extract_store(folded)
    has_cheaper_modifier = _CHEAPER_MODIFIER_RE.search(remainder) is not None

    has_refinement = any(
        (
            detected_country is not None,
            detected_store is not None,
            detected_budget is not None,
            budget_cleared,
            detected_rating is not None,
            has_cheaper_modifier,
        )
    )
    if not has_refinement:
        return None

    # Strict escalation check: every non-filler token must be accounted for
    leftover = _CHANGE_TO_AR_PREFIX_RE.sub(" ", remainder.lower())
    leftover = CLEAN_COUNTRY_STRIP_RE.sub(" ", leftover)
    leftover = CLEAN_STORE_STRIP_RE.sub(" ", leftover)
    leftover = _CHEAPER_MODIFIER_RE.sub(" ", leftover)
    leftover = _TIER0_REFINEMENT_FILLER_RE.sub(" ", leftover)
    leftover = QUERY_CLEANUP_PUNCT_RE.sub(" ", leftover).strip()
    if leftover:
        return None

    next_country = detected_country or prior_intent.country
    country_changed = next_country != prior_intent.country

    next_budget: Decimal | None
    if budget_cleared:
        next_budget = None
    elif detected_budget is not None:
        next_budget = detected_budget
    elif has_cheaper_modifier:
        if country_changed:
            # Avoid tightening an old-currency anchor onto a newly selected market currency.
            return None
        anchor = _resolve_cheaper_anchor(prior_intent, prior_offers)
        if anchor is None:
            return None
        tightened = (anchor * _CHEAPER_DISCOUNT_RATIO).quantize(_CENTS, rounding=ROUND_HALF_UP)
        if tightened <= Decimal("0.00"):
            return None
        next_budget = tightened
    elif country_changed:
        # Country switch without restated budget clears stale cross-currency max_budget.
        next_budget = None
    else:
        next_budget = prior_intent.max_budget

    next_intent = SearchIntent(
        query=prior_intent.query,
        country=next_country,
        store=detected_store or prior_intent.store,
        max_budget=next_budget,
        min_rating=detected_rating if detected_rating is not None else prior_intent.min_rating,
        exclude_keywords=prior_intent.exclude_keywords,
        include_accessories=prior_intent.include_accessories,
        language=language,
    )
    final_intent = apply_overrides(
        next_intent,
        store_override=store_override,
        max_budget_override=max_budget_override,
        language=language,
    )
    return IntentExtractionResult(
        action=TurnAction.SEARCH,
        scope=IntentScope.SHOPPING,
        tier_used="tier0",
        intent=final_intent,
        language=language,
        used_rule_fallback=False,
        llm_calls_used=0,
    )
