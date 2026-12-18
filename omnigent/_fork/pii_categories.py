"""Fork extensions for the built-in PII policy."""

from __future__ import annotations

import datetime as _datetime
import re as _re
from collections.abc import Callable
from types import ModuleType
from typing import TYPE_CHECKING

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.policies.builtins.safety import _PiiCategory


_PII_CATEGORY_PATTERNS: dict[str, _re.Pattern[str]] = {
    # A whole run of digit groups; _is_card_number checks each card-length window in it.
    "credit_card": _re.compile(r"(?<!\d)\d(?:[ -]?\d){12,}(?!\d)"),
    # Local part and domain are bounded (RFC 5321: 64 and 255) so a long run without
    # an "@" is scanned in linear time.
    "email": _re.compile(r"\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,255}\.[A-Z|a-z]{2,}\b"),
    # Swedish personnummer / samordningsnummer: YYMMDD[-+]NNNN or YYYYMMDD[-+]?NNNN.
    "se_personnummer": _re.compile(r"(?<![\w+-])(?:\d{6}[-+]\d{4}|\d{8}[-+]?\d{4})(?!\w)"),
    # Swedish organisationsnummer: NNNNNN-NNNN.
    "se_orgnr": _re.compile(r"(?<![\w+-])\d{6}-\d{4}(?!\w)"),
    # Swedish phone: +46 / 0046 international, or national 0-prefixed with separators.
    "se_phone": _re.compile(
        r"(?<![\w+-])(?:(?:\+|00)46[\s-]?\(?0?\)?[\s-]?|0)[1-9]\d?(?:[\s-]?\d){6,8}(?!\w)"
    ),
    # Phone: international (+cc ...) and common local formats (US, UK, JP, DE, etc.).
    # Local formats need separators and must not sit inside a longer token.
    "phone": _re.compile(
        r"(?<![\w+])\+\d{1,3}[-.\s]?\(?\d{1,4}\)?[-.\s]?\d{1,4}[-.\s]?\d{1,9}(?!\w)"
        r"|(?<![\w-])(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?!\w)"
        r"|(?<![\w-])0\d{1,4}[-.\s]\d{2,4}(?:[-.\s]?\d{2,4}){1,2}(?!\w)"
    ),
}

# Labels shown in the UI checklist for each category.
_SWEDISH_LABELS = {
    "se_personnummer": "Personnummer / Samordningsnummer (SE)",
    "se_orgnr": "Organisationsnummer (SE)",
    "se_phone": "Phone Number (SE)",
}

_PII_ALLOWED_EMAIL_DOMAINS = ("users.noreply.github.com",)


def _digits_pass_luhn(digits: str) -> bool:
    """Return whether *digits* satisfy the Luhn checksum (last digit is the check digit)."""
    total = 0
    for position, char in enumerate(reversed(digits)):
        value = int(char)
        if position % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def _is_real_date(year: int, month: int, day: int) -> bool:
    """Return whether the calendar date exists."""
    try:
        _datetime.date(year, month, day)
    except ValueError:
        return False
    return True


def _is_card_number(match: _re.Match[str]) -> bool:
    """Whether a 13 to 19 digit window of the run passes the Luhn check.

    A window starts and ends at a separator or an end of the run, so a card number
    next to a CVV, an expiry or another digit group is still found, while one long
    unseparated number is checked only as a whole.
    """
    digits: list[int] = []
    starts = [0]
    for char in match.group():
        if char.isdigit():
            digits.append(int(char))
        elif starts[-1] != len(digits):
            starts.append(len(digits))
    ends = {*starts[1:], len(digits)}
    # prefix[p][k]: the Luhn sum of digits[:k] with the digits at even (p=0) or odd
    # (p=1) indexes doubled. A window ending at ``end`` doubles indexes of parity end % 2.
    prefix: tuple[list[int], list[int]] = ([0], [0])
    for index, digit in enumerate(digits):
        doubled = digit * 2 - 9 if digit > 4 else digit * 2
        for parity in (0, 1):
            value = doubled if index % 2 == parity else digit
            prefix[parity].append(prefix[parity][-1] + value)
    for start in starts:
        for end in range(start + 13, start + 20):
            if end in ends and (prefix[end % 2][end] - prefix[end % 2][start]) % 10 == 0:
                return True
    return False


def _normalize_email_domains(domains: object) -> tuple[str, ...]:
    """Validate and normalize ``allowed_email_domains`` (``@``/``*.`` prefixes are dropped)."""
    if domains is None:
        return ()
    if not isinstance(domains, (list, tuple)) or not all(
        isinstance(domain, str) and domain.strip() for domain in domains
    ):
        raise ValueError("allowed_email_domains must be a list of non-empty domain strings")
    return tuple(domain.strip().lower().removeprefix("*.").lstrip("@") for domain in domains)


