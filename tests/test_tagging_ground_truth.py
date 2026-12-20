"""Integration tests for projected tags in CUR output and ground truth."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import ScenarioConfig, load_scenario
from curgen.tagging import resolve_tagging_policy

PROJECT_ROOT = Path(__file__).parent.parent
ACCOUNT_ID = "111122223333"
CLUSTER = "kelp-ecs"


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _run(
    scenario: ScenarioConfig,
    output_dir: Path,
    *,
    with_ground_truth: bool = True,
) -> FluxDirector:
    """Run a scenario with CUR and optionally ground truth observers."""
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
    if with_ground_truth:
        director.add_observer(
            GroundTruthObserver(
                output_dir=output_dir,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                commitment_ledger=director.commitment_ledger,
                tagging_policy=resolve_tagging_policy(scenario),
            )
        )
    director.run()
    return director


def _policy_scenario(
    policy_block: str,
    events: str,
    duration_hours: int = 48,
    start_date: str = "2024-01-01T00:00:00",
) -> str:
    return f"""
scenario_name: "Tagging integration"
version: "1.0"
company: "Tagging Co"
seed: 17

simulation:
  start_date: "{start_date}"
  duration_hours: {duration_hours}
  accounts:
    - {{id: '{ACCOUNT_ID}', name: tagging, regions: [us-east-1]}}

{policy_block}

scripted_events:
{events}
"""


ACTIVATION_EVENTS = """
  - hour: 0
    action: launch_instances
    count: 1
    instance_type: t3.micro
    tags: {Environment: prod}
"""

ACTIVATION_POLICY = """
tagging_policy:
  required_tags: [Environment]
  activation_days:
    Environment: 1
