"""AWS Cost Categories: the rule engine, its validation, and the labels on a finished bill."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]
import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from curgen.cli import run_simulation
from curgen.cost_categories import (
    CHARGE_TYPES,
    CostCategoryConfig,
    CostCategoryPolicy,
    _concat_maps,
    resolve_cost_categories,
)
from curgen.cur2_files import read_cur2_table
from curgen.focus_files import read_focus_table
from curgen.scenario import ScenarioConfig, load_scenario

PAYER = "200000000000"
MEMBER = "200000000001"
ACCOUNT_NAMES = {PAYER: "Platform Prod", MEMBER: "AI Prod"}
TEACHING = Path(__file__).parent.parent / "scenarios" / "teaching" / "cost_categories.yaml"
MAP_TYPE = pa.map_(pa.string(), pa.string())


def _policy(*categories: dict[str, Any]) -> CostCategoryPolicy:
    configs = tuple(CostCategoryConfig.model_validate(category) for category in categories)
    return CostCategoryPolicy(configs, ACCOUNT_NAMES)


def _rule(value: str, *conditions: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"value": value, "conditions": list(conditions), **extra}


def _category(*rules: dict[str, Any], name: str = "Team", **extra: Any) -> dict[str, Any]:
    return {"name": name, "rules": list(rules), **extra}


# --- One condition at a time ---------------------------------------------------------


@pytest.mark.parametrize(
    ("condition", "matching", "other"),
    [
        ({"dimension": "account", "values": [PAYER]}, {"account": PAYER}, {"account": MEMBER}),
        (
            {"dimension": "account", "operator": "is_not", "values": [PAYER]},
            {"account": MEMBER},
            {"account": PAYER},
        ),
        # Text operators read the account's name, not its ID.
        (
            {"dimension": "account", "operator": "starts_with", "values": ["AI"]},
            {"account": MEMBER},
            {"account": PAYER},
        ),
        (
            {"dimension": "account", "operator": "contains", "values": ["form"]},
            {"account": PAYER},
            {"account": MEMBER},
        ),
        (
            {"dimension": "usage_type", "operator": "ends_with", "values": ["Out-Bytes"]},
            {"usage_type": "DataTransfer-Out-Bytes"},
            {"usage_type": "TimedStorage-ByteHrs"},
        ),
        # Matching is case-sensitive, as in AWS.
        (
            {"dimension": "usage_type", "operator": "contains", "values": ["Bytes"]},
            {"usage_type": "DataTransfer-Out-Bytes"},
            {"usage_type": "datatransfer-out-bytes"},
        ),
        (
            {"dimension": "service_code", "values": ["AmazonS3", "AmazonEC2"]},
            {"service_code": "AmazonEC2"},
            {"service_code": "AmazonRDS"},
        ),
        (
            {"dimension": "region", "operator": "is_not", "values": ["us-east-1"]},
            {"region": "eu-west-1"},
            {"region": "us-east-1"},
        ),
        (
            {"dimension": "billing_entity", "values": ["AWS Marketplace"]},
            {"billing_entity": "AWS Marketplace"},
            {"billing_entity": "AWS"},
        ),
        (
            {"dimension": "charge_type", "values": ["Tax", "Credit"]},
            {"charge_type": "Tax"},
            {"charge_type": "Usage"},
        ),
    ],
)
def test_condition_on_a_column(
    condition: dict[str, Any], matching: dict[str, str], other: dict[str, str]
) -> None:
    policy = _policy(_category(_rule("Hit", condition)))
    assert policy.categorize(matching) == {"Team": "Hit"}
    assert policy.categorize(other) == {}


@pytest.mark.parametrize(
    ("operator", "values", "expected"),
    [
        ("is", ["web"], {"web"}),
        ("is", ["web", "api"], {"web", "api"}),
        # A line item without the tag is not "web" either.
        ("is_not", ["web"], {"api", "WEB", None}),
        ("is_not", ["web", "api"], {"WEB", None}),
        ("contains", ["e"], {"web"}),
        ("starts_with", ["a", "W"], {"api", "WEB"}),
        ("ends_with", ["b"], {"web"}),
        ("absent", [], {None}),
    ],
)
def test_tag_operators(operator: str, values: list[str], expected: set[str | None]) -> None:
    condition = {"dimension": "tag", "key": "app", "operator": operator, "values": values}
    policy = _policy(_category(_rule("Hit", condition)))
    hits = {
        tag
        for tag in ("web", "api", "WEB", None)
        if policy.categorize({}, {} if tag is None else {"app": tag})
    }
    assert hits == expected


def test_match_all_needs_every_condition_and_any_needs_one() -> None:
    conditions = (
        {"dimension": "account", "values": [PAYER]},
        {"dimension": "tag", "key": "app", "values": ["web"]},
    )
    strict = _policy(_category(_rule("Hit", *conditions)))
    loose = _policy(_category(_rule("Hit", *conditions, match="any")))
    both = ({"account": PAYER}, {"app": "web"})
    one = ({"account": MEMBER}, {"app": "web"})
    neither = ({"account": MEMBER}, {"app": "api"})
    assert [bool(strict.categorize(*item)) for item in (both, one, neither)] == [True, False, False]
    assert [bool(loose.categorize(*item)) for item in (both, one, neither)] == [True, True, False]


# --- Rules in order ------------------------------------------------------------------


def test_first_matching_rule_wins_then_the_default() -> None:
    web = _rule("Web", {"dimension": "tag", "key": "app", "values": ["web"]})
    payer = _rule("Payer", {"dimension": "account", "values": [PAYER]})
    item = ({"account": PAYER}, {"app": "web"})
    assert _policy(_category(web, payer)).categorize(*item) == {"Team": "Web"}
    assert _policy(_category(payer, web)).categorize(*item) == {"Team": "Payer"}
    fallback = _policy(_category(web, payer, default_value="Other"))
    assert fallback.categorize({"account": MEMBER}) == {"Team": "Other"}


def test_inherited_values_come_from_the_tag_or_the_account_name() -> None:
    policy = _policy(
        _category(
            {"inherit_from": "tag", "key": "team"},
            {"inherit_from": "account"},
            default_value="Other",
        )
    )
    assert policy.categorize({"account": PAYER}, {"team": "growth"}) == {"Team": "growth"}
    assert policy.categorize({"account": PAYER}) == {"Team": "Platform Prod"}
    assert policy.categorize({"account": "999999999999"}) == {"Team": "Other"}


def test_a_category_can_read_another_declared_after_it() -> None:
    unit = _category(
        _rule("Product", {"dimension": "cost_category", "key": "Team", "values": ["Web"]}),
        _rule(
            "Unlabelled",
            {
                "dimension": "cost_category",
                "key": "Team",
                "operator": "is_not",
                "values": ["Web", "AI"],
            },
        ),
        name="Unit",
        default_value="Research",
    )
    team = _category(
        _rule("Web", {"dimension": "tag", "key": "app", "values": ["web"]}),
        _rule("AI", {"dimension": "tag", "key": "app", "values": ["ai"]}),
    )
    policy = _policy(unit, team)
    # Entries keep the declared order whatever the evaluation order was.
    assert list(policy.categorize({}, {"app": "web"}).items()) == [
        ("Unit", "Product"),
        ("Team", "Web"),
    ]
    assert policy.categorize({}, {"app": "ai"}) == {"Unit": "Research", "Team": "AI"}
    assert policy.categorize({}) == {"Unit": "Unlabelled"}


# --- Validation ----------------------------------------------------------------------

_ANY = {"dimension": "account", "values": [PAYER]}


@pytest.mark.parametrize(
    ("category", "message"),
    [
        (_category(name="Team"), "at least 1 item"),
        (_category(_rule("A", _ANY), name=""), "must be 1 to 50"),
        (_category(_rule("A", _ANY), name="x" * 51), "must be 1 to 50"),
        (_category(_rule("A", _ANY), name=" Team"), "must be 1 to 50"),
        (_category(_rule("A", _ANY), name="Team/Web"), "must be 1 to 50"),
        (_category(_rule("A", _ANY), name="--"), "needs a letter or a digit"),
        (_category(_rule("A&B", _ANY)), "must be 1 to 50"),
        (_category(_rule("A", _ANY), default_value="n/a"), "must be 1 to 50"),
        (_category(_rule("A")), "needs conditions"),
        (_category({"conditions": [_ANY]}), "either a value or inherit_from"),
        (_category({"value": "A", "inherit_from": "account"}), "either a value or inherit_from"),
        (_category({"inherit_from": "tag"}), "names the tag"),
        (_category({"inherit_from": "account", "key": "team"}), "names the tag"),
        (_category(_rule("A", _ANY, key="team")), "names the tag"),
        (_category({"inherit_from": "account", "conditions": [_ANY]}), "takes no conditions"),
        (_category({"inherit_from": "account", "match": "any"}), "takes no conditions"),
        (_category(_rule("A", {"dimension": "tag", "values": ["x"]})), "needs a key"),
        (_category(_rule("A", {**_ANY, "key": "x"})), "does not take a key"),
        (_category(_rule("A", {"dimension": "account"})), "at least one value"),
        (_category(_rule("A", {"dimension": "account", "values": [""]})), "at least one value"),
        (
            _category(_rule("A", {"dimension": "account", "operator": "absent"})),
            "only on the tag dimension",
        ),
        (
            _category(
                _rule("A", {"dimension": "tag", "key": "x", "operator": "absent", "values": ["y"]})
            ),
            "takes no values",
        ),
        (
            _category(
                _rule("A", {"dimension": "region", "operator": "contains", "values": ["us"]})
            ),
            "works only on these dimensions",
        ),
        (
            _category(_rule("A", {"dimension": "charge_type", "values": ["usage"]})),
            "is not one CURGen writes",
        ),
        (
            _category(_rule("A", {"dimension": "region", "values": ["us-east-9"]})),
            "is not one CURGen writes",
        ),
        (_category(_rule("A", {"dimension": "service", "values": ["EC2"]})), "Input should be"),
        (_category(_rule("A", _ANY), split_charge_rules=[]), "Extra inputs"),
    ],
)
def test_a_rule_aws_would_reject_fails_at_load(category: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        CostCategoryConfig.model_validate(category)


def _scenario_dict(*categories: dict[str, Any]) -> dict[str, Any]:
    return {
        "seed": 1,
        "company": "test-company",
        "simulation": {
            "start_date": "2024-01-15T00:00:00",
            "duration_hours": 2,
            "accounts": [{"id": PAYER, "name": "Platform Prod", "regions": ["us-east-1"]}],
        },
        "cost_categories": list(categories),
    }


def _on(name: str) -> dict[str, Any]:
    return _rule("A", {"dimension": "cost_category", "key": name, "values": ["A"]})


@pytest.mark.parametrize(
    ("categories", "message"),
    [
        ([_category(_rule("A", _ANY))] * 2, "declared more than once"),
        (
            [_category(_rule("A", {"dimension": "account", "values": [MEMBER]}))],
            "not a declared account id",
        ),
        ([_category(_on("Missing"))], "which is not declared"),
        ([_category(_on("Team"))], "in a circle: Team -> Team"),
        (
            [_category(_on("B"), name="A"), _category(_on("A"), name="B")],
            "in a circle: A -> B -> A",
        ),
    ],
)
def test_references_that_do_not_resolve_fail_at_load(
    categories: list[dict[str, Any]], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        ScenarioConfig.model_validate(_scenario_dict(*categories))


def test_no_categories_resolves_to_no_policy() -> None:
    assert resolve_cost_categories(ScenarioConfig.model_validate(_scenario_dict())) is None


# --- Map columns ---------------------------------------------------------------------

_MAPS = st.lists(
    st.lists(st.tuples(st.text(max_size=3), st.text(max_size=3)), max_size=3), max_size=8
)


@given(rows=_MAPS, start=st.integers(0, 8), data=st.data())
def test_concat_maps_joins_each_row(
    rows: list[list[tuple[str, str]]], start: int, data: st.DataObject
) -> None:
    others = data.draw(
        st.lists(
            st.lists(st.tuples(st.text(max_size=3), st.text(max_size=3)), max_size=3),
            min_size=len(rows),
            max_size=len(rows),
        )
    )
    # Slices too: a chunk handed over by Arrow need not start at offset zero.
    joined = _concat_maps(
        pa.array(rows, type=MAP_TYPE)[start:], pa.array(others, type=MAP_TYPE)[start:]
    )
    assert joined.to_pylist() == [a + b for a, b in zip(rows, others, strict=True)][start:]


# --- A bill with every kind of row ---------------------------------------------------


def _full_scenario() -> dict[str, Any]:
    """Usage, commitments, Marketplace, discount, credit, refund, tax, Support and splits."""
    return {
        "seed": 7,
        "company": "test-company",
        "simulation": {
            "start_date": "2024-01-30T00:00:00",
            "duration_hours": 72,
            "accounts": [
                {"id": PAYER, "name": "Platform Prod", "regions": ["us-east-1"]},
                {
                    "id": MEMBER,
                    "name": "AI Prod",
                    "regions": ["eu-west-1"],
                    "payer_account_id": PAYER,
                },
            ],
        },
        "cost_categories": [
            {
                "name": "Cost Center",
                "rules": [
                    {"inherit_from": "tag", "key": "CostCenter"},
                    _rule(
                        "EU transfer",
                        {"dimension": "region", "values": ["eu-west-1"]},
                        {"dimension": "usage_type", "operator": "contains", "values": ["Out-"]},
                    ),
                    _rule("AI", {"dimension": "account", "values": [MEMBER]}),
                ],
            },
            # Normalizes to the same key as the category above.
            {
                "name": "CostCenter",
                "default_value": "Loser",
                "rules": [_rule("AI", {"dimension": "account", "values": [MEMBER]})],
            },
            {
                "name": "kind",
                "default_value": "aws",
                "rules": [
                    _rule("saas", {"dimension": "billing_entity", "values": ["AWS Marketplace"]}),
                    _rule("tax", {"dimension": "charge_type", "values": ["Tax"]}),
                ],
            },
        ],
        "commitments": [
            {
                "type": "savings_plan",
                "name": "sp",
                "start_hour": 3,
                "offering_type": "ComputeSavingsPlans",
                "hourly_commitment": "0.08",
                "payment_option": "Partial Upfront",
                "term": "1yr",
                "owner_account_id": PAYER,
                "discount_rate": "0.28",
            },
            {
                "type": "reserved_instance",
                "name": "ri",
                "start_hour": 3,
                "service": "ec2",
                "instance_type": "c5.large",
                "count": 1,
                "payment_option": "Partial Upfront",
                "term": "1yr",
                "owner_account_id": PAYER,
                "region": "us-east-1",
            },
        ],
        "marketplace_subscriptions": [
            {
                "name": "hourly",
                "product_name": "Observability",
                "seller": "Example Inc.",
                "hourly_fee": "0.75",
                "tags": {"CostCenter": "CC-9"},
            },
            {
                "name": "monthly",
                "product_name": "Scanner",
                "seller": "Example LLC",
                "monthly_fee": "100",
            },
        ],
        "discount": {"type": "edp", "percent": 5},
        "credits": [{"name": "promo", "amount": "3"}],
        "refunds": [
            {
                "name": "goodwill",
                "amount": "1",
                "date": "2024-01-31",
                "account_id": PAYER,
                "product_code": "AmazonEC2",
            }
        ],
        "tax": [{"tax_type": "VAT", "rate": "0.2"}],
        "support": {"plan": "business"},
        "output": {"split_cost_allocation": True},
        "scripted_events": [
            {
                "hour": 0,
                "action": "launch_instances",
                "count": 2,
                "instance_type": "m5.large",
                "tags": {"CostCenter": "CC-1", "ecs-cluster": "main"},
            },
            {"hour": 0, "action": "launch_instances", "count": 1, "instance_type": "c5.large"},
            {"hour": 0, "action": "create_ecs_clusters", "cluster_name": "main"},
            {
                "hour": 0,
                "action": "create_s3_buckets",
                "account_id": MEMBER,
                "bucket_name": "eu-downloads",
                "storage_gb": 1000,
                "data_transfer_gb": 5000,
            },
            {
                "hour": 1,
                "action": "create_ecs_services",
                "cluster_name": "main",
                "launch_type": "EC2",
                "service_name": "api",
                "cpu": "256",
                "memory": "512",
            },
            {
                "hour": 20,
                "action": "modify_tags",
                "selector": "instance_type=m5.large",
                "count": 1,
                "tags": {"CostCenter": "CC-2"},
            },
        ],
    }


def _run(tmp_path: Path, scenario: dict[str, Any], name: str, **flags: Any) -> Path:
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump(scenario))
    output = tmp_path / name
    options: dict[str, Any] = {"progress": False, "quiet": True, "focus": True, **flags}
    assert run_simulation(str(path), str(output), **options) == 0
    (run_dir,) = output.iterdir()
    return run_dir


def _expected_labels(row: dict[str, Any]) -> list[tuple[str, str]]:
    """What the full scenario's categories say about one row, worked out by hand."""
    tags = dict(row["tags"])
    member = row["line_item_usage_account_id"] == MEMBER
    labels = []
    if "resourceTags/CostCenter" in tags:
        labels.append(("Cost Center", tags["resourceTags/CostCenter"]))
    elif row["product_region_code"] == "eu-west-1" and "Out-" in (
        row["line_item_usage_type"] or ""
    ):
        labels.append(("Cost Center", "EU transfer"))
    elif member:
        labels.append(("Cost Center", "AI"))
    labels.append(("CostCenter", "AI" if member else "Loser"))
    if row["bill_billing_entity"] == "AWS Marketplace":
        labels.append(("kind", "saas"))
    else:
        labels.append(("kind", "tax" if row["line_item_line_item_type"] == "Tax" else "aws"))
    return labels


