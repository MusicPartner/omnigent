"""Query type for the opt-in ``families`` of the host MCP inventory route."""

from __future__ import annotations

from typing import Annotated

from fastapi import Query

FamiliesQuery = Annotated[list[str] | None, Query()]
