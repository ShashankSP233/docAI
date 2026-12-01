"""Parsing primitives and the document text index used to verify values.

Everything here is deterministic code. Nothing here calls a model.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation

MAX_AMOUNT = Decimal("1e13")

NULLISH = {
    "null", "none", "n/a", "na", "nil", "-", "--", "—", "not available",
    "not provided", "not found", "unknown", "not applicable", "not mentioned",
}


def clean(value) -> str | None:
    """Whitespace-normalised text, or None for empty / null-like values."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return None
    text = unicodedata.normalize("NFKC", value)
    text = re.sub(r"\s+", " ", text).strip()
    if not text or text.casefold() in NULLISH:
        return None
    return text


def fold(text: str) -> str:
    """Case, spacing and punctuation insensitive form used to find a value in text."""
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


_TOKEN = re.compile(r"\d[\d,]*(?:\.\d+)?")
_AMOUNT_SHAPE = re.compile(r"\d{1,3}(?:,\d{2,3})*(?:\.\d+)?|\d+(?:\.\d+)?")


def numbers_in(line: str) -> list[Decimal]:
    found = []
    for match in _TOKEN.finditer(line):
        try:
            found.append(Decimal(match.group().rstrip(",").replace(",", "")))
        except InvalidOperation:
            continue
    return found


def parse_amount(raw) -> Decimal | None:
    """Indian or western grouping, Rs./INR/rupee-sign/'/-' decoration, (negative)."""
    text = clean(raw)
    if not text:
        return None
    text = re.sub(r"(?i)\b(?:rs|inr|rupees)\b\.?|₹|/-|/=", " ", text).strip()
    negative = text.startswith("-") or text.endswith("-") or (text.startswith("(") and text.endswith(")"))
    text = text.strip("()-+ ").strip()
    if not _AMOUNT_SHAPE.fullmatch(text):
        return None
    try:
        value = Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None
    if value >= MAX_AMOUNT:
        return None
    return -value if negative else value


def parse_quantity(raw) -> Decimal | None:
    text = clean(raw)
    if not text:
        return None
    match = _TOKEN.search(text)
    if not match:
        return None
    value = parse_amount(match.group())
    return value if value is not None and value >= 0 else None


def parse_percent(raw) -> Decimal | None:
    text = clean(raw)
    if not text:
        return None
    tokens = _TOKEN.findall(text)
    if len(tokens) != 1:          # "9% + 9%" is two figures; do not pick one
        return None
    value = parse_amount(tokens[0])
    if value is None or value < 0 or value > 100:
        return None
    return value


_UNIT_DAYS = {"day": 1, "working day": 1, "week": 7, "month": 30}
_IMMEDIATE = re.compile(r"(?i)\b(?:ex[- ]?stock|ready stock|immediate(?:ly)?|from stock|off the shelf)\b")


def parse_period(raw) -> int | None:
    """A printed duration as whole days: '30 days', '2-3 weeks' (upper bound), 'Net 45', 'ready stock' = 0.

    Weeks count as 7 days and months as 30. The printed text is kept alongside,
    so a reviewer can see exactly what the number was read from.
    """
    text = clean(raw)
    if not text:
        return None
    if _IMMEDIATE.search(text):
        return 0
    net = re.search(r"(?i)\bnet\s*(\d{1,3})\b", text)
    if net:
        return int(net.group(1))
    match = re.search(
        r"(\d{1,3})(?:\s*(?:-|–|to)\s*(\d{1,3}))?\s*(working\s+days?|days?|weeks?|months?)\b",
        text, re.IGNORECASE,
    )
    if not match:
        return None
    count = int(match.group(2) or match.group(1))
    unit = re.sub(r"s$", "", re.sub(r"\s+", " ", match.group(3).lower()))
    days = count * _UNIT_DAYS.get(unit, 1)
    return days if days <= 3650 else None


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