"""


class TestActivationInCur:
    """CUR rows before and after the activation boundary differ in tags."""

    def test_rows_split_at_activation_boundary(self, tmp_path: Path) -> None:
        scenario_path = _write(
            tmp_path,
            "activation.yaml",
            _policy_scenario(ACTIVATION_POLICY, ACTIVATION_EVENTS, duration_hours=48),
        )
        scenario = load_scenario(str(scenario_path))
        output_dir = tmp_path / "run"
        _run(scenario, output_dir, with_ground_truth=False)

        table = read_cur2_table(
            output_dir,
            columns=[
                "line_item_usage_start_date",
                "line_item_resource_id",
                "line_item_product_code",
                "resource_tags",
                "tags",
            ],
        )
        starts = table.column("line_item_usage_start_date").to_pylist()
        products = table.column("line_item_product_code").to_pylist()
        resource_tags_col = table.column("resource_tags").to_pylist()
        tags_col = table.column("tags").to_pylist()

        pre_rows = 0
        post_rows = 0
        for start, product, resource_tags, tags in zip(
            starts, products, resource_tags_col, tags_col, strict=True
        ):
            if product != "AmazonEC2":
                continue
            assert isinstance(start, datetime)
            usage_date = start.astimezone(UTC).date() if start.tzinfo else start.date()
            tag_map = dict(resource_tags or [])
            combined = dict(tags or [])
            if usage_date < date(2024, 1, 2):
                pre_rows += 1
                assert "user_Environment" not in tag_map
                assert "resourceTags/Environment" not in combined
            else:
                post_rows += 1
                assert tag_map["user_Environment"] == "prod"
                assert combined["resourceTags/Environment"] == "prod"
        assert pre_rows > 0, "expected CUR rows before the activation date"
        assert post_rows > 0, "expected CUR rows at/after the activation date"

    def test_boundary_between_ticks_splits_at_midnight_without_cost_change(
        self, tmp_path: Path
    ) -> None:
        policy_path = _write(
            tmp_path,
            "offset_policy.yaml",
            _policy_scenario(
                ACTIVATION_POLICY,
                ACTIVATION_EVENTS,
                duration_hours=1,
                start_date="2024-01-01T23:45:00",
            ),
        )
        no_policy_path = _write(
            tmp_path,
            "offset_no_policy.yaml",
            _policy_scenario(
                "",
                ACTIVATION_EVENTS,
                duration_hours=1,
                start_date="2024-01-01T23:45:00",
            ),
        )
        policy_scenario = load_scenario(str(policy_path))
        no_policy_scenario = load_scenario(str(no_policy_path))
        policy_out = tmp_path / "offset_policy"
        no_policy_out = tmp_path / "offset_no_policy"
        _run(policy_scenario, policy_out, with_ground_truth=False)
        _run(no_policy_scenario, no_policy_out, with_ground_truth=False)

        columns = [
            "line_item_usage_start_date",
            "line_item_product_code",
            "line_item_unblended_cost",
            "resource_tags",
            "tags",
        ]
        table = read_cur2_table(policy_out, columns=columns)
        no_policy_table = read_cur2_table(no_policy_out, columns=["line_item_unblended_cost"])
        policy_cost = sum(
            float(cost or 0.0) for cost in table.column("line_item_unblended_cost").to_pylist()
        )
        no_policy_cost = sum(
            float(cost or 0.0)
            for cost in no_policy_table.column("line_item_unblended_cost").to_pylist()
        )
        assert policy_cost > 0.0
        assert policy_cost == pytest.approx(no_policy_cost, rel=1e-9, abs=1e-9)

        boundary = datetime(2024, 1, 2, 0, 0, tzinfo=UTC)
        boundary_rows = 0
        for start, product, resource_tags, tags in zip(
            table.column("line_item_usage_start_date").to_pylist(),
            table.column("line_item_product_code").to_pylist(),
            table.column("resource_tags").to_pylist(),
            table.column("tags").to_pylist(),
            strict=True,
        ):
            if product != "AmazonEC2":
                continue
            assert isinstance(start, datetime)
            start_utc = start.astimezone(UTC) if start.tzinfo else start.replace(tzinfo=UTC)
            tag_map = dict(resource_tags or [])
            combined = dict(tags or [])
            if start_utc < boundary:
                assert "user_Environment" not in tag_map
                assert "resourceTags/Environment" not in combined
            elif start_utc == boundary:
                boundary_rows += 1
                assert tag_map["user_Environment"] == "prod"
                assert combined["resourceTags/Environment"] == "prod"
        assert boundary_rows > 0, "expected the 2024-01-02T00:00Z CUR row"


class TestTagTruthOutput:
    """Ground truth tag_truth.json shape and JSONL invariance."""

    def test_policy_writes_tag_truth_and_jsonl_unchanged(self, tmp_path: Path) -> None:
        events = """
  - hour: 0
    action: launch_instances
    count: 2
    instance_type: t3.micro
    tags: {Environment: prod, Application: web}
"""
        policy = """
tagging_policy:
  required_tags: [Environment]
  default_tags:
    ManagedBy: curgen
  key_variants:
    Environment: [env]
  key_variant_share: 1.0
  value_case_variant_share: 1.0
  activation_days:
    Environment: 1
