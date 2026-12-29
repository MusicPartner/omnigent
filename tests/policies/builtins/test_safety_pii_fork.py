"""PII policy accuracy (false positives) and Swedish PII categories.

Numbers are public test values or generated to pass the check digit; none
belongs to a real person.
"""

from __future__ import annotations

import time

import pytest

from omnigent._fork.pii_categories import _digits_pass_luhn
from omnigent.policies.builtins.safety import POLICY_REGISTRY, deny_pii_in_llm_request
from tests.policies.builtins.helpers import llm_request_event


def _verdict(text: str, pii_types: list[str] | None = None) -> str:
    policy = deny_pii_in_llm_request(pii_types=pii_types)
    return policy(llm_request_event(last_user_message=text))["result"]


def test_luhn_checksum() -> None:
    """The documented test card number passes; a one-digit change fails."""
    assert _digits_pass_luhn("4242424242424242")
    assert not _digits_pass_luhn("4242424242424241")


# ── False positives ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        "session 03949572 started",
        "ids 03949572 and 0123456789",
        "commit ab03-1234-5678 merged",
        "uuid 0f3a-4b21-0123456789ab",
    ],
    ids=["id-prefix", "bare-digits", "hex-token", "alnum-token"],
)
def test_phone_ignores_digit_fragments_and_tokens(text: str) -> None:
    assert _verdict(text, ["phone"]) == "ALLOW"


@pytest.mark.parametrize(
    "card", ["4111 1111 1111 1111", "4242-4242-4242-4242", "5555555555554444"]
)
def test_credit_card_with_valid_checksum_is_denied(card: str) -> None:
    assert _verdict(f"card {card}", ["credit_card"]) == "DENY"


@pytest.mark.parametrize(
    "number", ["4111 1111 1111 1112", "1234567890123456", "20261207123456789"]
)
def test_credit_card_with_bad_checksum_is_allowed(number: str) -> None:
    assert _verdict(f"ref {number}", ["credit_card"]) == "ALLOW"


@pytest.mark.parametrize(
    "text",
    [
        "card 4111 1111 1111 1111 123",
        "card 4111 1111 1111 1111 12 27",
        "card 4242424242424242 05/27 123",
        "card 5555555555554444-123",
        "order-4111111111111111",
        "id 2026 12 4111 1111 1111 1111",
        "4242-4242-4242-4242",
    ],
    ids=["cvv", "expiry", "glued-expiry", "dash-cvv", "after-dash", "leading-digits", "dashes"],
)
def test_credit_card_next_to_other_digits_is_denied(text: str) -> None:
    assert _verdict(text, ["credit_card"]) == "DENY"


@pytest.mark.parametrize(
    "text",
    [
        "build 20261207123456789012345",
        "ids 1234 5678 9012 3456 7890",
        "v-1234567890123",
    ],
    ids=["long-number", "digit-groups", "after-dash"],
)
def test_digit_runs_without_a_valid_card_window_are_allowed(text: str) -> None:
    assert _verdict(text, ["credit_card"]) == "ALLOW"


def test_long_digit_runs_are_checked_in_linear_time() -> None:
    started = time.perf_counter()
    assert _verdict("1 " * 100_000, ["credit_card"]) == "ALLOW"
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize(
    "text",
    ["a." * 100_000, "x@" + "a." * 100_000, ("a." * 32 + "@" + "a." * 127 + " ") * 600],
    ids=["dotted-local-part", "dotted-domain", "repeated-near-misses"],
)
def test_email_scan_is_linear_in_the_text_length(text: str) -> None:
    started = time.perf_counter()
    assert _verdict(text, ["email"]) == "ALLOW"
    assert time.perf_counter() - started < 1.0


def test_email_after_a_long_dotted_local_part_is_found() -> None:
    assert _verdict("a." * 100 + "dev@example.com", ["email"]) == "DENY"


@pytest.mark.parametrize(
    "address",
    ["12345+someone@users.noreply.github.com", "dev@mail.users.noreply.github.com"],
)
def test_email_default_allow_list(address: str) -> None:
    assert _verdict(f"identity {address}", ["email"]) == "ALLOW"


@pytest.mark.parametrize(
    "address",
    ["dev@example.com", "dev@users.noreply.github.com.evil.test", "dev@notgithub.com", "a@b.se"],
)
def test_email_outside_default_allow_list_is_denied(address: str) -> None:
    assert _verdict(f"identity {address}", ["email"]) == "DENY"


def _email_verdict(address: str, allowed: object) -> str:
    policy = deny_pii_in_llm_request(pii_types=["email"], allowed_email_domains=allowed)  # type: ignore[arg-type]
    return policy(llm_request_event(last_user_message=f"identity {address}"))["result"]


@pytest.mark.parametrize(
    ("address", "allowed", "expected"),
    [
        ("dev@example.com", ["example.com"], "ALLOW"),
        ("dev@mail.example.org", ["Example.org", "example.net"], "ALLOW"),
        ("dev@corp.test", ["@corp.test"], "ALLOW"),
        ("dev@corp.test", ["*.corp.test"], "ALLOW"),
        ("dev@other.test", ["corp.test"], "DENY"),
        ("dev@notcorp.test", ["corp.test"], "DENY"),
        ("dev@users.noreply.github.com", ["corp.test"], "ALLOW"),
        ("dev@example.com", [], "DENY"),
        ("dev@example.com", None, "DENY"),
    ],
)
def test_allowed_email_domains_extends_allow_list(
    address: str, allowed: list[str] | None, expected: str
) -> None:
    assert _email_verdict(address, allowed) == expected


