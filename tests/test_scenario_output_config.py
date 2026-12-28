"""The ``output:`` section's defaults and limits.

The defaults decide which files every scenario without an ``output:`` section writes.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from curgen.scenario import (
    CUROutputConfig,
    FocusOutputConfig,
    OutputConfig,
    normalize_focus_versions,
)


def test_defaults() -> None:
    """Hourly zstd CUR 2.0 with ground truth; every other output is opt-in."""
    config = OutputConfig()
    assert config.cur.compression == "zstd"
    assert config.cur.aggregation_enabled is False
    assert config.cur.hourly_window_days == 7
    assert config.cur.granularity == "hourly"
    assert config.ground_truth_enabled is True
    assert config.focus.compression == "zstd"
    assert config.focus_enabled is False
    assert config.focus_versions == ["1.5"]
    assert config.focus_granularity == "hourly"
    assert config.split_cost_allocation is False


@pytest.mark.parametrize(
    "fields",
    [
        {"focus_versions": ["1.4"]},
        {"focus_granularity": "daily"},
        {"focus": {"compression": "snappy"}},
        {"split_cost_allocation": True},
    ],
)
def test_focus_and_aggregation_are_never_turned_on_by_another_setting(
    fields: dict[str, Any],
) -> None:
    config = OutputConfig(**fields)
    assert config.focus_enabled is False
    assert config.cur.aggregation_enabled is False


def test_focus_versions_are_deduplicated_and_ordered() -> None:
    """The scenario field and the CLI override share these rules."""
    assert OutputConfig(focus_versions=["1.5", "1.4", "1.5"]).focus_versions == ["1.4", "1.5"]
    assert normalize_focus_versions(["1.5", "1.4", "1.5"]) == ["1.4", "1.5"]


@pytest.mark.parametrize(
    ("versions", "message"),
    [(["1.3"], "supported: 1.2, 1.4, 1.5"), ([], "at least one FOCUS version")],
)
def test_bad_focus_versions_are_rejected(versions: list[str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        OutputConfig(focus_versions=versions)
    with pytest.raises(ValueError, match=message):
        normalize_focus_versions(versions)


def test_unknown_granularity_and_codec_are_rejected() -> None:
    """An unknown codec must not get as far as the Parquet writer, hours into a run."""
    with pytest.raises(ValidationError, match="focus_granularity"):
        OutputConfig.model_validate({"focus_granularity": "weekly"})
    with pytest.raises(ValidationError, match="granularity"):
        OutputConfig.model_validate({"cur": {"granularity": "weekly"}})
    with pytest.raises(ValidationError, match="compression"):
        CUROutputConfig.model_validate({"compression": "lzo"})
    with pytest.raises(ValidationError, match="focus.compression"):
        OutputConfig.model_validate({"focus": {"compression": "lzo"}})
    assert CUROutputConfig(compression="snappy").compression == "snappy"
    assert FocusOutputConfig(compression="snappy").compression == "snappy"


def test_hourly_window_days_bounds() -> None:
    for days in (1, 30):
        assert CUROutputConfig(hourly_window_days=days).hourly_window_days == days
    for days in (0, 31):
        with pytest.raises(ValidationError, match="hourly_window_days"):
            CUROutputConfig(hourly_window_days=days)
