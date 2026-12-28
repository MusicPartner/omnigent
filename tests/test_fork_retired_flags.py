"""A server or host whose settings still name a flag the fork removed starts."""

from __future__ import annotations

import logging

import pytest

from omnigent._fork.features_command import RETIRED_FLAGS
from omnigent.server.feature_flags import FEATURES_ENV_VAR, Feature, resolve_feature_flags


@pytest.mark.parametrize("prefix", ["", "-"])
def test_a_removed_flag_is_ignored_with_a_warning(
    prefix: str, caplog: pytest.LogCaptureFixture
) -> None:
    named = ",".join(f"{prefix}{name}" for name in sorted(RETIRED_FLAGS))
    with caplog.at_level(logging.WARNING):
        flags = resolve_feature_flags({FEATURES_ENV_VAR: f"{named},project_connections"})
    assert flags.enabled(Feature.PROJECT_CONNECTIONS)
    assert all(f"{prefix}{name} has been retired" in caplog.text for name in RETIRED_FLAGS)


def test_a_misspelled_flag_still_stops_the_start() -> None:
    with pytest.raises(ValueError, match="no_such_flag"):
        resolve_feature_flags({FEATURES_ENV_VAR: "no_such_flag"})


def test_no_removed_flag_is_still_defined() -> None:
    assert RETIRED_FLAGS.isdisjoint(feature.value for feature in Feature)
