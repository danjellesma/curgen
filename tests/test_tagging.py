"""Tests for the tagging realism policy, projector and selector isolation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from curgen.billing_interval import IntervalLedger
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import EC2Resource, Resource, ResourceState
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import AccountConfig, SimulationConfig, load_scenario
from curgen.tagging import (
    PROTECTED_TAG_KEYS,
    TaggingPolicyConfig,
    TaggingProjector,
    is_protected_tag_key,
    resolve_tagging_policy,
)

PROJECT_ROOT = Path(__file__).parent.parent


def _simulation(start: datetime = datetime(2024, 1, 1, 0, 0, 0)) -> SimulationConfig:
    """Build a minimal simulation config for projector tests."""
    return SimulationConfig(
        start_date=start,
        duration_hours=48,
        accounts=[AccountConfig(id="111122223333", name="tagging", regions=["us-east-1"])],
    )


def _resource(
    resource_id: str = "i-tag-test",
    tags: dict[str, str] | None = None,
) -> Resource:
    """Build a minimal canonical-tagged resource."""
    return Resource(
        id=resource_id,
        resource_type="ec2",
        account_id="111122223333",
        region="us-east-1",
        state=ResourceState.RUNNING,
        created_at=datetime(2024, 1, 1),
        tags=dict(tags or {}),
    )


def _projector(
    policy: TaggingPolicyConfig,
    *,
    seed: int = 42,
    start: datetime = datetime(2024, 1, 1, 0, 0, 0),
) -> TaggingProjector:
    """Build a projector for a policy."""
    return TaggingProjector(policy=policy, seed=seed, simulation=_simulation(start))


class TestTaggingPolicyConfig:
    """Schema validation for tagging_policy."""

    def test_valid_full_policy(self) -> None:
        """All declared knobs validate together."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment", "Owner"],
            default_tags={"Owner": "platform", "ManagedBy": "curgen"},
            untagged_share=0.1,
            missing_key_rate=0.2,
            key_variants={"Environment": ["env", "ENV"]},
            key_variant_share=0.3,
            value_case_variant_share=0.4,
            activation_days={"Environment": 7, "Owner": 0},
        )
        assert policy.required_tags == ["Environment", "Owner"]
        assert policy.activation_days == {"Environment": 7, "Owner": 0}

    def test_production_realistic_full_loads(self) -> None:
        """The bundled production scenario declares required + default tags only."""
        scenario = load_scenario(str(PROJECT_ROOT / "scenarios" / "production_realistic_full.yaml"))
        assert isinstance(scenario.tagging_policy, TaggingPolicyConfig)
        assert "Environment" in scenario.tagging_policy.required_tags
        assert scenario.tagging_policy.default_tags["ManagedBy"] == "CURGen"
        projector = resolve_tagging_policy(scenario)
        assert projector is not None
        assert projector.policy is scenario.tagging_policy

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("untagged_share", -0.1),
            ("untagged_share", 1.1),
            ("missing_key_rate", -0.1),
            ("missing_key_rate", 1.1),
            ("key_variant_share", -0.1),
            ("key_variant_share", 1.1),
            ("value_case_variant_share", -0.1),
            ("value_case_variant_share", 1.1),
        ],
    )
    def test_share_out_of_range_rejected(self, field: str, value: float) -> None:
        """Every probability must be within [0, 1]."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(**{field: value})  # type: ignore[arg-type]

    def test_extra_field_rejected(self) -> None:
        """Unknown policy keys fail loudly rather than being ignored."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig.model_validate({"required_tags": ["Environment"], "typo": 1})

    def test_duplicate_required_tags_rejected(self) -> None:
        """A repeated required key is ambiguous and rejected."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(required_tags=["Environment", "Environment"])

    @pytest.mark.parametrize("key", ["Name", "ecs-cluster", "_cpu"])
    def test_protected_required_tag_rejected(self, key: str) -> None:
        """Protected keys cannot be policy targets."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(required_tags=[key])

    @pytest.mark.parametrize("key", ["Name", "ecs-cluster", "_memory"])
    def test_protected_default_tag_rejected(self, key: str) -> None:
        """Defaults cannot try to fill protected keys."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(default_tags={key: "x"})

    def test_protected_variant_rejected(self) -> None:
        """A variant cannot rename a policy key to a protected spelling."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(key_variants={"Environment": ["Name"]})

    def test_variant_equals_own_canonical_rejected(self) -> None:
        """A variant equal to its own canonical spelling is not a variant."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(key_variants={"Environment": ["Environment"]})

    def test_variant_collides_with_other_canonical_rejected(self) -> None:
        """A variant cannot collide with any canonical key in the policy."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(
                required_tags=["Team"],
                key_variants={"Environment": ["Team"]},
            )

    def test_variant_collides_with_key_variants_canonical_rejected(self) -> None:
        """Union of required, default and key_variants keys is protected from variants."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(
                key_variants={"Environment": ["Owner"], "Owner": ["owner"]},
            )

    def test_duplicate_variant_within_list_rejected(self) -> None:
        """A list cannot repeat a spelling."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(key_variants={"Environment": ["env", "env"]})

    def test_duplicate_variant_across_lists_rejected(self) -> None:
        """Variant spellings are unique across the whole policy."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(
                key_variants={"Environment": ["env"], "CostCenter": ["env"]},
            )

    def test_empty_variant_list_rejected(self) -> None:
        """A listed canonical key must advertise at least one spelling."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(key_variants={"Environment": []})

    def test_key_variant_share_without_variants_rejected(self) -> None:
        """A nonzero variant share cannot silently no-op."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(key_variant_share=0.5)

    def test_activation_key_must_be_required(self) -> None:
        """Activation only applies to cost-allocation required keys."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(
                required_tags=["Environment"],
                activation_days={"Owner": 1},
            )

    def test_activation_negative_days_rejected(self) -> None:
        """Activation days cannot be negative."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(
                required_tags=["Environment"],
                activation_days={"Environment": -1},
            )

    def test_protected_activation_key_rejected(self) -> None:
        """Protected keys never appear in activation gates."""
        with pytest.raises(ValidationError):
            TaggingPolicyConfig(
                required_tags=["Name"],
                activation_days={"Name": 1},
            )


class TestProjectorSemantics:
    """Projection behavior and metadata."""

    def test_protected_predicate(self) -> None:
        """Underscore keys and the named platform keys are protected."""
        assert frozenset({"Name", "ecs-cluster"}) == PROTECTED_TAG_KEYS
        for key in ("Name", "ecs-cluster", "_cpu", "_memory", "_anything"):
            assert is_protected_tag_key(key)
        for key in ("Environment", "env", "Team"):
            assert not is_protected_tag_key(key)

    def test_untagged_share_one_drops_non_protected_tags(self) -> None:
        """An untagged resource keeps only Name/ecs-cluster and internal plumbing."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment"],
            default_tags={"Owner": "default-owner"},
            untagged_share=1.0,
        )
        projector = _projector(policy)
        resource = _resource(
            tags={
                "Name": "web",
                "ecs-cluster": "cluster-1",
                "_cpu": "512",
                "Environment": "prod",
                "Team": "platform",
            },
        )
        original = dict(resource.tags)

        projected = projector.project_tags(resource, datetime(2024, 1, 1))
        assert projected == {
            "Name": "web",
            "ecs-cluster": "cluster-1",
            "_cpu": "512",
        }
        assert resource.tags == original

        entry = projector.tag_truth_entry(resource)
        assert entry["canonical_tags"] == {
            "Name": "web",
            "ecs-cluster": "cluster-1",
            "Environment": "prod",
            "Team": "platform",
        }
        assert entry["true_allocation"] == {"Environment": "prod"}
        assert entry["projected"] == {
            "untagged": True,
            "dropped_keys": ["Environment", "Team"],
            "key_spellings": {},
            "value_cases": {},
        }

    def test_missing_key_drops_required_and_default_does_not_resurrect(self) -> None:
        """A dropped required key stays absent even when a default names it."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment", "Owner"],
            default_tags={
                "Environment": "fallback",
                "Owner": "owner-default",
                "CostCenter": "cc",
            },
            missing_key_rate=1.0,
        )
        projector = _projector(policy)
        resource = _resource(tags={"Environment": "prod", "Team": "x", "_cpu": "256"})

        projected = projector.project_tags(resource, datetime(2024, 1, 1))
        assert projected["Owner"] == "owner-default"
        assert projected["CostCenter"] == "cc"
        assert "Environment" not in projected
        assert projected["Team"] == "x"
        assert projected["_cpu"] == "256"
        assert resource.tags == {"Environment": "prod", "Team": "x", "_cpu": "256"}

        entry = projector.tag_truth_entry(resource)
        assert entry["true_allocation"] == {"Environment": "prod", "Owner": None}
        assert entry["projected"] == {
            "untagged": False,
            "dropped_keys": ["Environment"],
            "key_spellings": {},
            "value_cases": {},
        }

    def test_empty_string_required_tag_kept_in_true_allocation(self) -> None:
        """A canonically present empty value is truth, not a missing key."""
        projector = _projector(
            TaggingPolicyConfig(
                required_tags=["Environment"],
                default_tags={"Environment": "fallback"},
            )
        )
        resource = _resource(tags={"Environment": ""})
        assert projector.tag_truth_entry(resource)["true_allocation"] == {"Environment": ""}
        assert projector.project_tags(resource, datetime(2024, 1, 1))["Environment"] == ""

    def test_defaults_fill_missing_keys_with_null_true_allocation(self) -> None:
        """Default-filled tags are projection-only and not canonical truth."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment"],
            default_tags={"Environment": "default-env", "ManagedBy": "curgen"},
        )
        projector = _projector(policy)
        resource = _resource(tags={"Team": "platform"})

        projected = projector.project_tags(resource, datetime(2024, 1, 1))
        assert projected == {
            "Environment": "default-env",
            "ManagedBy": "curgen",
            "Team": "platform",
        }
        entry = projector.tag_truth_entry(resource)
        assert entry["true_allocation"] == {"Environment": None}
        assert entry["projected"]["dropped_keys"] == []
        assert entry["projected"]["untagged"] is False

    def test_key_variants_rename_deterministically(self) -> None:
        """Every resource gets one of its key's declared spellings."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment"],
            key_variants={"Environment": ["env", "ENV", "environment"]},
            key_variant_share=1.0,
        )
        projector = _projector(policy)
        variants = {"env", "ENV", "environment"}
        for index in range(10):
            resource = _resource(
                resource_id=f"i-variant-{index}",
                tags={"Environment": "prod", "Team": "platform"},
            )
            projected = projector.project_tags(resource, datetime(2024, 1, 1))
            assert "Environment" not in projected
            shown_keys = [key for key in variants if key in projected]
            assert len(shown_keys) == 1
            assert projected["Team"] == "platform"
            entry = projector.tag_truth_entry(resource)
            projected_meta = entry["projected"]
            assert isinstance(projected_meta, dict)
            key_spellings = projected_meta["key_spellings"]
            assert isinstance(key_spellings, dict)
            assert key_spellings["Environment"] == shown_keys[0]

    def test_key_variant_applies_to_default_filled_key(self) -> None:
        """A default value can still be shown under a variant spelling."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment"],
            default_tags={"Environment": "prod"},
            key_variants={"Environment": ["env"]},
            key_variant_share=1.0,
        )
        projector = _projector(policy)
        resource = _resource(tags={})
        projected = projector.project_tags(resource, datetime(2024, 1, 1))
        assert projected == {"env": "prod"}
        entry = projector.tag_truth_entry(resource)
        assert entry["true_allocation"] == {"Environment": None}
        projected_meta = entry["projected"]
        assert isinstance(projected_meta, dict)
        assert projected_meta["key_spellings"] == {"Environment": "env"}

    def test_value_case_variants_change_values_deterministically(self) -> None:
        """Values re-case to a different lower/upper/title form, skipping protected keys."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment"],
            value_case_variant_share=1.0,
        )
        projector = _projector(policy)
        resource = _resource(
            tags={
                "Environment": "production",
                "Owner": "Team Lead",
                "Numeric": "123",
                "Name": "My App",
                "ecs-cluster": "cluster-one",
                "_cpu": "512",
            },
        )
        projected = projector.project_tags(resource, datetime(2024, 1, 1))
        assert projected["Environment"] in {"PRODUCTION", "Production"}
        assert projected["Owner"] in {"team lead", "TEAM LEAD"}
        assert projected["Numeric"] == "123"
        assert projected["Name"] == "My App"
        assert projected["ecs-cluster"] == "cluster-one"
        assert projected["_cpu"] == "512"

        entry = projector.tag_truth_entry(resource)
        projected_meta = entry["projected"]
        assert isinstance(projected_meta, dict)
        assert projected_meta["value_cases"] == {
            "Environment": projected["Environment"],
            "Owner": projected["Owner"],
        }
        canonical = entry["canonical_tags"]
        assert isinstance(canonical, dict)
        assert canonical["Environment"] == "production"

    def test_protected_keys_survive_all_knobs(self) -> None:
        """Name/ecs-cluster/underscore tags are never altered or dropped."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment", "Owner"],
            default_tags={"CostCenter": "cc"},
            missing_key_rate=1.0,
            key_variants={"Environment": ["env"]},
            key_variant_share=1.0,
            value_case_variant_share=1.0,
        )
        projector = _projector(policy)
        resource = _resource(
            tags={
                "Name": "My App",
                "ecs-cluster": "cluster-one",
                "_cpu": "512",
                "_memory": "1024",
                "Environment": "Prod",
                "Owner": "Team",
            },
        )
        projected = projector.project_tags(resource, datetime(2024, 1, 1))
        assert projected["Name"] == "My App"
        assert projected["ecs-cluster"] == "cluster-one"
        assert projected["_cpu"] == "512"
        assert projected["_memory"] == "1024"
        assert "Environment" not in projected
        assert "Owner" not in projected
        assert projected["CostCenter"] in {"CC", "Cc"}
        assert "env" not in projected

    def test_variant_collision_skips_existing_resource_key(self) -> None:
        """A variant already present on the resource is skipped for another spelling."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment"],
            key_variants={"Environment": ["env", "Env"]},
            key_variant_share=1.0,
        )
        projector = _projector(policy)
        resource = _resource(tags={"Environment": "prod", "env": "legacy"})
        projected = projector.project_tags(resource, datetime(2024, 1, 1))
        assert projected == {"Env": "prod", "env": "legacy"}
        assert resource.tags == {"Environment": "prod", "env": "legacy"}

        entry = projector.tag_truth_entry(resource)
        projected_meta = entry["projected"]
        assert isinstance(projected_meta, dict)
        assert projected_meta["key_spellings"] == {"Environment": "Env"}
        assert projected_meta["value_cases"] == {}

    def test_variant_collision_falls_back_to_canonical_spelling(self) -> None:
        """With no eligible variant, keep the canonical key and leave the literal tag."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment"],
            key_variants={"Environment": ["env"]},
            key_variant_share=1.0,
        )
        projector = _projector(policy)
        resource = _resource(tags={"Environment": "prod", "env": "legacy"})
        projected = projector.project_tags(resource, datetime(2024, 1, 1))
        assert projected == {"Environment": "prod", "env": "legacy"}

        entry = projector.tag_truth_entry(resource)
        projected_meta = entry["projected"]
        assert isinstance(projected_meta, dict)
        assert projected_meta["key_spellings"] == {}

    @pytest.mark.parametrize(
        ("variants", "derived_key", "expected_spellings"),
        [
            (["env", "Env"], "Env", {"Environment": "Env"}),
            (["env"], "Environment", {}),
        ],
    )
    def test_activation_collision_removes_only_derived_key(
        self,
        variants: list[str],
        derived_key: str,
        expected_spellings: dict[str, str],
    ) -> None:
        """Activation never removes an unrelated literal tag matching a variant."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment"],
            key_variants={"Environment": variants},
            key_variant_share=1.0,
            value_case_variant_share=1.0,
            activation_days={"Environment": 1},
        )
        projector = _projector(policy)
        resource = _resource(tags={"Environment": "prod", "env": "legacy"})
        before = datetime(2024, 1, 1, 12, 0, 0)
        boundary = datetime(2024, 1, 2, 0, 0, 0)

        projected_before = projector.project_tags(resource, before)
        projected_after = projector.project_tags(resource, boundary)
        assert set(projected_before) == {"env"}
        assert projected_before["env"] != "legacy"
        assert derived_key not in projected_before
        assert projected_after["env"] == projected_before["env"]
        assert projected_after[derived_key] != "prod"
        assert resource.tags == {"Environment": "prod", "env": "legacy"}

        entry = projector.tag_truth_entry(resource)
        projected_meta = entry["projected"]
        assert isinstance(projected_meta, dict)
        assert projected_meta["key_spellings"] == expected_spellings
        assert projected_meta["value_cases"] == {
            "Environment": projected_after[derived_key],
            "env": projected_after["env"],
        }

    def test_activation_before_and_at_boundary(self) -> None:
        """A gated key is absent strictly before the UTC-midnight boundary and present at it."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment"],
            activation_days={"Environment": 1},
        )
        projector = _projector(policy)
        resource = _resource(tags={"Environment": "prod", "Team": "platform"})
        before = datetime(2024, 1, 1, 23, 59, 59)
        boundary = datetime(2024, 1, 2, 0, 0, 0)
        after = datetime(2024, 1, 2, 0, 0, 1)

        assert projector.activation_timestamp("Environment") == boundary
        assert projector.latest_activation_boundary(before) is None
        assert projector.latest_activation_boundary(boundary) == boundary
        assert projector.latest_activation_boundary(datetime(2024, 1, 3)) == boundary

        assert "Environment" not in projector.project_tags(resource, before)
        assert projector.project_tags(resource, before)["Team"] == "platform"
        assert projector.project_tags(resource, boundary)["Environment"] == "prod"
        assert projector.project_tags(resource, after)["Environment"] == "prod"

        entry = projector.tag_truth_entry(resource)
        assert entry["activation"] == {"Environment": "2024-01-02T00:00:00"}
        assert entry["projected"]["dropped_keys"] == []  # type: ignore[index]

    def test_activation_removes_default_and_variant_before_boundary(self) -> None:
        """Before activation the key is absent even under defaults and variants."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment"],
            default_tags={"Environment": "prod"},
            key_variants={"Environment": ["env", "ENV"]},
            key_variant_share=1.0,
            value_case_variant_share=1.0,
            activation_days={"Environment": 2},
        )
        projector = _projector(policy)
        resource = _resource(tags={})
        before = datetime(2024, 1, 2, 12, 0, 0)
        boundary = datetime(2024, 1, 3, 0, 0, 0)

        assert projector.project_tags(resource, before) == {}
        after = projector.project_tags(resource, boundary)
        assert len(after) == 1
        shown_key = next(iter(after))
        assert shown_key in {"env", "ENV"}
        assert after[shown_key] in {"PROD", "Prod"}
        assert projector.tag_truth_entry(resource)["activation"] == {
            "Environment": "2024-01-03T00:00:00"
        }

    def test_aware_scenario_boundaries_are_utc_aware(self) -> None:
        """Aware scenarios get UTC-aware boundaries derived from the UTC start date."""
        start = datetime(2024, 1, 1, 23, 30, tzinfo=timezone(timedelta(hours=-5)))
        policy = TaggingPolicyConfig(
            required_tags=["Environment"],
            activation_days={"Environment": 1},
        )
        projector = _projector(policy, start=start)
        # 2024-01-01T23:30-05:00 is 2024-01-02T04:30Z, so day + 1 is Jan 3 UTC midnight.
        expected = datetime(2024, 1, 3, tzinfo=UTC)
        assert projector.activation_timestamp("Environment") == expected
        entry = projector.tag_truth_entry(_resource(tags={"Environment": "prod"}))
        assert entry["activation"] == {"Environment": expected.isoformat()}

    def test_projector_deterministic_same_seed(self) -> None:
        """All knobs together project identically for the same seed and inputs."""
        policy = TaggingPolicyConfig(
            required_tags=["Environment", "Owner"],
            default_tags={"Owner": "default-owner", "CostCenter": "cc"},
            untagged_share=0.2,
            missing_key_rate=0.3,
            key_variants={"Environment": ["env", "ENV"]},
            key_variant_share=0.5,
            value_case_variant_share=0.5,
            activation_days={"Environment": 1},
        )
        first = _projector(policy, seed=7)
        second = _projector(policy, seed=7)
        ts = datetime(2024, 1, 3, 12, 0, 0)
        for index in range(8):
            resource = _resource(
                resource_id=f"i-det-{index}",
                tags={"Environment": "prod", "Owner": "team", "Team": "platform"},
            )
            assert first.project_tags(resource, ts) == second.project_tags(resource, ts)
            assert first.tag_truth_entry(resource) == second.tag_truth_entry(resource)

    def test_truth_document_sorted_by_resource_id(self) -> None:
        """The tag truth document lists resources sorted by ID with schema version."""
        policy = TaggingPolicyConfig(required_tags=["Environment"])
        projector = _projector(policy)
        resources = [
            _resource(resource_id="i-z", tags={"Environment": "prod"}),
            _resource(resource_id="i-a", tags={"Environment": "dev"}),
            _resource(resource_id="i-m", tags={"Environment": "stage"}),
        ]
        document = projector.tag_truth_document(resources)
        assert document["schema_version"] == 1
        assert document["tagging_policy"] == policy.model_dump(mode="json")
        entries = document["resources"]
        assert isinstance(entries, list)
        assert [entry["resource_id"] for entry in entries] == ["i-a", "i-m", "i-z"]


class TestActivationLedgerSplits:
    """Ledger close paths split exact spans at activation boundaries."""

    @staticmethod
    def _activation_policy() -> TaggingPolicyConfig:
        return TaggingPolicyConfig(
            required_tags=["Environment"],
            activation_days={"Environment": 1},
        )

    @staticmethod
    def _ec2(resource_id: str, tags: dict[str, str]) -> EC2Resource:
        return EC2Resource(
            id=resource_id,
            resource_type="ec2",
            account_id="111122223333",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 1),
            tags=dict(tags),
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 1),
        )

    def test_record_change_after_boundary_splits_and_returns_last_piece(self) -> None:
        start = datetime(2024, 1, 1, 23, 45)
        boundary = datetime(2024, 1, 2, 0, 0)
        changed_at = datetime(2024, 1, 2, 1, 0)
        projector = _projector(self._activation_policy(), start=start)
        ledger = IntervalLedger(tag_projector=projector)
        resource = _resource("i-change", {"Environment": "prod"})

        assert ledger.record_change(resource, start) is None
        resource.tags = {"Environment": "prod", "Team": "platform"}
        closed = ledger.record_change(resource, changed_at)

        pieces = ledger.closed_intervals
        assert len(pieces) == 2
        assert (pieces[0].start_time, pieces[0].end_time) == (start, boundary)
        assert "Environment" not in dict(pieces[0].tags)
        assert (pieces[1].start_time, pieces[1].end_time) == (boundary, changed_at)
        assert dict(pieces[1].tags)["Environment"] == "prod"
        assert "Team" not in dict(pieces[1].tags)
        assert closed == pieces[-1]
        assert closed is not None and closed.end_time == changed_at
        active = ledger.active_intervals[resource.id]
        assert active.start_time == changed_at
        assert dict(active.tags)["Team"] == "platform"
        assert active.tag_snapshot == tuple(sorted(resource.tags.items()))

    def test_record_demand_change_after_boundary_splits_and_projects_new_active(self) -> None:
        start = datetime(2024, 1, 1, 23, 45)
        boundary = datetime(2024, 1, 2, 0, 0)
        changed_at = datetime(2024, 1, 2, 1, 0)
        projector = _projector(self._activation_policy(), start=start)
        ledger = IntervalLedger(tag_projector=projector)
        resource = self._ec2("i-demand", {"Environment": "prod"})

        ledger.record_change(resource, start)
        resource.instance_type = "t3.small"
        closed = ledger.record_demand_change(resource, changed_at)

        pieces = ledger.closed_intervals
        assert len(pieces) == 2
        assert (pieces[0].start_time, pieces[0].end_time) == (start, boundary)
        assert "Environment" not in dict(pieces[0].tags)
        assert (pieces[1].start_time, pieces[1].end_time) == (boundary, changed_at)
        assert dict(pieces[1].tags)["Environment"] == "prod"
        assert closed == pieces[-1]
        active = ledger.active_intervals[resource.id]
        assert active.start_time == changed_at
        assert active.key[3] == "t3.small"
        assert dict(active.tags)["Environment"] == "prod"
        assert active.tag_snapshot == tuple(sorted(resource.tags.items()))

    def test_close_interval_and_close_all_split_but_merge_unchanged_tags(self) -> None:
        start = datetime(2024, 1, 1, 23, 45)
        boundary = datetime(2024, 1, 2, 0, 0)
        end = datetime(2024, 1, 2, 1, 0)
        projector = _projector(self._activation_policy(), start=start)

        ledger = IntervalLedger(tag_projector=projector)
        resource = _resource("i-close", {"Environment": "prod", "Team": "platform"})
        ledger.record_change(resource, start)
        closed = ledger.close_interval(resource.id, end)
        pieces = ledger.closed_intervals
        assert len(pieces) == 2
        assert (pieces[0].start_time, pieces[0].end_time) == (start, boundary)
        assert (pieces[1].start_time, pieces[1].end_time) == (boundary, end)
        assert closed == pieces[-1]
        assert dict(pieces[0].tags) == {"Team": "platform"}
        assert dict(pieces[1].tags) == {"Environment": "prod", "Team": "platform"}
        assert ledger.active_intervals == {}

        unchanged_ledger = IntervalLedger(tag_projector=projector)
        unchanged = _resource("i-unchanged", {"Team": "platform"})
        unchanged_ledger.record_change(unchanged, start)
        closed_all = unchanged_ledger.close_all(end)
        assert len(closed_all) == 1
        assert (closed_all[0].start_time, closed_all[0].end_time) == (start, end)
        assert dict(closed_all[0].tags) == {"Team": "platform"}

        split_ledger = IntervalLedger(tag_projector=projector)
        split_resource = _resource("i-all", {"Environment": "prod"})
        split_ledger.record_change(split_resource, start)
        split_closed = split_ledger.close_all(end)
        assert len(split_closed) == 2
        assert len(split_ledger.closed_intervals) == 2
        assert split_closed[-1].end_time == end


SELECTOR_SCENARIO = """
scenario_name: "Tagging selector test"
version: "1.0"
company: "Tagging Co"
seed: 11

simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 4
  accounts:
    - {id: '111122223333', name: tagging, regions: [us-east-1]}

tagging_policy:
  required_tags: [Environment]
  key_variants:
    Environment: [env]
  key_variant_share: 1.0
  value_case_variant_share: 1.0

scripted_events:
  - hour: 0
    action: launch_instances
    count: 1
    instance_type: t3.micro
    tags: {Environment: production, Application: web}
  - hour: 0
    action: launch_instances
    count: 1
    instance_type: t3.micro
    tags: {Environment: staging, Application: web}
  - hour: 1
    action: modify_tags
    selector: "tag:Environment=production"
    count: 1
    tags: {CostCenter: allocated}
"""


class TestSelectorIsolation:
    """Selectors and canonical tags are unaffected by projected spelling/case."""

    def test_scripted_tag_selector_targets_canonical_tag(self, tmp_path: Path) -> None:
        scenario_path = tmp_path / "selector.yaml"
        scenario_path.write_text(SELECTOR_SCENARIO, encoding="utf-8")
        scenario = load_scenario(str(scenario_path))
        output_dir = tmp_path / "out"
        director = FluxDirector(scenario=scenario, output_dir=output_dir)
        director.add_observer(
            CUR2Observer(
                output_dir=output_dir,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                interval_ledger=director.interval_ledger,
                scenario=scenario,
                commitment_ledger=director.commitment_ledger,
            )
        )
        director.run()

        resources = director.world.get_all_resources()
        assert len(resources) == 2
        prod = [
            resource for resource in resources if resource.tags.get("Environment") == "production"
        ]
        staging = [
            resource for resource in resources if resource.tags.get("Environment") == "staging"
        ]
        assert len(prod) == 1 and len(staging) == 1
        prod_resource = prod[0]
        staging_resource = staging[0]
        assert prod_resource.tags["CostCenter"] == "allocated"
        assert "CostCenter" not in staging_resource.tags
        assert "env" not in prod_resource.tags
        assert prod_resource.tags["Environment"] == "production"
        assert director.zero_match_events == []
        assert director.refused_actions == []

        table = read_cur2_table(
            output_dir,
            columns=[
                "line_item_resource_id",
                "line_item_product_code",
                "resource_tags",
                "tags",
            ],
        )
        prod_tag_maps: list[dict[str, str]] = []
        for resource_id, product, resource_tags, tags in zip(
            table.column("line_item_resource_id").to_pylist(),
            table.column("line_item_product_code").to_pylist(),
            table.column("resource_tags").to_pylist(),
            table.column("tags").to_pylist(),
            strict=True,
        ):
            if resource_id != prod_resource.id or product != "AmazonEC2":
                continue
            assert "user_Environment" not in dict(resource_tags or [])
            assert "resourceTags/Environment" not in dict(tags or [])
            tag_map = dict(resource_tags or [])
            prod_tag_maps.append(tag_map)
            assert tag_map["user_env"] in {"PRODUCTION", "Production"}
            assert dict(tags or [])["resourceTags/env"] == tag_map["user_env"]
        assert prod_tag_maps, "expected at least one CUR row for the production instance"