def test_allowed_email_domains_stay_with_their_policy() -> None:
    """All policies share one pattern object; one policy's domains must not open another."""
    event = llm_request_event(last_user_message="identity dev@example.com")
    lenient = deny_pii_in_llm_request(allowed_email_domains=["example.com"])
    strict = deny_pii_in_llm_request()
    assert [judge(event)["result"] for judge in (lenient, strict, lenient)] == [
        "ALLOW",
        "DENY",
        "ALLOW",
    ]


@pytest.mark.parametrize("bad", ["example.com", [1], [""], {"a": 1}])
def test_allowed_email_domains_rejects_invalid_values(bad: object) -> None:
    with pytest.raises(ValueError, match="allowed_email_domains"):
        deny_pii_in_llm_request(allowed_email_domains=bad)  # type: ignore[arg-type]


def test_registry_schema_exposes_allowed_email_domains() -> None:
    entry = next(
        item
        for item in POLICY_REGISTRY
        if str(item["handler"]).endswith("deny_pii_in_llm_request")
    )
    properties = entry["params_schema"]["properties"]  # type: ignore[index]
    assert list(properties) == ["pii_types", "allowed_email_domains", "action"]
    assert properties["allowed_email_domains"]["default"] == []
    ordered_categories = [
        "ssn",
        "credit_card",
        "email",
        "se_personnummer",
        "se_orgnr",
        "se_phone",
        "phone",
    ]
    assert properties["pii_types"]["items"]["enum"] == ordered_categories
    assert properties["pii_types"]["default"] == ordered_categories


# ── Swedish personnummer / samordningsnummer ────────────────────────────────


@pytest.mark.parametrize(
    "number",
    ["811218-9876", "19811218-9876", "198112189876", "811218+9876", "701063-2391"],
    ids=["short", "long-dash", "long-bare", "century-plus", "samordning"],
)
def test_personnummer_valid_is_denied(number: str) -> None:
    assert _verdict(f"id {number}", ["se_personnummer"]) == "DENY"


@pytest.mark.parametrize(
    "number",
    [
        "811218-9877",  # wrong check digit
        "811318-9876",  # month 13
        "810230-9876",  # 30 February
        "8112189876",  # bare 10 digits: no separator
        "21811218-9876",  # century outside 18-20
        "a811218-9876",  # part of a token
    ],
)
def test_personnummer_invalid_is_allowed(number: str) -> None:
    assert _verdict(f"id {number}", ["se_personnummer"]) == "ALLOW"


# ── Swedish organisationsnummer ─────────────────────────────────────────────


def test_orgnr_valid_is_denied() -> None:
    assert _verdict("company 556000-4615", ["se_orgnr"]) == "DENY"


@pytest.mark.parametrize(
    "number",
    ["556000-4616", "5560004615", "811218-9876"],
    ids=["bad-check-digit", "no-separator", "personnummer-third-digit-low"],
)
def test_orgnr_invalid_is_allowed(number: str) -> None:
    assert _verdict(f"company {number}", ["se_orgnr"]) == "ALLOW"


def test_personnummer_is_not_reported_as_orgnr() -> None:
    """The two categories are disjoint on the third digit."""
    assert _verdict("id 811218-9876", ["se_orgnr"]) == "ALLOW"


# ── Swedish phone numbers ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "number",
    [
        "+46 70 123 45 67",
        "+46701234567",
        "0046 70-123 45 67",
        "+46 (0)8 123 456 78",
        "070-123 45 67",
        "08-123 456 78",
        "031 123 45 67",
    ],
)
def test_swedish_phone_is_denied(number: str) -> None:
    assert _verdict(f"call {number}", ["se_phone"]) == "DENY"


@pytest.mark.parametrize(
    "text",
    ["0701234567", "03949572", "+46 12", "ab070-123 45 67", "+4670123"],
    ids=["bare-national", "id-prefix", "too-short", "token", "short-intl"],
)
def test_swedish_phone_fragments_are_allowed(text: str) -> None:
    assert _verdict(f"ref {text}", ["se_phone"]) == "ALLOW"


# ── Category registration ───────────────────────────────────────────────────


def test_new_categories_are_in_the_default_set() -> None:
    """Default (no ``pii_types``) scans the Swedish categories, and old keys still work."""
    assert _verdict("id 811218-9876") == "DENY"
    assert _verdict("SSN 123-45-6789", ["ssn"]) == "DENY"


def test_first_valid_match_preserves_category_order_and_reason() -> None:
    policy = deny_pii_in_llm_request(
        pii_types=["phone", "se_phone", "email"],
        action="ASK",
        allowed_email_domains=["example.com"],
    )
    text = "Call +46 70 123 45 67 or email first@example.com, then second@example.org."
    assert policy(llm_request_event(last_user_message=text)) == {
        "result": "ASK",
        "reason": "PII detected (Email Address): 'second@example.org...'",
    }