@pytest.fixture(scope="module", params=["hourly", "daily"])
def labelled_and_plain(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> tuple[Path, Path]:
    """One run with cost categories and the same run without them."""
    tmp_path = tmp_path_factory.mktemp(f"categories-{request.param}")
    scenario = _full_scenario()
    plain = copy.deepcopy(scenario)
    del plain["cost_categories"]
    return (
        _run(tmp_path, scenario, "labelled", cur_granularity=request.param),
        _run(tmp_path, plain, "plain", cur_granularity=request.param),
    )


def test_every_kind_of_row_is_labelled(labelled_and_plain: tuple[Path, Path]) -> None:
    rows = read_cur2_table(labelled_and_plain[0]).to_pylist()
    seen = {row["line_item_line_item_type"] for row in rows}
    # Everything CURGen writes except the private-rate twin of the EDP discount.
    assert seen == CHARGE_TYPES - {"PrivateRateDiscount"}
    assert any(row["split_line_item_split_usage"] for row in rows)
    assert any((row["line_item_product_code"] or "").startswith("AWSSupport") for row in rows)
    for row in rows:
        expected = _expected_labels(row)
        in_tags = [(k, v) for k, v in row["tags"] if k.startswith("costCategory/")]
        assert in_tags == [(f"costCategory/{name}", value) for name, value in expected]
        # Both category names normalize to ``cost_center``: the first declared one wins.
        normalized: dict[str, str] = {}
        for name, value in expected:
            key = {"Cost Center": "cost_center", "CostCenter": "cost_center"}.get(name, name)
            normalized.setdefault(key, value)
        assert row["cost_category"] == list(normalized.items())
    centers = {dict(row["cost_category"])["cost_center"] for row in rows}
    assert centers == {"CC-1", "CC-2", "CC-9", "EU transfer", "AI", "Loser"}


def test_labels_change_nothing_else(labelled_and_plain: tuple[Path, Path]) -> None:
    labelled, plain = (read_cur2_table(run) for run in labelled_and_plain)
    assert labelled.schema.equals(plain.schema)
    untouched = [name for name in plain.schema.names if name not in ("cost_category", "tags")]
    assert labelled.select(untouched).equals(plain.select(untouched))
    without_labels = [
        [(k, v) for k, v in tags if not k.startswith("costCategory/")]
        for tags in labelled.column("tags").to_pylist()
    ]
    assert without_labels == plain.column("tags").to_pylist()
    assert all(entries == [] for entries in plain.column("cost_category").to_pylist())

    focus_labelled, focus_plain = (read_focus_table(run) for run in labelled_and_plain)
    assert focus_labelled.equals(focus_plain)
    truth = [
        sorted((run / "ground_truth").glob("ground_truth_*.jsonl")) for run in labelled_and_plain
    ]
    assert truth[0] and [p.read_bytes() for p in truth[0]] == [p.read_bytes() for p in truth[1]]


def test_labels_survive_parallel_rendering_and_restatement(tmp_path: Path) -> None:
    scenario = _full_scenario()
    one = read_cur2_table(_run(tmp_path, scenario, "one", jobs=1, focus=False))
    four = read_cur2_table(_run(tmp_path, scenario, "four", jobs=4, focus=False))
    assert one.equals(four)

    restated = _run(tmp_path, scenario, "restated", restated_bill=True, focus=False)
    files = sorted(restated.glob("cur2/**/*.parquet"))
    assert len(files) > 2
    for path in files:
        labels = pa.parquet.read_table(path, columns=["cost_category"]).column(0).to_pylist()
        assert all(dict(entries)["kind"] in {"aws", "saas", "tax"} for entries in labels), path


def test_a_projected_tag_is_what_rules_see(tmp_path: Path) -> None:
    """Rules read the bill, so a tag the tagging policy hides matches nothing."""
    scenario = _full_scenario()
    scenario["tagging_policy"] = {"untagged_share": 1.0}
    rows = read_cur2_table(_run(tmp_path, scenario, "untagged", focus=False)).to_pylist()
    ec2 = [row for row in rows if row["line_item_usage_type"] == "BoxUsage:m5.large"]
    assert ec2
    assert {dict(row["cost_category"])["cost_center"] for row in ec2} == {"Loser"}


def test_teaching_scenario_shows_what_it_says(tmp_path: Path) -> None:
    scenario = load_scenario(TEACHING)
    assert [category.name for category in scenario.cost_categories] == [
        "Team",
        "Cost Type",
        "Business Unit",
        "Project",
    ]
    assert (
        run_simulation(str(TEACHING), str(tmp_path), progress=False, quiet=True, strict=True) == 0
    )
    (run_dir,) = tmp_path.iterdir()
    rows = read_cur2_table(run_dir).to_pylist()
    by_type: dict[str, set[str]] = {}
    for row in rows:
        labels = dict(row["cost_category"])
        by_type.setdefault(row["line_item_line_item_type"], set()).add(labels["cost_type"])
        assert labels["business_unit"] == ("Shared" if labels["team"] == "Platform" else "Product")
        project = dict(row["tags"]).get("resourceTags/project")
        assert labels.get("project") == project
    assert by_type == {
        "Usage": {"Usage", "Data transfer"},
        "SavingsPlanCoveredUsage": {"Commitment"},
        "SavingsPlanNegation": {"Commitment"},
        "SavingsPlanRecurringFee": {"Commitment"},
        "Credit": {"Tax and credits"},
        "Tax": {"Tax and credits"},
    }
