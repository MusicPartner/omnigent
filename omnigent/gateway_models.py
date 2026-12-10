"""Which harness a gateway model suits, and which configured model each harness uses.

Pure rules, shared by the server (discovery, picker) and the runner (launch):

- The vendor family comes from the backing model name with everything up to the
  last ``/`` or ``:`` removed (``azure/gpt-6-luna`` and ``openai:gpt-6-luna`` are
  both OpenAI).
- OpenAI models speak the Responses API; Claude and Gemini speak Chat Completions.
  A gateway that declares a single API wins; one that declares both leaves it to
  the family.
- Codex needs a Responses model, Claude Code a ``claude-*`` model, and Copilot
  any model whose API is known.

A connection's model entry names its harnesses in ``harnesses``; an entry
without that list is offered to the harnesses its vendor family suits, and an
unrecognized name to all of them. ``default`` marks the default of each of the
entry's harnesses.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal

VendorFamily = Literal["openai", "anthropic", "google", "other"]
WireApi = Literal["responses", "chat"]

HARNESS_FAMILIES = ("claude", "codex", "copilot")

#: A delivered key is the inference key (default), or a personal Archestra passthrough
#: key that only names the person while the harness keeps its own login.
AUTH_VIRTUAL_KEY = "virtual_key"
AUTH_SUBSCRIPTION = "subscription_passthrough"
AUTH_MODES = (AUTH_VIRTUAL_KEY, AUTH_SUBSCRIPTION)
#: Where Archestra reads a passthrough key; the bearer stays Claude Code's own login.
PASSTHROUGH_KEY_HEADER = "X-Archestra-Virtual-Key"
#: Archestra's client id for Claude Code, as its own Claude Code setup sends it; keeps the
#: requests attributed to Claude Code (Archestra otherwise guesses the client app).
ARCHESTRA_CLAUDE_CODE_AGENT = ("X-Archestra-Agent-Id", "anthropic_claude_code")
#: Archestra's client id for the Codex CLI, as its own Codex setup sends it.
ARCHESTRA_CODEX_AGENT = ("X-Archestra-Agent-Id", "openai_codex")
#: Credential reply ``problem``: the session owner stored no passthrough key for the gateway.
PASSTHROUGH_KEY_MISSING = "passthrough_key_missing"
#: Credential reply ``problem``: the session owner stored no personal chat key for the gateway.
PERSONAL_KEY_MISSING = "personal_key_missing"
#: Credential reply ``problem``: a family uses the connection's key and none is stored.
CONNECTION_KEY_MISSING = "connection_key_missing"

#: How one harness family of a connection gets model access.
#: ``connection_key``: the connection's own inference API key.
#: ``own_login``: the harness keeps the person's own login; that person's passthrough
#: key only identifies them to the gateway.
#: ``personal_key``: the session owner's personal chat key is the inference key, so the
#: gateway uses the providers and subscriptions mapped to that person's key.
ACCESS_CONNECTION_KEY = "connection_key"
ACCESS_OWN_LOGIN = "own_login"
ACCESS_PERSONAL_KEY = "personal_key"
ACCESS_MODES = (ACCESS_CONNECTION_KEY, ACCESS_OWN_LOGIN, ACCESS_PERSONAL_KEY)

#: The kinds of key a person stores for a gateway and harness family.
KEY_KIND_PASSTHROUGH = "passthrough"
KEY_KIND_PERSONAL = "personal_chat"
KEY_KINDS = (KEY_KIND_PASSTHROUGH, KEY_KIND_PERSONAL)
#: The person's key kind each access mode needs; the connection key needs none.
ACCESS_KEY_KINDS = {
    ACCESS_OWN_LOGIN: KEY_KIND_PASSTHROUGH,
    ACCESS_PERSONAL_KEY: KEY_KIND_PERSONAL,
}

FAMILY_LABELS = {"claude": "Claude", "codex": "Codex", "copilot": "Copilot"}

_KEY_ONLY = (ACCESS_CONNECTION_KEY,)
_KEY_OR_PERSONAL = (ACCESS_CONNECTION_KEY, ACCESS_PERSONAL_KEY)
_EVERY_MODE = (ACCESS_CONNECTION_KEY, ACCESS_OWN_LOGIN, ACCESS_PERSONAL_KEY)
#: Backend x harness family -> the access modes the server accepts, default first.
#: Only Archestra reads a passthrough key, and Copilot cannot forward its sign-in, so
#: own login is Archestra with Claude or Codex. A personal chat key is delivered exactly
#: like a connection key, so it fits every family on Archestra and on LiteLLM (a LiteLLM
#: per-person virtual key). A generic gateway has no per-person key the server knows of.
ACCESS_CAPABILITIES: dict[str, dict[str, tuple[str, ...]]] = {
    "generic": dict.fromkeys(HARNESS_FAMILIES, _KEY_ONLY),
    "litellm": dict.fromkeys(HARNESS_FAMILIES, _KEY_OR_PERSONAL),
    "archestra": {"claude": _EVERY_MODE, "codex": _EVERY_MODE, "copilot": _KEY_OR_PERSONAL},
}
#: Harness families that can run on each session owner's own login on some backend.
#: Copilot is left out: its CLI documents a custom provider as replacing GitHub
#: Copilot's model routing, with no way to forward the Copilot sign-in to it.
OWN_LOGIN_FAMILIES = tuple(
    family
    for family in HARNESS_FAMILIES
    if any(ACCESS_OWN_LOGIN in modes.get(family, ()) for modes in ACCESS_CAPABILITIES.values())
)


def allowed_access_modes(backend: str, family: str) -> tuple[str, ...]:
    """The access modes *family* may use on *backend*; empty for an unknown pair.

    :param backend: ``generic``, ``litellm`` or ``archestra``.
    :param family: ``"claude"``, ``"codex"`` or ``"copilot"``.
    """
    return ACCESS_CAPABILITIES.get(backend, {}).get(family, ())


def access_capabilities_response() -> dict[str, Any]:
    """The capability matrix as the API returns it, for clients that render the choices."""
    return {
        "families": [{"id": f, "label": FAMILY_LABELS[f]} for f in HARNESS_FAMILIES],
        "modes": list(ACCESS_MODES),
        "key_kinds": dict(ACCESS_KEY_KINDS),
        "backends": {
            backend: {family: list(modes) for family, modes in families.items()}
            for backend, families in ACCESS_CAPABILITIES.items()
        },
    }


_OPENAI = re.compile(r"^(gpt-|chatgpt-|o\d+(-|$)|codex-)", re.IGNORECASE)
# Name tokens of a provider's small, cheap tier.
_CHEAP_TOKENS = frozenset({"haiku", "mini", "luna"})


def backing_name(model_id: str) -> str:
    """The model name without provider or route prefixes.

    :param model_id: e.g. ``"github-copilot:claude-sonnet-5-5"`` or ``"azure/gpt-6-luna"``.
    :returns: e.g. ``"claude-sonnet-5-5"``.
    """
    return re.split(r"[/:]", model_id.strip())[-1]


def vendor_family(model_id: str) -> VendorFamily:
    """The vendor family of a model id or backing model name.

    :param model_id: e.g. ``"openai:gpt-6-luna"`` (OpenAI) or ``"team/coder"`` (other).
    """
    name = backing_name(model_id).lower()
    if _OPENAI.match(name):
        return "openai"
    if name.startswith("claude-"):
        return "anthropic"
    if name.startswith("gemini-"):
        return "google"
    return "other"


def _normalized_endpoints(endpoints: Iterable[str]) -> set[str]:
    found: set[str] = set()
    for endpoint in endpoints:
        path = "/" + endpoint.strip().strip("/").lower()
        found.add(path.removeprefix("/v1"))
    return found


def wire_api_for(
    vendor: VendorFamily, *, mode: str | None = None, endpoints: Iterable[str] | None = None
) -> WireApi | None:
    """The API a model is called over, or ``None`` when only a probe could tell.

    :param vendor: The model's vendor family.
    :param mode: LiteLLM's ``mode``; only ``"responses"`` restricts the API
        (``"chat"`` describes the model type, not the wire).
    :param endpoints: Endpoints the gateway declares, e.g. ``["/v1/responses"]``.
    """
    if mode == "responses":
        return "responses"
    declared = _normalized_endpoints(endpoints or ())
    responses, chat = "/responses" in declared, "/chat/completions" in declared
    if responses != chat:
        return "responses" if responses else "chat"
    if vendor == "openai":
        return "responses"
    if vendor in ("anthropic", "google"):
        return "chat"
    return "chat" if responses and chat else None


def suited_harnesses(vendor: VendorFamily, wire_api: WireApi | None) -> tuple[str, ...]:
    """The harness families a model can serve.

    :param vendor: The model's vendor family.
    :param wire_api: Its API, or ``None`` when unknown.
    """
    suited: list[str] = []
    if vendor == "anthropic":
        suited.append("claude")
    if wire_api == "responses":
        suited.append("codex")
    if wire_api is not None:
        suited.append("copilot")
    return tuple(suited)


def served_over_messages(backend: str, model_id: str) -> bool:
    """Whether the gateway serves *model_id* over the Anthropic Messages API (Claude Code).

    Archestra's Anthropic proxy serves only the ``anthropic:`` provider, not
    ``github-copilot:claude-*`` or other prefixed ids; other gateways serve any id.

    :param backend: ``generic``, ``litellm`` or ``archestra``.
    :param model_id: e.g. ``"anthropic:claude-haiku-5-5"`` or ``"github-copilot:claude-x"``.
    """
    return backend != "archestra" or ":" not in model_id or model_id.startswith("anthropic:")


def is_cheap_tier(model_id: str) -> bool:
    """Whether a model name marks a provider's small tier (haiku, mini, luna)."""
    return bool(_CHEAP_TOKENS & set(re.split(r"[-_.\s]+", backing_name(model_id).lower())))


