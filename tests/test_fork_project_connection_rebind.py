"""Same-agent forks resolve the current managed route."""

from types import SimpleNamespace

import pytest

from omnigent._fork.project_connection_fork import fork_connection
from omnigent.project_connections import MANAGED_CONNECTION_LABEL_KEY, PROJECT_CONNECTION_LABEL_KEY
from tests.test_fork_review_enforce import CID, _config, _Flags, _Projects


@pytest.mark.parametrize(
    ("bound", "auth", "expected"),
    [(True, None, CID), (False, None, None), (True, "explicit", None)],
)
async def test_same_agent_managed_route(
    bound: bool, auth: str | None, expected: str | None
) -> None:
    source = {
        PROJECT_CONNECTION_LABEL_KEY: "codex+isolated",
        MANAGED_CONNECTION_LABEL_KEY: "a" * 32,
    }
    spec = SimpleNamespace(executor=SimpleNamespace(auth=auth, type="codex"))
    result = await fork_connection(
        request=SimpleNamespace(
            headers={}, app=SimpleNamespace(state=SimpleNamespace(feature_flags=_Flags()))
        ),
        project_store=_Projects(_config("codex") if bound else {}),
        project_id="project",
        user_id="owner",
        source_labels=source,
        switching_agent=False,
        base_agent=SimpleNamespace(id="agent", bundle_location="bundle", operator_authored=False),
        agent_cache=SimpleNamespace(load=lambda *args, **kwargs: SimpleNamespace(spec=spec)),
        harness="codex",
        launch_args=None,
    )
    assert source.keys() <= result.dropped_label_keys
    if expected is None:
        assert not result.labels
    else:
        assert result.labels and result.labels[MANAGED_CONNECTION_LABEL_KEY] == expected
