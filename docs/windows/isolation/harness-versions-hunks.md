# Harness version isolation (I4)

Baseline: `b966114f34` to `e5f478f23e`. Count added lines, not net changes;
for mixed hunks count only the version/report/update slice. Files new since the
baseline (including the report, update, codec, and UI implementations) are
already fork-owned. The remaining column records the outcome of each move.

| File | Hunk or area | Added now | Proposal | Seam | Upstream lines left | Reason |
| --- | --- | ---: | --- | --- | ---: | --- |
| `omnigent/harness_install_spec.py` | Source constants and descriptors | 41 | hook | Re-export fork-owned types | 8 | Keep construction, type identity and existing plugin imports. |
| `omnigent/harness_install_spec.py` | Metadata and `latest_source` | 23 | generic | Typed install metadata and source derivation | 12 | Explicit source and update permission are plugin contracts. |
| `omnigent/harness_plugins.py` | `replace` import | 1 | keep | Built-in plugin contribution | 1 | Keep frozen specs immutable. |
| `omnigent/harness_plugins.py` | Version-source type import | 1 | keep | Typed version sources | 1 | Plugins and consumers share the type. |
| `omnigent/harness_plugins.py` | `HarnessContribution.version_sources` | 4 | generic | Typed extension point | 1 | Preserve the constructor contract; drop redundant prose. |
| `omnigent/harness_plugins.py` | Built-in ACP install specs | 5 | keep | `HarnessContribution.install_specs` | 5 | Keep permission with the contribution. |
| `omnigent/harness_plugins.py` | `harness_version_sources` | 5 | generic | Existing `_merge_dict` | 5 | Keep discovery and precedence with the registry. |
| `omnigent/host/connect.py` | Report request/result imports | 2 | hook | Typed request match | 1 | Fork owns result construction. |
| `omnigent/host/connect.py` | Update request/result imports | 2 | hook | Typed request match | 1 | Fork owns result construction. |
| `omnigent/host/connect.py` | Report/update logic imports | 2 | hook | Fork transport import | 1 | Host loop need not know report or update internals. |
| `omnigent/host/connect.py` | Report/update handlers | 39 | hook | Fork transport hook | 0 | Extract only added handlers, not the upstream loop. |
| `omnigent/host/connect.py` | Report/update dispatch | 16 | hook | Forward typed requests | 2 | Preserve thread boundary, refresh order, and reply. |
| `omnigent/host/frames.py` | Report capability constant | 2 | hook | Re-export with frame types | 1 | Preserve the token and its public import. |
| `omnigent/host/frames.py` | Advertise report capability | 1 | keep | `HOST_CAPABILITIES` | 1 | Mixed-version peers rely on the handshake. |
| `omnigent/host/frames.py` | Four report/update frame kinds | 4 | keep | `HostFrameKind` | 4 | Closed enum is the existing decoder boundary. |
| `omnigent/host/frames.py` | Four report/update payload declarations | 68 | hook | Re-export fork-owned types | 6 | Preserve public imports without copying upstream codecs. |
| `omnigent/host/frames.py` | `HostFrame` type union | 4 | keep | Closed frame union | 4 | Preserve narrowing and protocol type checking. |
| `omnigent/onboarding/harness_install.py` | Import `parse_version` | 1 | keep | Shared parser | 1 | Installer and report agree on prerelease formats. |
| `omnigent/onboarding/harness_install.py` | Anthropic update permission | 1 | keep | `HarnessInstallSpec.ui_updatable` | 1 | Keep static installer metadata together. |
| `omnigent/onboarding/harness_install.py` | OpenAI update permission | 1 | keep | `HarnessInstallSpec.ui_updatable` | 1 | Same declarative seam. |
| `omnigent/onboarding/harness_install.py` | OpenCode update permission | 1 | keep | `HarnessInstallSpec.ui_updatable` | 1 | Same declarative seam. |
| `omnigent/onboarding/harness_install.py` | Qwen update permission | 1 | keep | `HarnessInstallSpec.ui_updatable` | 1 | Same declarative seam. |
| `omnigent/onboarding/harness_install.py` | Pi update permission | 1 | keep | `HarnessInstallSpec.ui_updatable` | 1 | Same declarative seam. |
| `omnigent/onboarding/harness_install.py` | `_harness_cli_version_satisfies` parsing | 5 | generic | Shared parser | 3 | Deduplicate; document the fallback at source. |
| `omnigent/onboarding/harness_install.py` | `harness_install_key_for` | 17 | keep | Canonical installer registry | 17 | Lookup and aliases stay together. |
| `omnigent/onboarding/harness_install.py` | `harness_cli_version_probe` | 18 | keep | Readiness-timeout probe | 18 | Reuses existing binary and probe internals. |
| `omnigent/onboarding/harness_install.py` | `_version_advanced_past` and installer signature | 21 | hook | Compare using existing installer probe | 3 | Do not wrap the whole installer or change probe timing. |
| `omnigent/onboarding/harness_install.py` | Installer previous-version docs | 4 | keep | `try_install_harness_cli` | 2 | Describe the opt-in caller contract. |
| `omnigent/onboarding/harness_install.py` | Installer failure contract docs | 2 | keep | `try_install_harness_cli` | 2 | A successful process is not sufficient. |
| `omnigent/onboarding/harness_install.py` | Verify range and version advance | 2 | hook | Success guard inside installer | 2 | Preserve order and number of probes. |
| `omnigent/onboarding/harness_install.py` | In-range but unchanged diagnostic | 5 | keep | Installer result | 5 | Shares rejection context with normal installs. |
| `omnigent/server/host_registry.py` | Pending report/update futures | 6 | keep | `HostConnection` request state | 6 | Keep request correlation and connection lifetime together. |
| `omnigent/server/routes/host_tunnel.py` | Report result import | 1 | keep | Typed result match | 1 | Keep dispatch typed; fork owns the result details. |
| `omnigent/server/routes/host_tunnel.py` | Update result import | 1 | keep | Typed result match | 1 | Keep dispatch typed; fork owns the result details. |
| `omnigent/server/routes/host_tunnel.py` | Relay results to pending requests | 29 | hook | Fork transport result resolver | 5 | Keep typed receive loop control flow with one resolver call and import. |
| `omnigent/server/routes/hosts.py` | Fork routes import (shared with sign-in) | 1 | keep | `host_routes` | 1 | Existing entry point for route registration. |
| `omnigent/server/routes/hosts.py` | Install/update coordination | 8 | hook | Fork guard rejects a conflicting update | 1 | Actions still share their install key and ownership lock. |
| `omnigent/server/routes/hosts.py` | Report/update route registration | 9 | keep | `register_harness_routes` | 9 | Existing route seam with explicit dependencies. |
| `omnigent/update_check.py` | Opt-out and package-index latest lookup | 38 | generic | Existing index resolution and Simple API parsing | 38 | Share index, opt-out and stable-version semantics instead of duplicating them. |
| `web/src/pages/settings/SettingsHarnessesSection.tsx` | Version UI and report imports | 3 | keep | Existing hook and display components | 3 | Those modules already own fetch and presentation logic. |
| `web/src/pages/settings/SettingsHarnessesSection.tsx` | Version state bound to selected host | 1 | keep | `useHarnessVersions` | 1 | The page owns selection and setup permission. |
| `web/src/pages/settings/SettingsHarnessesSection.tsx` | Host picker and check action | 8 | keep | `HarnessVersionCheck` | 8 | Sibling placement preserves layout and does not replace the picker. |
| `web/src/pages/settings/SettingsHarnessesSection.tsx` | Latest-version warning | 1 | keep | `HarnessVersionWarning` | 1 | Separate slot from the action and each card. |
| `web/src/pages/settings/SettingsHarnessesSection.tsx` | Pass the version for this harness | 1 | keep | `forHarness` | 1 | No extra per-card fetch or report context. |
| `web/src/pages/settings/SettingsHarnessesSection.tsx` | `HarnessCard` version argument | 1 | keep | Card slot data | 1 | Explicit props preserve native and fork paths. |
| `web/src/pages/settings/SettingsHarnessesSection.tsx` | `HarnessCard` version type | 1 | keep | `HarnessVersionView` | 1 | Preserve type checking. |
| `web/src/pages/settings/SettingsHarnessesSection.tsx` | Pass the version through card frame | 1 | keep | Existing fork renderer | 1 | Keep footer actions outside the card link. |
| `tests/browser_ui/test_settings_harness_sign_in.py` | Host report mocks in sign-in fixture | 12 | keep | Browser test fixture | 12 | Do not edit upstream test source. |
| `tests/server/integration/test_hosts_install_harness.py` | Import report capability | 1 | keep | Tunnel fixture | 1 | Do not edit upstream test source. |
| `tests/server/integration/test_hosts_install_harness.py` | Import report frame types | 2 | keep | Tunnel fixture | 2 | Do not edit upstream test source. |
| `tests/server/integration/test_hosts_install_harness.py` | Import update frame types | 2 | keep | Tunnel fixture | 2 | Do not edit upstream test source. |
| `tests/server/integration/test_hosts_install_harness.py` | Advertise report capability | 1 | keep | Tunnel fixture | 1 | Do not edit upstream test source. |
| `tests/server/integration/test_hosts_install_harness.py` | Fake host answers report/update frames | 39 | keep | Existing ASGI communicator | 39 | Do not edit upstream test source. |
| `tests/server/integration/test_hosts_install_harness.py` | Report/update API scenarios | 227 | keep | ASGI tests | 227 | Keep upstream transport coverage unchanged. |

