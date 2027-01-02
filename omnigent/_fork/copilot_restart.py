"""A completed Copilot turn can be reopened by the same Omnigent conversation."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from omnigent._fork.copilot_import import recording_uuid
from omnigent._fork.copilot_modes import execution_mode

if TYPE_CHECKING:
    from omnigent.inner.executor import ExecutorConfig, Message

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Checkpoint:
    path: Path
    previous: str | None
    current: str | None

    @classmethod
    def for_turn(
        cls,
        config: ExecutorConfig | None,
        messages: list[Message],
        harness: str,
        cwd: str,
        system: str,
        permission: str | None,
        *settings: str | None,
    ) -> Checkpoint | None:
        from omnigent.inner.executor import CONVERSATION_ID_EXTRA_KEY
        from omnigent.native.native_bridge_common import native_bridge_data_dir

        conversation = config.extra.get(CONVERSATION_ID_EXTRA_KEY) if config else None
        if not isinstance(conversation, str) or not conversation:
            return None
        owner = json.dumps([os.getenv("RUNNER_SERVER_URL"), conversation, harness])
        path = (
            native_bridge_data_dir()
            / "copilot-restart"
            / hashlib.sha256(owner.encode()).hexdigest()
        )
        scope = json.dumps(
            [
                owner,
                os.path.realpath(cwd),
                os.getenv("COPILOT_HOME"),
                system,
                permission,
                execution_mode(),
                *settings,
            ]
        )

        # The adapter strips item IDs from earlier inputs. Match the delivered input
        # by position as well as content: two hosts may receive identical requests.
        def position(index: int) -> str:
            item = json.dumps([index, messages[index].get("content")], sort_keys=True)
            return hashlib.sha256((scope + item).encode()).hexdigest()

        if not messages or messages[-1].get("role") != "user":
            return cls(path, None, None)
        previous = next(
            (
                position(i)
                for i in range(len(messages) - 2, -1, -1)
                if messages[i].get("role") == "user"
            ),
            None,
        )
        return cls(path, previous, position(len(messages) - 1))

    def take(self) -> str | None:
        """Consume before sending: an unfinished turn must not be resumed as a clean one."""
        try:
            record = self.path.read_bytes()
            self.path.unlink()
        except FileNotFoundError:
            return None
        except OSError:
            _logger.warning("Cannot read Copilot restart state", exc_info=True)
            return None
        binding, _, session = record.decode(errors="replace").partition(":")
        if binding == self.previous and recording_uuid(session):
            return session
        return None

    def save(self, session: str) -> None:
        from omnigent.windows_file_locks import write_text_atomically

        if not self.current or not recording_uuid(session):
            return
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_text_atomically(self.path, f"{self.current}:{session}")
        except OSError:
            _logger.warning("Cannot save Copilot restart state", exc_info=True)