def model_families(entry: Mapping[str, Any]) -> tuple[str, ...]:
    """The harness families a configured model entry is offered to.

    :param entry: A connection model entry, e.g. ``{"id": "claude-haiku-5"}``.
    """
    harnesses = entry.get("harnesses")
    if isinstance(harnesses, (list, tuple)) and harnesses:
        return tuple(str(h) for h in harnesses)
    vendor = vendor_family(str(entry.get("id", "")))
    if vendor == "other":
        return HARNESS_FAMILIES
    return suited_harnesses(vendor, wire_api_for(vendor)) or HARNESS_FAMILIES


def models_for_family(
    models: Sequence[Mapping[str, Any]], family: str
) -> tuple[dict[str, Any], ...]:
    """The connection's model entries offered to *family*, in their order.

    :param models: The connection's model entries.
    :param family: ``"claude"``, ``"codex"`` or ``"copilot"``.
    """
    return tuple(dict(m) for m in models if family in model_families(m))


def default_model_for(models: Sequence[Mapping[str, Any]], family: str) -> dict[str, Any] | None:
    """The entry *family* runs by default: its marked default, else its first, else ``None``.

    :param models: The connection's model entries.
    :param family: ``"claude"``, ``"codex"`` or ``"copilot"``.
    """
    offered = models_for_family(models, family)
    return next((m for m in offered if m.get("default")), offered[0] if offered else None)
