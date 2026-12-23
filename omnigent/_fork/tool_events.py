"""Register the harnesses' tool vocabularies for :mod:`omnigent.runtime.tool_events`."""

from __future__ import annotations

from omnigent.inner.tool_vocabularies import VOCABULARIES
from omnigent.runtime.tool_events import register_vocabulary

for _vocabulary in VOCABULARIES:
    register_vocabulary(_vocabulary)
