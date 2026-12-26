"""Tag key spelling in CUR 2.0's ``resource_tags`` and ``tags`` columns."""

from __future__ import annotations

import pytest

from curgen.observers.cur2 import _tag_column_entries, _tag_column_key


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("Environment", "user_environment"),
        ("CostCenter", "user_cost_center"),
        ("cost-center", "user_cost_center"),
        ("Cost Center", "user_cost_center"),
        ("app.kubernetes.io/name", "user_app_kubernetes_io_name"),
        ("env", "user_env"),
        ("aws:eks:cluster-name", "aws_eks_cluster_name"),
        ("aws:ecs:serviceName", "aws_ecs_service_name"),
    ],
)
def test_resource_tags_names_are_normalized(key: str, expected: str) -> None:
    assert _tag_column_key("user_", key) == expected


def test_combined_tags_column_keeps_keys_verbatim() -> None:
    assert _tag_column_key("resourceTags/", "Cost Center") == "resourceTags/Cost Center"


def test_names_that_collide_keep_one_value() -> None:
    tags = [("CostCenter", "a"), ("cost-center", "b"), ("env", "prod")]
    assert _tag_column_entries("user_", tags) == [("user_cost_center", "a"), ("user_env", "prod")]
    assert len(_tag_column_entries("resourceTags/", tags)) == 3
