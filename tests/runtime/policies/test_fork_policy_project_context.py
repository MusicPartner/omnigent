"""Policy context key ``project``: the session's project id and name."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.policies import builtins
from omnigent.policies.function import FunctionPolicy, _build_event
from omnigent.policies.types import EvaluationContext, PolicyResult
from omnigent.runtime.policies.builder import _project_ref, build_policy_engine
from omnigent.runtime.policies.engine import PolicyEngine
from omnigent.spec.types import (
    AgentSpec,
    FunctionPolicySpec,
    FunctionRef,
    Phase,
    PhaseSelector,
    PolicyAction,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests._helpers.statements import recorded_statements

PROJECT = {"id": "p1", "name": "Team A"}


def _engine(store: SqlAlchemyConversationStore, fn: Any, project: dict | None) -> PolicyEngine:
    spec = FunctionPolicySpec(
        name="probe",
        on=[PhaseSelector(phase=Phase.REQUEST)],
        function=FunctionRef(path="x.y"),
    )
    conv = store.create_conversation()
    return PolicyEngine(
        policies=[FunctionPolicy(spec, fn)],
        label_defs={},
        ask_timeout=30,
        conversation_id=conv.id,
        initial_labels={},
        conversation_store=store,
        project=project,
    )


def test_event_carries_the_project_or_none() -> None:
    plain = _build_event(EvaluationContext(phase=Phase.REQUEST, content="hi"))
    assert plain["context"]["project"] is None
    filed = _build_event(EvaluationContext(phase=Phase.REQUEST, content="hi", project=PROJECT))
    assert filed["context"]["project"] == PROJECT


@pytest.mark.asyncio
@pytest.mark.parametrize("project", [PROJECT, None])
async def test_engine_injects_its_project(
    conversation_store: SqlAlchemyConversationStore, project: dict | None
) -> None:
    seen: list[Any] = []

    def fn(event: dict) -> PolicyResult:
        seen.append(event["context"]["project"])
        return PolicyResult(action=PolicyAction.ALLOW)

    engine = _engine(conversation_store, fn, project)
    await engine.evaluate(EvaluationContext(phase=Phase.REQUEST, content="hi"))
    assert seen == [project]


def test_project_ref_reads_the_store_and_survives_failures() -> None:
    conv = SimpleNamespace(id="c1", project_id="p1")
    store = SimpleNamespace(get_project_ref=lambda cid: PROJECT)
    assert _project_ref(store, conv) == PROJECT  # type: ignore[arg-type]
    assert _project_ref(store, SimpleNamespace(id="c1", project_id=None)) is None  # type: ignore[arg-type]
    assert _project_ref(store, None) is None  # type: ignore[arg-type]
    assert _project_ref(SimpleNamespace(), conv) is None  # type: ignore[arg-type]

    def broken(cid: str) -> dict[str, str]:
        raise RuntimeError("db down")

    assert _project_ref(SimpleNamespace(get_project_ref=broken), conv) is None  # type: ignore[arg-type]


def test_store_resolves_a_conversations_project_name(
    conversation_store: SqlAlchemyConversationStore, db_uri: str
) -> None:
    project_id = "3f0c1d52-8a4e-4b7a-9a1c-2d5e6f708192"
    SqlAlchemyProjectStore(db_uri).create(project_id, "Team A", user_id=None)
    conv = conversation_store.create_conversation()
    assert conversation_store.get_project_ref(conv.id) is None
    conversation_store.set_conversation_project(conv.id, project_id)
    ref = conversation_store.get_project_ref(conv.id)
    assert ref is not None and ref["name"] == "Team A"


def _deny_outside_team_a(event: dict[str, Any]) -> dict[str, str]:
    project = event["context"]["project"]
    return {"result": "ALLOW" if project and project["name"] == "Team A" else "DENY"}


@pytest.mark.asyncio
async def test_a_built_engine_gives_the_policy_the_sessions_project(
    conversation_store: SqlAlchemyConversationStore, db_uri: str
) -> None:
    project_id = "3f0c1d52-8a4e-4b7a-9a1c-2d5e6f708192"
    SqlAlchemyProjectStore(db_uri).create(project_id, "Team A", user_id=None)
    filed, unfiled = (conversation_store.create_conversation().id for _ in range(2))
    conversation_store.set_conversation_project(filed, project_id)
    policy = FunctionPolicySpec(
        name="team_a_only", on=None, function=FunctionRef(path=f"{__name__}._deny_outside_team_a")
    )

    async def verdict(session_id: str) -> PolicyAction:
        engine = build_policy_engine(
            spec=AgentSpec(spec_version=1),
            conversation_id=session_id,
            conversation_store=conversation_store,
            default_policies=[policy],
        )
        context = EvaluationContext(phase=Phase.REQUEST, content="hi")
        return (await engine.evaluate(context)).action

    assert await verdict(filed) == PolicyAction.ALLOW
    assert await verdict(unfiled) == PolicyAction.DENY


_BLAST_RADIUS = FunctionRef(
    path="omnigent.policies.builtins.orchestration.blast_radius", arguments={}
)
_CEL_TEAM_A = FunctionRef(
    path="omnigent.policies.builtins.cel.cel_policy",
    arguments={"expression": "event.context.project.name == 'Team A' ? {'result': 'DENY'} : null"},
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("functions", "reads", "action"),
    [
        ([_BLAST_RADIUS], False, PolicyAction.ALLOW),
        ([_BLAST_RADIUS, _CEL_TEAM_A], True, PolicyAction.DENY),
        ([FunctionRef(path=f"{__name__}._deny_outside_team_a")], True, PolicyAction.ALLOW),
    ],
    ids=["built-in", "cel", "own function"],
)
async def test_the_project_is_read_only_for_a_policy_that_can_see_it(
    conversation_store: SqlAlchemyConversationStore,
    db_uri: str,
    functions: list[FunctionRef],
    reads: bool,
    action: PolicyAction,
) -> None:
    project_id = "3f0c1d52-8a4e-4b7a-9a1c-2d5e6f708192"
    SqlAlchemyProjectStore(db_uri).create(project_id, "Team A", user_id=None)
    session_id = conversation_store.create_conversation().id
    conversation_store.set_conversation_project(session_id, project_id)

    with recorded_statements(db_uri) as statements:
        engine = build_policy_engine(
            spec=AgentSpec(spec_version=1),
            conversation_id=session_id,
            conversation_store=conversation_store,
            default_policies=[
                FunctionPolicySpec(name=f"p{index}", on=None, function=function)
                for index, function in enumerate(functions)
            ],
        )

    assert any("projects.name" in str(statement) for statement in statements) is reads
    context = EvaluationContext(phase=Phase.REQUEST, content="hi")
    assert (await engine.evaluate(context)).action == action


def test_no_built_in_policy_but_cel_looks_at_the_project() -> None:
    """The project is not read for the others, so one that starts to use it must be named."""
    readers = set()
    for path in Path(str(builtins.__file__)).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Subscript):
                key, source = node.slice, node.value
            elif (
                isinstance(node, ast.Call)
                and node.args
                and ast.unparse(node.func).endswith(".get")
            ):
                key, source = node.args[0], node.func
            else:
                continue
            if ast.unparse(key) == "'project'" and "context" in ast.unparse(source):
                readers.add(path.name)
    assert readers <= {"cel.py"}