"""
        policy_path = _write(
            tmp_path, "policy.yaml", _policy_scenario(policy, events, duration_hours=6)
        )
        no_policy_path = _write(
            tmp_path, "no_policy.yaml", _policy_scenario("", events, duration_hours=6)
        )
        policy_scenario = load_scenario(str(policy_path))
        no_policy_scenario = load_scenario(str(no_policy_path))

        policy_out = tmp_path / "policy_out"
        no_policy_out = tmp_path / "no_policy_out"
        policy_director = _run(policy_scenario, policy_out)
        _run(no_policy_scenario, no_policy_out)

        tag_truth_path = policy_out / "ground_truth" / "tag_truth.json"
        assert tag_truth_path.exists()
        assert not (no_policy_out / "ground_truth" / "tag_truth.json").exists()

        document = json.loads(tag_truth_path.read_text(encoding="utf-8"))
        assert set(document) == {"schema_version", "tagging_policy", "resources"}
        assert document["schema_version"] == 1
        assert policy_scenario.tagging_policy is not None
        assert document["tagging_policy"] == policy_scenario.tagging_policy.model_dump(mode="json")
        entries = document["resources"]
        assert isinstance(entries, list)
        resource_ids = [entry["resource_id"] for entry in entries]
        assert resource_ids == sorted(resource_ids)
        assert set(resource_ids) == {
            resource.id for resource in policy_director.world.get_all_resources()
        }
        for entry in entries:
            assert set(entry) == {
                "resource_id",
                "resource_type",
                "account_id",
                "canonical_tags",
                "true_allocation",
                "projected",
                "activation",
            }
            assert entry["canonical_tags"]["Environment"] == "prod"
            assert entry["true_allocation"] == {"Environment": "prod"}
            projected = entry["projected"]
            assert projected["untagged"] is False
            assert projected["dropped_keys"] == []
            assert projected["key_spellings"] == {"Environment": "env"}
            assert set(projected["value_cases"]) == {
                "Environment",
                "Application",
                "ManagedBy",
            }
            assert entry["activation"] == {"Environment": "2024-01-02T00:00:00"}

        policy_jsonl = sorted((policy_out / "ground_truth").glob("*.jsonl"))
        no_policy_jsonl = sorted((no_policy_out / "ground_truth").glob("*.jsonl"))
        assert [p.name for p in policy_jsonl] == [p.name for p in no_policy_jsonl]
        assert policy_jsonl, "expected ground truth JSONL files"
        event_types: set[str] = set()
        for policy_file, no_policy_file in zip(policy_jsonl, no_policy_jsonl, strict=True):
            policy_bytes = policy_file.read_bytes()
            assert policy_bytes == no_policy_file.read_bytes()
            for line in policy_bytes.decode("utf-8").splitlines():
                if line.strip():
                    event_types.add(str(json.loads(line)["event_type"]))
        assert "tag_change" not in event_types
        assert all("tag" not in event_type for event_type in event_types)

    def test_cli_writes_tag_truth_only_with_ground_truth(self, tmp_path: Path) -> None:
        policy = """
tagging_policy:
  required_tags: [Environment]
"""
        events = """
  - hour: 0
    action: launch_instances
    count: 1
    instance_type: t3.micro
    tags: {Environment: prod}
"""
        scenario_path = _write(
            tmp_path, "cli.yaml", _policy_scenario(policy, events, duration_hours=2)
        )

        def run_cli(output_dir: Path, *extra: str) -> Path:
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "curgen.cli",
                    "run",
                    "--scenario",
                    str(scenario_path),
                    "--output",
                    str(output_dir),
                    "--quiet",
                    *extra,
                ],
                capture_output=True,
                text=True,
                cwd=PROJECT_ROOT,
            )
            assert result.returncode == 0, result.stderr
            subdirs = [p for p in output_dir.iterdir() if p.is_dir()]
            assert len(subdirs) == 1
            return subdirs[0]

        with_gt = run_cli(tmp_path / "with_gt")
        tag_truth = with_gt / "ground_truth" / "tag_truth.json"
        assert tag_truth.exists()
        document = json.loads(tag_truth.read_text(encoding="utf-8"))
        assert document["schema_version"] == 1
        assert len(document["resources"]) == 1

        without_gt = run_cli(tmp_path / "without_gt", "--no-ground-truth")
        assert not (without_gt / "ground_truth").exists()


DETERMINISM_POLICY = """
tagging_policy:
  required_tags: [Environment, Owner]
  default_tags:
    Owner: default-owner
    ManagedBy: curgen
  untagged_share: 0.2
  missing_key_rate: 0.3
  key_variants:
    Environment: [env, ENV]
  key_variant_share: 0.5
  value_case_variant_share: 0.5
  activation_days:
    Environment: 1
