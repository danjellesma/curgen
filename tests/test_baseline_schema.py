"""``baseline:`` accepts only what the director can create, with safe defaults."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from curgen.scenario import BaselineConfig, BaselineResource, WastePattern


def test_defaults() -> None:
    """An entry that names only its kind is one new, running, untagged resource."""
    resource = BaselineResource(service="ec2")
    assert (resource.count, resource.age_days, resource.state) == (1, 0, "running")
    assert resource.tags == {}
    assert BaselineConfig() == BaselineConfig(resources=[], waste=[])


def test_unsupported_kinds_are_rejected() -> None:
    with pytest.raises(ValidationError, match="Invalid service 'nonexistent'"):
        BaselineResource(service="nonexistent")
    # A service CURGen does model elsewhere: the message says how to create it instead.
    with pytest.raises(ValidationError, match="'eks' is not yet supported.*scripted_events"):
        BaselineResource(service="eks")
    with pytest.raises(ValidationError, match="Invalid waste type"):
        WastePattern(type="old_snapshots")


@pytest.mark.parametrize("field", [{"count": 0}, {"age_days": -1}])
def test_bounds(field: dict[str, int]) -> None:
    (name,) = field
    with pytest.raises(ValidationError, match=name):
        BaselineResource(service="ec2", **field)
    with pytest.raises(ValidationError, match=name):
        WastePattern(type="stopped_instances", **field)


def test_misspelled_section_is_rejected() -> None:
    """``resource:`` for ``resources:`` would otherwise drop the whole estate."""
    with pytest.raises(ValidationError, match="resource"):
        BaselineConfig.model_validate({"resource": [{"service": "ec2"}]})
