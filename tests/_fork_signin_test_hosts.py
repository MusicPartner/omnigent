"""Let upstream login tests keep their reserved example sign-in host.

The fork only accepts vendor sign-in links, while upstream fixtures report
``https://example.test/device``. This plugin adds that reserved domain for tests
only; fork tests assert rejections with other domains.
"""

from __future__ import annotations

import pytest

from omnigent._fork.signin_hygiene import VENDOR_SIGNIN_DOMAINS


@pytest.fixture(autouse=True)
def _allow_example_signin_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        VENDOR_SIGNIN_DOMAINS, "codex", (*VENDOR_SIGNIN_DOMAINS["codex"], "example.test")
    )
