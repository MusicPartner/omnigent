"""Windows native readiness depends on psmux as well as binary/auth probes."""

import pytest

from omnigent.harness_aliases import NATIVE_HARNESSES
from omnigent.harness_availability import CODEX_CANONICAL_HARNESSES
from omnigent.onboarding import fork_harness_state
from omnigent.onboarding import harness_readiness as readiness
from omnigent.terminals import psmux


@pytest.mark.parametrize(
    "windows,present,expected", [(False, False, True), (True, False, False), (True, True, True)]
)
def test_native_terminal_supported(windows, present, expected, monkeypatch):
    monkeypatch.setattr(psmux, "IS_WINDOWS", windows)
    # The support check reads the cached PATH lookup, not shutil.which.
    psmux._psmux_on_path_cached.cache_clear()
    monkeypatch.setattr(psmux, "psmux_on_path", lambda: "psmux.exe" if present else None)
    assert psmux.native_terminal_supported() is expected


@pytest.mark.parametrize("harness", sorted(NATIVE_HARNESSES))
def test_psmux_present_native_harness_uses_normal_probes(harness, monkeypatch):
    import omnigent.harnesses.codex_native.main as codex
    import omnigent.harnesses.copilot_native.main as copilot

    monkeypatch.setattr(readiness, "IS_WINDOWS", True)
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: True)
    monkeypatch.setattr(readiness, "_installer_only_availability", lambda _: True)
    monkeypatch.setattr(readiness, "_binary_availability_reason", lambda _: True)
    monkeypatch.setattr(readiness, "_cli_family_availability", lambda *_: True)
    monkeypatch.setattr(readiness, "_family_provider_configured", lambda _: True)
    # A good host also has programs that are new enough.
    monkeypatch.setattr(fork_harness_state, "key_state", lambda _key: (True, None))
    monkeypatch.setattr(
        readiness,
        "_FAMILY_CREDENTIAL_CHECK",
        {key: lambda: True for key in readiness._FAMILY_CREDENTIAL_CHECK},
    )
    monkeypatch.setattr(codex, "_codex_auth_unavailable_reason", lambda: None)
    monkeypatch.setattr(copilot, "resolve_copilot_executable", lambda: "copilot")
    from omnigent.native import windows_harness_gate as gate

    canonical = readiness._canonical_harness(harness)
    # Load-buffer bridges stay unavailable on Windows until a live check passes.
    expected = gate.harness_unavailable_reason(canonical, windows=True) is None
    assert readiness.harness_is_configured(harness) is expected
    assert readiness._harness_availability(canonical) is expected


@pytest.mark.parametrize("reason", ["binary-missing", "needs-auth", "version-too-low"])
def test_psmux_presence_does_not_bypass_auth_or_binary_failures(reason, monkeypatch):
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: True)
    monkeypatch.setattr(readiness, "_cli_family_availability", lambda *_: reason)
    assert readiness._harness_availability("claude-native") == reason


@pytest.mark.parametrize(
    "windows,present,native_ready,probe_count",
    # On Windows each of the two terminal spellings has an entry of its own.
    [(True, True, True, 3), (True, False, False, 1), (False, True, True, 1)],
)
def test_codex_spellings_share_their_probes(
    windows, present, native_ready, probe_count, monkeypatch
):
    import omnigent.harnesses.codex_native.main as codex

    probes = []
    monkeypatch.setattr(readiness, "IS_WINDOWS", windows)
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: present)
    monkeypatch.setattr(readiness, "tmux_unavailable_reason", lambda: None)
    monkeypatch.setattr(codex, "_codex_auth_unavailable_reason", lambda: probes.append(1))
    original = readiness._harness_availability
    monkeypatch.setattr(
        readiness,
        "_harness_availability",
        lambda canonical: original(canonical) if canonical in CODEX_CANONICAL_HARNESSES else True,
    )

    result = readiness.configured_harness_map()

    assert len(probes) == probe_count
    assert result["codex"] is True
    assert result["codex-native"] is result["native-codex"] is native_ready


@pytest.mark.parametrize(
    ("windows", "present", "harness", "reason"),
    [
        (True, True, "cursor-native", "not available on Windows yet"),
        (True, False, "native-cursor", "not available on Windows yet"),
        (True, False, "claude-native", "psmux was not found"),
        (True, True, "claude-native", None),
        (True, False, "claude-sdk", None),
        (False, True, "cursor-native", None),
    ],
    ids=["gated", "gated-no-psmux", "no-psmux", "ready-host", "sdk", "posix"],
)
def test_the_refusal_text_names_why_windows_cannot_run_a_native_harness(
    windows, present, harness, reason, monkeypatch
):
    from omnigent.native import windows_harness_gate as gate
    from omnigent.onboarding import harness_install

    monkeypatch.setattr(gate, "IS_WINDOWS", windows)
    monkeypatch.setattr(psmux, "native_terminal_supported", lambda: present)
    # The hint must not depend on the version of a Claude Code installed here.
    monkeypatch.setattr(fork_harness_state, "key_state", lambda _key: (True, None))
    monkeypatch.setattr(harness_install, "missing_harness_cli", lambda *_: None)
    hinted = harness_install.harness_setup_hint
    upstream = getattr(hinted, "__wrapped__", hinted)

    hint = hinted(harness)

    # The host's launch refusal holds this name by import.
    from omnigent.host import connect

    assert connect.harness_setup_hint is hinted
    if reason is None:
        assert hint == upstream(harness)
    else:
        assert reason in hint
        # It is a clause that callers continue after "— " or ": ".
        assert not hint.endswith(".")


def test_readiness_refresh_observes_psmux_install_without_restart(monkeypatch):
    import omnigent.harnesses.codex_native.main as codex

    monkeypatch.setattr(readiness, "IS_WINDOWS", True)
    monkeypatch.setattr(codex, "_codex_auth_unavailable_reason", lambda: None)
    supported = False
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: supported)
    original = readiness._harness_availability
    monkeypatch.setattr(
        readiness,
        "_harness_availability",
        lambda canonical: original(canonical) if canonical in ("codex", "codex-native") else True,
    )
    absent = readiness.configured_harness_map()
    supported = True
    present = readiness.configured_harness_map()
    assert absent["codex"] is present["codex"] is True
    assert absent["codex-native"] is False
    assert present["codex-native"] is True