_DATE_PATTERNS = (
    ("ymd", re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b")),
    ("dMy", re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?[-/. ,]*([A-Za-z]{3,9})[-/. ,]*(\d{2,4})\b")),
    ("Mdy", re.compile(r"\b([A-Za-z]{3,9})[-/. ,]+(\d{1,2})(?:st|nd|rd|th)?[-/. ,]+(\d{4})\b")),
    ("dmy", re.compile(r"\b(\d{1,2})[-/. ](\d{1,2})[-/. ](\d{2,4})\b")),
)


def _make_date(year: int, month: int, day: int) -> date | None:
    if year < 100:
        year += 2000 if year < 70 else 1900
    if not 1990 <= year <= 2100:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def date_candidates(text: str) -> list[date]:
    """Every date found in the text, in order of position. Day-first (Indian) convention."""
    found: list[tuple[int, date]] = []
    for shape, pattern in _DATE_PATTERNS:
        for match in pattern.finditer(text):
            a, b, c = match.groups()
            result = None
            if shape == "ymd":
                result = _make_date(int(a), int(b), int(c))
            elif shape == "dMy":
                month = _MONTHS.get(b[:3].lower())
                result = _make_date(int(c), month, int(a)) if month else None
            elif shape == "Mdy":
                month = _MONTHS.get(a[:3].lower())
                result = _make_date(int(c), month, int(b)) if month else None
            else:  # dmy: day first; month-first only if day-first is impossible
                result = _make_date(int(c), int(b), int(a)) or _make_date(int(c), int(a), int(b))
            if result:
                found.append((match.start(), result))
    found.sort(key=lambda pair: pair[0])
    seen, ordered = set(), []
    for _, value in found:
        if value not in seen:
            seen.add(value)
            ordered.append(value)
    return ordered


def parse_date(raw) -> str | None:
    text = clean(raw)
    if not text:
        return None
    candidates = date_candidates(text)
    return candidates[0].isoformat() if candidates else None


_GSTIN = re.compile(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]")
_PAN = re.compile(r"[A-Z]{5}[0-9]{4}[A-Z]")
_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_check_char(first14: str) -> str | None:
    total = 0
    for index, char in enumerate(first14[:14]):
        position = _ALPHABET.find(char)
        if position < 0:
            return None
        product = position * (1 if index % 2 == 0 else 2)
        total += product // 36 + product % 36
    return _ALPHABET[(36 - total % 36) % 36]


def parse_gstin(raw) -> tuple[str | None, str | None]:
    """Returns (value, issue). issue: None | 'invalid_format' | 'checksum_failed'."""
    text = clean(raw)
    if not text:
        return None, None
    compact = re.sub(r"[\s\-]", "", text.upper())
    match = _GSTIN.search(compact)
    if not match:
        return None, "invalid_format"
    gstin = match.group()
    if gstin_check_char(gstin[:14]) != gstin[14]:
        return gstin, "checksum_failed"
    return gstin, None


def parse_pan(raw) -> str | None:
    text = clean(raw)
    if not text:
        return None
    match = _PAN.search(re.sub(r"[\s\-]", "", text.upper()))
    return match.group() if match else None


def parse_hsn(raw) -> str | None:
    text = clean(raw)
    if not text:
        return None
    digits = re.sub(r"[\s\-]", "", text)
    return digits if re.fullmatch(r"\d{2,8}", digits) else None


_CURRENCY_ALIASES = {
    "INR": ("inr", "rs", "₹", "rupee", "rupees"),
    "USD": ("usd", "$", "us$"),
    "EUR": ("eur", "€"),
    "GBP": ("gbp", "£"),
    "AED": ("aed",),
    "SGD": ("sgd",),
}


def parse_currency(raw) -> str | None:
    text = clean(raw)
    if not text:
        return None
    key = text.casefold().strip(". ")
    for code, aliases in _CURRENCY_ALIASES.items():
        if key == code.casefold() or key in aliases:
            return code
    return key.upper() if re.fullmatch(r"[a-z]{3}", key) else None


def _currency_hit(code: str, line_lower: str) -> bool:
    for alias in {*(_CURRENCY_ALIASES.get(code, ())), code.casefold()}:
        if re.fullmatch(r"[a-z0-9]+", alias):
            if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", line_lower):
                return True
        elif alias in line_lower:
            return True
    return False


class TextIndex:
    """Lines of the document text, searchable by text, number, date and currency."""

    def __init__(self, pages: list[str]):
        self.lines: list[tuple[int, str]] = []
        for number, text in enumerate(pages, 1):
            for line in text.splitlines():
                line = line.strip()
                if line:
                    self.lines.append((number, line))
        self._folded = [fold(line) for _, line in self.lines]
        self._lower = [line.casefold() for _, line in self.lines]
        self._numbers = [numbers_in(line) for _, line in self.lines]
        self._pages: dict[int, str] = {}
        for (number, _), folded in zip(self.lines, self._folded):
            self._pages[number] = self._pages.get(number, "") + folded

    def _evidence(self, index: int) -> dict:
        page, line = self.lines[index]
        return {"page": page, "snippet": line[:160]}

    def find_text(self, printed: str) -> dict | None:
        target = fold(printed)
        if not target:
            return None
        for index, folded in enumerate(self._folded):
            if target in folded:
                return self._evidence(index)
        for page, joined in self._pages.items():     # a value that wraps across lines
            if target in joined:
                return {"page": page, "snippet": None}
        return None

    def count_lines(self, folded_fragment: str) -> int:
        if not folded_fragment:
            return 0
        return sum(1 for folded in self._folded if folded_fragment in folded)

    def find_number(self, value: Decimal, *, near: str | None = None, percent: bool = False) -> dict | None:
        if near:
            anchors = [i for i, folded in enumerate(self._folded) if near in folded]
            if anchors:
                # A line item's figures must be on its own row (or the rows around it).
                # Small numbers such as a quantity of 7 appear everywhere else in a document,
                # so a document-wide match proves nothing for them.
                for anchor in anchors:
                    for index in range(max(0, anchor - 1), min(anchor + 3, len(self.lines))):
                        if value in self._numbers[index]:
                            return self._evidence(index)
                return None
        hits = [i for i, numbers in enumerate(self._numbers) if value in numbers]
        if percent:
            hits = [i for i in hits if "%" in self.lines[i][1]] or hits
        return self._evidence(hits[0]) if hits else None

    def find_date(self, iso: str) -> dict | None:
        for index, (_, line) in enumerate(self.lines):
            if any(candidate.isoformat() == iso for candidate in date_candidates(line)):
                return self._evidence(index)
        return None

    def find_currency(self, code: str) -> dict | None:
        for index, lower in enumerate(self._lower):
            if _currency_hit(code, lower):
                return self._evidence(index)
        return None