"""

DETERMINISM_EVENTS = """
  - hour: 0
    action: launch_instances
    count: 4
    instance_type: t3.micro
    tags: {Environment: prod, Owner: team, Team: platform}
"""


class TestTaggingDeterminism:
    """Same scenario and seed produce identical tag truth and CUR tags."""

    def test_same_seed_identical_tag_truth_and_cur_tags(self, tmp_path: Path) -> None:
        scenario_path = _write(
            tmp_path,
            "determinism.yaml",
            _policy_scenario(DETERMINISM_POLICY, DETERMINISM_EVENTS, duration_hours=26),
        )
        scenario = load_scenario(str(scenario_path))
        out1 = tmp_path / "run1"
        out2 = tmp_path / "run2"
        _run(scenario, out1)
        _run(scenario, out2)

        truth1 = (out1 / "ground_truth" / "tag_truth.json").read_bytes()
        truth2 = (out2 / "ground_truth" / "tag_truth.json").read_bytes()
        assert truth1 == truth2

        columns = [
            "line_item_resource_id",
            "line_item_usage_start_date",
            "resource_tags",
            "tags",
        ]
        table1 = read_cur2_table(out1, columns=columns)
        table2 = read_cur2_table(out2, columns=columns)
        assert table1.to_pylist() == table2.to_pylist()


SPLIT_SCENARIO = f"""
scenario_name: "Tagging split cost"
version: "1.0"
company: "Split Co"
seed: 7

simulation:
  start_date: "2026-01-05T00:00:00"
  duration_hours: 4
  accounts:
    - {{id: '{ACCOUNT_ID}', name: split, regions: [us-east-1]}}

tagging_policy:
  required_tags: [team]
  untagged_share: 1.0

baseline:
  resources:
    - {{service: ec2, account_id: '{ACCOUNT_ID}', count: 2, instance_type: m5.xlarge,
       age_days: 30, tags: {{team: platform, ecs-cluster: {CLUSTER}}}}}

scripted_events:
  - {{hour: 0, action: create_ecs_clusters, account_id: '{ACCOUNT_ID}', count: 1,
     cluster_name: {CLUSTER}, tags: {{team: platform}}}}
  - {{hour: 0, action: create_ecs_services, account_id: '{ACCOUNT_ID}', count: 1,
     cluster_name: {CLUSTER}, service_name: web, launch_type: EC2, desired_size: 4,
     cpu: '512', memory: '1024', tags: {{team: platform}}}}

output:
  split_cost_allocation: true
"""


class TestSplitCostWithTaggingPolicy:
    """ECS host discovery still works and split rows carry projected host tags."""

    def test_ecs_split_rows_exist_with_ecs_cluster_preserved(self, tmp_path: Path) -> None:
        scenario_path = _write(tmp_path, "split.yaml", SPLIT_SCENARIO)
        scenario = load_scenario(str(scenario_path))
        output_dir = tmp_path / "split_run"
        _run(scenario, output_dir, with_ground_truth=False)

        table = read_cur2_table(
            output_dir,
            columns=[
                "line_item_product_code",
                "split_line_item_parent_resource_id",
                "resource_tags",
                "line_item_unblended_cost",
            ],
        )
        split_parents: dict[str, dict[str, str]] = {}
        for product, parent, resource_tags, cost in zip(
            table.column("line_item_product_code").to_pylist(),
            table.column("split_line_item_parent_resource_id").to_pylist(),
            table.column("resource_tags").to_pylist(),
            table.column("line_item_unblended_cost").to_pylist(),
            strict=True,
        ):
            if product == "AmazonECS" and parent:
                split_parents[parent] = dict(resource_tags or [])
                assert cost == 0.0
        assert split_parents, "expected AmazonECS split rows"
        for parent, tags in split_parents.items():
            assert parent.startswith("i-"), parent
            assert tags["user_ecs-cluster"] == CLUSTER
            assert "user_team" not in tags
            assert "aws_ecs_cluster_name" in tags
            assert "aws_ecs_service_name" in tags