## Upstream file totals

Added lines from `git diff --numstat b966114f34 HEAD`, including unrelated
hunks in these files. The isolation removed 219 added upstream lines; no
upstream file grew.

| File | Before | After |
| --- | ---: | ---: |
| `omnigent/harness_install_spec.py` | 64 | 20 |
| `omnigent/harness_plugins.py` | 42 | 39 |
| `omnigent/host/connect.py` | 75 | 19 |
| `omnigent/host/frames.py` | 91 | 28 |
| `omnigent/onboarding/harness_install.py` | 82 | 60 |
| `omnigent/server/host_registry.py` | 6 | 6 |
| `omnigent/server/routes/host_tunnel.py` | 31 | 7 |
| `omnigent/server/routes/hosts.py` | 48 | 41 |
| `omnigent/update_check.py` | 38 | 38 |
| `tests/browser_ui/test_settings_harness_sign_in.py` | 12 | 12 |
| `tests/server/integration/test_hosts_install_harness.py` | 278 | 278 |
| `web/src/pages/settings/SettingsHarnessesSection.tsx` | 175 | 175 |

## Upstream PR split

The protocol capability, closed frame union, pending request fields, plugin
version descriptors, package-index reuse, and installer verification apply on
all platforms. The host request handlers, reply routing, report endpoints, and
settings controls can move together as the version feature. Copilot/ACP-only
presentation, Windows install commands, and sign-in hardening are separate.
