"""Which model endpoint and sign-in a harness session uses (provider and credential contract).

A *route* is an upstream :class:`~omnigent.onboarding.provider_config.ProviderEntry` (one
``openai`` family with its base URL, key and default model) plus the per-model facts that
entry cannot hold. A :class:`RouteSource` prepares a route once per session at init; a
harness family's own sign-in is read through its :class:`SignInAdapter`, which
``HarnessContribution.sign_in_adapters`` declares. Neither imports the other.

Standard library only at import, so plugins can import it during entry-point discovery.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast

if TYPE_CHECKING:
    from omnigent.onboarding.provider_config import ProviderEntry


@dataclass(frozen=True)
class RoutedModelInfo:
    """Per-model facts ``FamilyConfig`` cannot hold today."""

    vision: bool = False
    wire_api: str | None = None
    """Per-model override of ``FamilyConfig.wire_api``."""
    max_prompt_tokens: int | None = None
    default: bool = False
    """Marked as its harness family's default; ``FamilyConfig.models`` keeps only one."""


@dataclass(frozen=True)
class SignInToken:
    token: str = field(repr=False)
    host: str | None
    source: Literal["spec", "environment", "setup-store", "gh", "vendor-login"]
    login: str | None = None


class SignInAdapter(Protocol):
    """A harness family's own sign-in, read on the host."""

    family: str
    """E.g. ``"copilot"``."""

    def token(self, *, host: str | None = None) -> SignInToken | None: ...

    def present(self, *, host: str | None = None) -> bool: ...


@dataclass(frozen=True)
class RouteRequest:
    session_id: str
    harness: str | None
    """Canonical harness id; ``None`` when the caller does not know it yet."""
    labels: Mapping[str, str]
    """The session init envelope's labels."""
    server_url: str
    sign_in: Callable[[str], SignInAdapter | None]
    """Family to sign-in adapter."""


@dataclass(frozen=True)
class PreparedRoute:
    """A route source's result for one session. ``refusal`` makes every spawn refuse."""

    source: str
    family: str
    """Harness family: ``"copilot"``, ``"claude"`` or ``"codex"``."""
    provider: ProviderEntry | None = field(default=None, repr=False)
    """Resolved secret inside; never logged."""
    models: Mapping[str, RoutedModelInfo] = field(default_factory=dict)
    """Offered models in order, keyed by model id."""
    headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    """Headers every call carries, e.g. a session id; a passthrough key can be one of them."""
    refusal: str | None = None
    own_login: bool = False
    """The harness keeps the person's own vendor login; the route only moves the address."""
    detail: object | None = field(default=None, repr=False)
    """The source's own handoff data, opaque to the runtime."""


class RouteSource(Protocol):
    @property
    def id(self) -> str: ...

    async def can_route(self, harness: str | None, server_client: Any) -> bool:
        """Whether a session of *harness*, a canonical id, may have a route on this server."""
        ...

    def merged_labels(self, known: Mapping[str, str], new: Mapping[str, str]) -> Mapping[str, str]:
        """*new* from the server, with what is *known* where the server could not tell."""
        ...

    async def labels_at_turn(
        self,
        labels: Mapping[str, str],
        turn: Mapping[str, Any],
        read: Callable[[], Awaitable[Mapping[str, str] | None]],
    ) -> Mapping[str, str]:
        """The session's labels for the turn that the message *turn* starts.

        :param read: Asks the server for the session's labels; ``None`` when no source can
            route the session's harness.
        :raises Exception: When this source needs a label that nobody could tell.
        """
        ...

    async def prepare(self, request: RouteRequest) -> PreparedRoute | None:
        """The session's route, or ``None`` when this source does not route it. Never raises."""
        ...


_registered: list[RouteSource] = []
_frozen: tuple[RouteSource, ...] | None = None


def register_route_source(source: RouteSource) -> None:
    """Add *source*; every feature registers before the first session prepares."""
    if _frozen is not None:
        raise RuntimeError("route sources already frozen")
    if any(existing.id == source.id for existing in _registered):
        raise ValueError(f"route source {source.id!r} is already registered")
    _registered.append(source)


def route_sources() -> tuple[RouteSource, ...]:
    """Every registered source in registration order; the first call closes registration."""
    global _frozen
    if _frozen is None:
        _frozen = tuple(_registered)
    return _frozen


def sign_in_adapter(family: str) -> SignInAdapter | None:
    """The sign-in adapter a harness contribution declares for *family*, or ``None``."""
    from omnigent.harness_plugins import harness_sign_in_adapters, load_object

    path = harness_sign_in_adapters().get(family)
    return cast(SignInAdapter, load_object(path)) if path else None
