"""Query types for the opt-in ``families`` of the host MCP and plugin inventory routes."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import Query

FamiliesQuery = Annotated[list[str] | None, Query()]
PluginFamilies = list[Literal["claude", "copilot"]]
PluginFamiliesQuery = Annotated[PluginFamilies | None, Query()]
