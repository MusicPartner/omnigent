"""Account probes on Windows run the vendor CLI through its ``.cmd`` shim.

The upstream tests in ``test_harness_accounts.py`` fake each CLI as an
extensionless shebang script, which Windows can neither find on ``PATH`` nor
start. These variants install the fake as ``<name>.cmd`` (how npm installs
``codex`` and ``claude`` on Windows) so the probe, its JSON-RPC exchange and its
process-tree teardown run for real.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

from omnigent.inner import _proc
from omnigent.onboarding import harness_accounts
from tests._helpers.polling import poll_until

pytestmark = pytest.mark.windows_only


def _cmd_shim(bin_dir: Path, name: str, body: str) -> None:
    """Install a fake CLI as ``<name>.cmd`` running *body* with this interpreter."""
    script = bin_dir / f"{name}.py"
    script.write_text(body, encoding="utf-8")
    (bin_dir / f"{name}.cmd").write_text(
        f'@"{sys.executable}" "%~dp0{name}.py" %*\r\n', encoding="utf-8"
    )


def test_codex_probe_reads_identity_through_cmd_shim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _cmd_shim(
        bin_dir,
        "codex",
        """import json, sys
for line in sys.stdin:
    message = json.loads(line)
    if message.get('method') == 'initialize':
        print(json.dumps({'id': message['id'], 'result': {}}), flush=True)
    elif message.get('method') == 'account/read':
        print(json.dumps({'id': message['id'], 'result': {'account': {
            'type': 'chatgpt', 'email': 'person@example.test', 'planType': 'pro'
        }}}), flush=True)
""",
    )
    monkeypatch.setenv("PATH", str(bin_dir))

    assert harness_accounts.harness_account_map() == {
        "codex": {"kind": "chatgpt", "email": "person@example.test", "plan": "pro"}
    }


def test_cancelled_probe_kills_the_shim_and_its_descendants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling a probe leaves no CLI child holding the probe's pipes."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    child_pid_path = tmp_path / "child.pid"
    _cmd_shim(
        bin_dir,
        "claude",
        """import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
pid_path = os.environ['CHILD_PID_PATH']
with open(pid_path + '.tmp', 'w') as stream:
    stream.write(str(child.pid))
os.replace(pid_path + '.tmp', pid_path)
time.sleep(60)
""",
    )
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("CHILD_PID_PATH", str(child_pid_path))
    cancel_event = threading.Event()
    result: list[object] = []
    worker = threading.Thread(
        target=lambda: result.append(
            harness_accounts.probe_harness_account(
                "claude", timeout_s=20, cancel_event=cancel_event
            )
        )
    )
    worker.start()
    poll_until(child_pid_path.exists, timeout_s=10, interval_s=0.05)
    child_pid = int(child_pid_path.read_text())
    started = time.monotonic()

    cancel_event.set()
    worker.join(timeout=5)

    assert not worker.is_alive()
    assert time.monotonic() - started < 5
    assert result == [{"kind": "unknown"}]
    poll_until(lambda: not _proc.process_alive(child_pid), timeout_s=5, interval_s=0.05)