def _make_personal_email_validator(
    extra_domains: tuple[str, ...],
) -> Callable[[_re.Match[str]], bool]:
    """Return a filter that accepts an address unless its domain is allow-listed."""
    allowed_domains = (*_PII_ALLOWED_EMAIL_DOMAINS, *extra_domains)

    def is_personal_email(match: _re.Match[str]) -> bool:
        domain = match.group().rsplit("@", 1)[-1].lower()
        return not any(
            domain == allowed or domain.endswith("." + allowed) for allowed in allowed_domains
        )

    return is_personal_email


def _is_personnummer(match: _re.Match[str]) -> bool:
    """Validate date (samordningsnummer adds 60 to the day) and Luhn check digit."""
    digits = _re.sub(r"\D", "", match.group())
    if len(digits) == 12:
        if digits[:2] not in ("18", "19", "20"):
            return False
        years = [int(digits[:4])]
        digits = digits[2:]
    else:
        if "-" not in match.group() and "+" not in match.group():
            return False
        years = [1900 + int(digits[:2]), 2000 + int(digits[:2])]
    month, day = int(digits[2:4]), int(digits[4:6])
    if day > 60:
        day -= 60
    return any(_is_real_date(year, month, day) for year in years) and _digits_pass_luhn(digits)


def _is_orgnr(match: _re.Match[str]) -> bool:
    """Third digit >= 2 (cannot be a date) and a valid Luhn check digit."""
    digits = _re.sub(r"\D", "", match.group())
    return int(digits[2]) >= 2 and _digits_pass_luhn(digits)


def _is_se_phone(match: _re.Match[str]) -> bool:
    """Require a ``+46``/``0046`` prefix or separators, and a plausible length."""
    text = match.group()
    digits = _re.sub(r"\D", "", text)
    if text.startswith(("+46", "0046")):
        national = digits[4:] if text.startswith("0046") else digits[2:]
        return 7 <= len(national.lstrip("0")) <= 9
    return bool(_re.search(r"[\s-]", text)) and 8 <= len(digits) <= 10


# Per-category match filters: a regex hit counts as PII only when this returns True.
_PII_MATCH_VALIDATORS: dict[str, Callable[[_re.Match[str]], bool]] = {
    "credit_card": _is_card_number,
    "se_personnummer": _is_personnummer,
    "se_orgnr": _is_orgnr,
    "se_phone": _is_se_phone,
}


def _extend_categories(
    original: Callable[[list[str] | None], dict[str, _PiiCategory]],
    _module: ModuleType,
) -> Callable[[list[str] | None], dict[str, _PiiCategory]]:
    def categories(allowed_email_domains: list[str] | None) -> dict[str, _PiiCategory]:
        validators = {
            **_PII_MATCH_VALIDATORS,
            "email": _make_personal_email_validator(
                _normalize_email_domains(allowed_email_domains)
            ),
        }
        base = original(allowed_email_domains)
        labels = {key: category[0] for key, category in base.items()} | _SWEDISH_LABELS
        return {"ssn": base["ssn"]} | {
            key: (labels[key], regex, validators.get(key))
            for key, regex in _PII_CATEGORY_PATTERNS.items()
        }

    return categories


_MODULE = "omnigent.policies.builtins.safety"


def _extend_registry(
    registry: list[dict[str, object]], _module: ModuleType
) -> list[dict[str, object]]:
    entry = next(
        item for item in registry if item["handler"] == f"{_MODULE}.deny_pii_in_llm_request"
    )
    entry["description"] = (
        "Scans user messages and LLM request prompts for PII "
        "(SSN, credit card, email, phone, Swedish personnummer, organisationsnummer "
        "and phone). Works with all harnesses."
    )
    schema = entry["params_schema"]
    assert isinstance(schema, dict)
    properties = schema["properties"]
    categories = ["ssn", *_PII_CATEGORY_PATTERNS]
    properties["pii_types"]["items"]["enum"] = categories
    properties["pii_types"]["default"] = categories.copy()
    schema["properties"] = {
        "pii_types": properties["pii_types"],
        "allowed_email_domains": {
            "type": "array",
            "items": {"type": "string"},
            "uniqueItems": True,
            "description": "Email domains (and subdomains) never flagged, in addition "
            "to users.noreply.github.com.",
            "default": [],
        },
        **properties,
    }
    return registry


register(
    Patch(
        _MODULE,
        "_pii_categories",
        _extend_categories,
        "9cfa995c89da12ca",
        "validate PII matches, add Swedish categories and allow configured email domains",
    )
)
register(
    Patch(
        _MODULE,
        "POLICY_REGISTRY",
        _extend_registry,
        None,
        "advertise the fork PII categories and email domain allowlist",
    )
)
