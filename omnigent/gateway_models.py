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

#: How a delivered key is used: the inference key (default), or an Archestra passthrough
#: key that only names the person while the harness keeps its own login.
AUTH_VIRTUAL_KEY = "virtual_key"
AUTH_SUBSCRIPTION = "subscription_passthrough"
AUTH_MODES = (AUTH_VIRTUAL_KEY, AUTH_SUBSCRIPTION)
#: Where Archestra reads a passthrough key; the bearer stays the harness's own login.
PASSTHROUGH_KEY_HEADER = "X-Archestra-Virtual-Key"
#: Archestra's client id for Claude Code, as its own Claude Code setup sends it; keeps the
#: requests attributed to Claude Code (Archestra otherwise guesses the client app).
ARCHESTRA_CLAUDE_CODE_AGENT = ("X-Archestra-Agent-Id", "anthropic_claude_code")
#: Archestra's client id for the Codex CLI, as its own Codex setup sends it.
ARCHESTRA_CODEX_AGENT = ("X-Archestra-Agent-Id", "openai_codex")
#: Archestra's client id for the Copilot CLI, as its own Copilot CLI setup sends it.
ARCHESTRA_COPILOT_AGENT = ("X-Archestra-Agent-Id", "github_copilot_cli")
#: Credential reply ``problem``: the family uses the passthrough key and none is stored.
PASSTHROUGH_KEY_MISSING = "passthrough_key_missing"
#: Credential reply ``problem``: the family uses the inference API key and none is stored.
CONNECTION_KEY_MISSING = "connection_key_missing"
#: Credential reply ``problem``: the operator's list does not hold the connection's gateway.
GATEWAY_NOT_ALLOWED = "gateway_not_allowed"

FAMILY_LABELS = {"claude": "Claude", "codex": "Codex", "copilot": "Copilot"}

#: The one backend that reads a passthrough key (``X-Archestra-Virtual-Key``).
PASSTHROUGH_BACKEND = "archestra"
#: Harness families that can keep the person's own login next to a passthrough key.
PASSTHROUGH_FAMILIES = HARNESS_FAMILIES


def passthrough_capable_families(backend: str, *, shared: bool) -> tuple[str, ...]:
    """The families a connection may run on the person's own login with a passthrough key.

    A passthrough key names one person, so only a personal connection has one, and
    only Archestra reads it.

    :param backend: ``generic``, ``litellm`` or ``archestra``.
    :param shared: Whether the connection is shared rather than personal.
    """
    return PASSTHROUGH_FAMILIES if backend == PASSTHROUGH_BACKEND and not shared else ()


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
    vendor: VendorFamily,
    *,
    provider: str | None = None,
    mode: str | None = None,
    endpoints: Iterable[str] | None = None,
) -> WireApi | None:
    """The API a model is called over, or ``None`` when only a probe could tell.

    :param vendor: The model's vendor family.
    :param provider: The gateway's provider; Azure Claude defaults to Responses.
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
    if vendor == "openai" or (vendor == "anthropic" and provider == "azure" and not declared):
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


# Claude Code's model aliases: a picker or agent spec names the family, not a version.
_CLAUDE_ALIASES = frozenset({"opus", "sonnet", "haiku", "fable"})


def claude_name(entry: Mapping[str, Any]) -> str:
    """The name Claude Code sends for a connection's model entry."""
    return str(entry.get("anthropic_id") or entry["id"])


def _spellings(entry: Mapping[str, Any]) -> list[str]:
    return [str(entry[key]) for key in ("id", "anthropic_id") if entry.get(key)]


def _comparable(name: str) -> str:
    """A model name without prefixes, lower-case, with ``5.5`` and ``5-5`` spelled alike."""
    return backing_name(name).lower().replace(".", "-")


def _version_key(entry: Mapping[str, Any]) -> tuple[tuple[int, ...], bool]:
    """The version, then the entry without a context marker, whose digits are no version."""
    name = backing_name(_spellings(entry)[-1])
    bare = _CONTEXT_MARKER.sub("", name)
    return tuple(int(part) for part in re.findall(r"\d+", bare)), bare == name


def match_offered_model(
    offered: Sequence[Mapping[str, Any]], requested: str | None
) -> dict[str, Any] | None:
    """The offered entry *requested* names, or ``None`` when the connection does not offer it.

    Matches the stored id, then the same model under another prefix (``claude-opus-5-5`` for
    ``anthropic:claude-opus-5-5``), then a Claude alias (``opus``) to that family's default
    entry, else its newest version.

    :param offered: The entries offered to one harness family.
    :param requested: The session's model, e.g. ``"opus"`` or ``"openai:gpt-6-luna"``.
    """
    if not requested or not requested.strip():
        return None
    wanted = requested.strip()
    for entry in offered:
        if wanted in _spellings(entry):
            return dict(entry)
    bare = _comparable(wanted)
    # Of two providers with the same model, the default's: every caller must find the same one.
    for entry in sorted(offered, key=lambda entry: not entry.get("default")):
        if bare in {_comparable(spelling) for spelling in _spellings(entry)}:
            return dict(entry)
    alias = bare.split("[", 1)[0]  # Claude Code writes a context suffix, e.g. "opus[1m]"
    if alias not in _CLAUDE_ALIASES:
        return None
    family = [
        entry
        for entry in offered
        if any(_comparable(s).startswith(f"claude-{alias}") for s in _spellings(entry))
    ]
    if not family:
        return None
    default = next((entry for entry in family if entry.get("default")), None)
    return dict(default or max(family, key=_version_key))


def is_copilot_auto(model: str | None) -> bool:
    """Whether *model* is ``auto``, GitHub's own choice, in any letter case.

    Only a GitHub account resolves it, so no gateway knows it.
    """
    return (model or "").strip().lower() == "auto"


def copilot_model_for(offered: Sequence[Mapping[str, Any]], requested: str | None) -> str | None:
    """The model GitHub Copilot runs on a connection for *requested*.

    The entry it names, or the connection's default for no model and for ``auto``. A name that
    the connection does not list is kept, and so is ``auto`` when it lists no model at all.

    :param offered: The entries offered to Copilot, e.g. ``[{"id": "small", "default": True}]``.
    """
    picked = match_offered_model(offered, requested)
    wanted = (requested or "").strip()
    if picked is None and (not wanted or is_copilot_auto(wanted)):
        picked = next((dict(entry) for entry in offered if entry.get("default")), None)
        picked = picked or next(map(dict, offered), None)
    return str(picked["id"]) if picked else requested if wanted else None


# Claude Code's marker for a larger context window, e.g. "opus[1m]". It reads the marker from
# the model it is given and strips it from the name it sends.
_CONTEXT_MARKER = re.compile(r"\[[^\[\]]*\]$")


def offered_claude_name(offered: Sequence[Mapping[str, Any]], requested: str | None) -> str | None:
    """The connection's name for *requested* as Claude Code is given it, or ``None``.

    A context marker is put back on the name; an entry listed with that marker wins.

    :param offered: The entries offered to Claude Code.
    :param requested: The session's model, e.g. ``"opus[1m]"``.
    """
    wanted = (requested or "").strip()
    found = _CONTEXT_MARKER.search(wanted)
    marker = found[0] if found else ""
    marked = [
        entry
        for entry in offered
        if marker and any(s.lower().endswith(marker.lower()) for s in _spellings(entry))
    ]
    picked = match_offered_model(marked, wanted) or match_offered_model(
        offered, wanted.removesuffix(marker)
    )
    if picked is None:
        return None
    name = claude_name(picked)
    return name if _CONTEXT_MARKER.search(name) else name + marker
