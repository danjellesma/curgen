"""FOCUS rendering of a scenario-level EDP or private-pricing discount (issue #18).

A FinOps tool needs a bill where the net cost differs from the public on-demand cost, so it can
reconcile gross to net and tell list, discounted and committed spend apart. FOCUS represents a
negotiated discount the way its Discount Handling appendix asks: as reduced pricing inside the
charge the discount pertains to, never as a separate offsetting row. A discounted charge therefore
carries the net amount in ``BilledCost``, ``ContractedCost`` and ``EffectiveCost`` (and
``ContractedUnitPrice``), while ``ListCost``/``ListUnitPrice`` keep the public price. CUR 2.0 does
the opposite -- gross unblended cost plus a negative ``EdpDiscount``/``PrivateRateDiscount`` line
item -- so the two renderers reconcile on totals, not on per-row ``BilledCost``.

This module pins the FOCUS side end to end through a real director and the committed Parquet: the
two invariants the issue names (``SUM(BilledCost)`` and ``SUM(EffectiveCost)`` each equal
``(1 - p)`` of the undiscounted run), the per-row split, the per-service override, Marketplace
excluded by default and included on request, a run with commitments, a cross-check of the totals
against CUR 2.0, daily granularity rolling the already-net values up, and that a scenario without a
discount renders exactly as it did before discounts existed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest

from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import (
    _FOCUS_DISCOUNT_README,
    _FOCUS_MARKETPLACE_NOT_DISCOUNTED,
    _FOCUS_MARKETPLACE_README,
    _FOCUS_THINNESS_README,
    FocusObserver,
)
from curgen.scenario import ScenarioConfig

ACCOUNT = "123456789012"
REGION = "us-east-1"
TOLERANCE = 1e-6

_LAUNCH = {"hour": 0, "action": "launch_instances", "count": 2, "instance_type": "m5.large"}
_VOLUMES = {
    "hour": 0,
    "action": "create_volumes",
    "count": 2,
    "volume_type": "gp3",
    "size_gb": 100,
}
_SUBSCRIPTION = {
    "name": "observability",
    "product_name": "Acme Observability Pro",
    "seller": "Acme Monitoring, Inc.",
    "hourly_fee": "0.75",
}


def _scenario(
    *,
    duration_hours: int = 4,
    discount: dict[str, Any] | None = None,
    commitments: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    subscriptions: list[dict[str, Any]] | None = None,
) -> ScenarioConfig:
    """Build a one-account scenario from the pieces a discount test varies."""
    raw: dict[str, Any] = {
        "scenario_name": "focus-discounts",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": duration_hours,
            "accounts": [{"id": ACCOUNT, "name": "Prod", "regions": [REGION]}],
        },
        "commitments": commitments or [],
        "scripted_events": events or [],
    }
    if discount is not None:
        raw["discount"] = discount
    if subscriptions is not None:
        raw["marketplace_subscriptions"] = subscriptions
    return ScenarioConfig.model_validate(raw)


def _ri(*, discount_rate: str = "0.25", count: int = 1) -> dict[str, Any]:
    """An EC2 Reserved Instance config, so tests need no bundled commitment pricing."""
    return {
        "type": "reserved_instance",
        "region": REGION,
        "instance_type": "m5.large",
        "count": count,
        "payment_option": "No Upfront",
        "term": "1yr",
        "discount_rate": discount_rate,
        "name": "ri",
    }


def _sp(*, hourly_commitment: str = "0.2", discount_rate: str = "0.1") -> dict[str, Any]:
    """A Compute Savings Plan deliberately larger than the usage it covers."""
    return {
        "type": "savings_plan",
        "offering_type": "ComputeSavingsPlans",
        "hourly_commitment": hourly_commitment,
        "payment_option": "No Upfront",
        "term": "1yr",
        "discount_rate": discount_rate,
        "name": "sp",
    }


def _run(
    tmp_path: Path,
    scenario: ScenarioConfig,
    name: str,
    *,
    with_cur2: bool = False,
    granularity: str | None = None,
) -> Path:
    """Run ``scenario`` with a FOCUS observer, optionally alongside CUR 2.0.

    ``granularity`` overrides the scenario's ``output.focus_granularity``, so a
    test can compare one scenario's hourly and daily renders.
    """
    out = tmp_path / name
    director = FluxDirector(scenario=scenario, output_dir=out)
    if with_cur2:
        director.add_observer(
            CUR2Observer(
                out,
                director.world,
                director.pricing_loader,
                director.interval_ledger,
                scenario,
                commitment_ledger=director.commitment_ledger,
            )
        )
    director.add_observer(
        FocusObserver(
            out,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
            granularity=granularity,
        )
    )
    director.run()
    return out


def _connect() -> duckdb.DuckDBPyConnection:
    """A UTC DuckDB connection."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    return con


def _query(out: Path, sql: str) -> list[tuple[Any, ...]]:
    """Run one query over a run's FOCUS partitions, exposed as ``{f}``."""
    return _query_runs(out, None, sql)


def _query_runs(first: Path, second: Path | None, sql: str) -> list[tuple[Any, ...]]:
    """Run one query over one or two runs' FOCUS partitions.

    ``{f}`` is the first run's Parquet glob, ``{s}`` the second's, so a test can
    join a discounted run against its undiscounted baseline in one statement.
    """
    globs = {
        "f": str(first / "focus" / "data" / "BILLING_PERIOD=*" / "*.parquet"),
        "s": str((second or first) / "focus" / "data" / "BILLING_PERIOD=*" / "*.parquet"),
    }
    con = _connect()
    try:
        return con.execute(sql.format(**globs)).fetchall()
    finally:
        con.close()


def _totals(out: Path) -> tuple[float, float, float]:
    """FOCUS's billed, effective and list totals over one run."""
    ((billed, effective, listed),) = _query(
        out, "SELECT sum(BilledCost), sum(EffectiveCost), sum(ListCost) FROM read_parquet('{f}')"
    )
    return float(billed), float(effective), float(listed)


def _close(got: float, expected: float) -> bool:
    """Whether two cost amounts agree to the pinned ten-decimal cost scale."""
    return abs(got - expected) < TOLERANCE


def _part_totals(out: Path, where: str) -> tuple[float, float, float]:
    """One run's billed, effective and list totals over the rows matching ``where``."""
    ((billed, effective, listed),) = _query(
        out,
        "SELECT sum(BilledCost), sum(EffectiveCost), sum(ListCost) "
        "FROM read_parquet('{f}') WHERE " + where,
    )
    return float(billed), float(effective), float(listed)


def _commitment_effective(out: Path, kind: str) -> float:
    """Effective cost recognized on one commitment family's covered and unused rows."""
    ((value,),) = _query(
        out,
        "SELECT sum(EffectiveCost) FROM read_parquet('{f}') "
        f"WHERE CommitmentDiscountType = '{kind}' AND CommitmentDiscountStatus IS NOT NULL",
    )
    return float(value)


def _commitment_billed(out: Path, kind: str) -> float:
    """Cash paid on one commitment family's purchase rows."""
    ((value,),) = _query(
        out,
        "SELECT sum(BilledCost) FROM read_parquet('{f}') "
        f"WHERE CommitmentDiscountType = '{kind}' AND ChargeCategory = 'Purchase'",
    )
    return float(value)


def _assert_scaled(discounted: Path, baseline: Path, fraction: float) -> None:
    """Assert a discounted run's totals are the baseline's net of ``fraction``.

    ``ListCost`` is the public on-demand amount and never moves; ``BilledCost``
    and ``EffectiveCost`` both fall to ``(1 - fraction)`` of the undiscounted run,
    which is the invariant the issue names.
    """
    base_billed, base_effective, base_list = _totals(baseline)
    billed, effective, listed = _totals(discounted)
    assert _close(billed, base_billed * (1 - fraction)), (billed, base_billed)
    assert _close(effective, base_effective * (1 - fraction)), (effective, base_effective)
    assert _close(listed, base_list), (listed, base_list)


# ---------------------------------------------------------------------------
# One rate over plain usage
# ---------------------------------------------------------------------------


class TestSingleRate:
    """A flat percentage moves each usage row to the reduced price."""

    @pytest.mark.parametrize("fraction", [0.1, 0.25], ids=["ten", "twenty-five"])
    def test_totals_and_row_split(self, tmp_path: Path, fraction: float) -> None:
        discount = {"percent": fraction * 100}
        baseline = _run(tmp_path, _scenario(events=[_LAUNCH]), "baseline")
        discounted = _run(tmp_path, _scenario(events=[_LAUNCH], discount=discount), "discounted")

        _assert_scaled(discounted, baseline, fraction)

        # The charge itself bills the net amount; only the list columns keep the
        # public price, so ``ListCost - BilledCost`` is the saving.
        splits = _query_runs(
            discounted,
            baseline,
            """
            SELECT d.BilledCost, d.ContractedCost, d.EffectiveCost,
                   d.ListCost, d.ListUnitPrice, d.ContractedUnitPrice,
                   b.BilledCost, b.ListUnitPrice
            FROM read_parquet('{f}') d
            JOIN read_parquet('{s}') b
              ON d.ResourceId = b.ResourceId AND d.ChargePeriodStart = b.ChargePeriodStart
             AND d.SkuPriceId = b.SkuPriceId
            WHERE d.ChargeCategory = 'Usage' AND b.ChargeCategory = 'Usage'
            """,
        )
        assert splits
        for (
            billed,
            contracted,
            effective,
            listed,
            list_unit_price,
            contracted_unit_price,
            gross_billed,
            gross_list_unit_price,
        ) in splits:
            assert _close(float(billed), float(gross_billed) * (1 - fraction))
            assert _close(float(contracted), float(billed))
            assert _close(float(effective), float(billed))
            assert _close(float(listed), float(gross_billed))
            assert _close(float(list_unit_price), float(gross_list_unit_price))
            assert _close(
                float(contracted_unit_price), float(gross_list_unit_price) * (1 - fraction)
            )

    def test_no_credit_rows_are_emitted(self, tmp_path: Path) -> None:
        plain = _run(tmp_path, _scenario(events=[_LAUNCH]), "plain")
        discounted = _run(
            tmp_path, _scenario(events=[_LAUNCH], discount={"percent": 10}), "discounted"
        )
        categories = _query(discounted, "SELECT DISTINCT ChargeCategory FROM read_parquet('{f}')")
        assert {row[0] for row in categories} == {"Usage"}

        # One row per billed unit of usage, exactly as without a discount.
        plain_rows, plain_ids = _query(
            plain, "SELECT count(*), count(DISTINCT InvoiceDetailId) FROM read_parquet('{f}')"
        )[0]
        rows, ids = _query(
            discounted, "SELECT count(*), count(DISTINCT InvoiceDetailId) FROM read_parquet('{f}')"
        )[0]
        assert plain_rows > 0
        assert rows == ids == plain_rows == plain_ids

    def test_charge_description_and_identity_are_unchanged(self, tmp_path: Path) -> None:
        plain = _run(tmp_path, _scenario(events=[_LAUNCH]), "plain")
        discounted = _run(
            tmp_path, _scenario(events=[_LAUNCH], discount={"percent": 10}), "discounted"
        )
        pairs = _query_runs(
            discounted,
            plain,
            """
            SELECT d.ResourceId = b.ResourceId, d.ChargeDescription = b.ChargeDescription,
                   d.ServiceName = b.ServiceName, d.SubAccountId = b.SubAccountId,
                   d.ChargePeriodStart = b.ChargePeriodStart,
                   d.InvoiceDetailId = b.InvoiceDetailId,
                   d.Tags IS NOT DISTINCT FROM b.Tags
            FROM read_parquet('{f}') d
            JOIN read_parquet('{s}') b
              ON d.InvoiceDetailId = b.InvoiceDetailId
            """,
        )
        assert pairs
        for row in pairs:
            assert all(row)


# ---------------------------------------------------------------------------
# Per-service overrides
# ---------------------------------------------------------------------------


class TestPerServiceOverride:
    """``discount.services`` replaces the default rate for one service only."""

    @pytest.mark.parametrize(
        ("rate", "factor"),
        [(0, 1.0), (25, 0.75)],
        ids=["excluded", "higher-than-default"],
    )
    def test_override_moves_only_its_own_service(
        self, tmp_path: Path, rate: float, factor: float
    ) -> None:
        events = [_LAUNCH, _VOLUMES]
        baseline = _run(tmp_path, _scenario(events=events), "baseline")
        discounted = _run(
            tmp_path,
            _scenario(events=events, discount={"percent": 10, "services": {"ec2": rate}}),
            "discounted",
        )

        ec2_gross, ebs_gross = (
            float(
                _query(
                    baseline,
                    "SELECT sum(BilledCost) FROM read_parquet('{f}') "
                    f"WHERE ResourceType = '{resource_type}'",
                )[0][0]
            )
            for resource_type in ("ec2", "ebs")
        )
        assert ec2_gross > 0
        assert ebs_gross > 0

        ec2_net, ebs_net = (
            float(
                _query(
                    discounted,
                    "SELECT sum(BilledCost) FROM read_parquet('{f}') "
                    f"WHERE ResourceType = '{resource_type}'",
                )[0][0]
            )
            for resource_type in ("ec2", "ebs")
        )
        assert _close(ec2_net, ec2_gross * factor)
        assert _close(ebs_net, 0.9 * ebs_gross)

        # The list total is untouched, and the only rows that moved are the
        # service's own.
        assert _close(_totals(discounted)[2], _totals(baseline)[2])
        moved = _query(
            discounted,
            "SELECT count(*) FROM read_parquet('{f}') "
            "WHERE ResourceType = 'ec2' AND BilledCost <> ListCost",
        )[0][0]
        assert (moved == 0) is (rate == 0)


# ---------------------------------------------------------------------------
# Marketplace
# ---------------------------------------------------------------------------


class TestMarketplace:
    """Marketplace spend is out of the discount unless the scenario opts it in."""

    def test_excluded_by_default(self, tmp_path: Path) -> None:
        baseline = _run(
            tmp_path, _scenario(events=[_LAUNCH], subscriptions=[_SUBSCRIPTION]), "base"
        )
        discounted = _run(
            tmp_path,
            _scenario(
                events=[_LAUNCH],
                subscriptions=[_SUBSCRIPTION],
                discount={"percent": 10},
            ),
            "discounted",
        )

        # Only the AWS share is discounted: the Marketplace share is untouched,
        # and the public on-demand total never moves.
        for part, factor in (
            ("ServiceProviderName = 'AWS'", 0.9),
            ("ServiceProviderName <> 'AWS'", 1.0),
        ):
            base_billed, base_effective, base_list = _part_totals(baseline, part)
            billed, effective, listed = _part_totals(discounted, part)
            assert base_billed > 0
            assert _close(billed, base_billed * factor), (part, billed, base_billed)
            assert _close(effective, base_effective * factor), (part, effective, base_effective)
            assert _close(listed, base_list), (part, listed, base_list)

    def test_included_when_the_scenario_opts_in(self, tmp_path: Path) -> None:
        baseline = _run(
            tmp_path, _scenario(events=[_LAUNCH], subscriptions=[_SUBSCRIPTION]), "base"
        )
        discounted = _run(
            tmp_path,
            _scenario(
                events=[_LAUNCH],
                subscriptions=[_SUBSCRIPTION],
                discount={"percent": 10, "include_marketplace": True},
            ),
            "discounted",
        )

        marketplace_gross = float(
            _query(
                baseline,
                "SELECT sum(BilledCost) FROM read_parquet('{f}') "
                "WHERE ServiceProviderName <> 'AWS'",
            )[0][0]
        )
        marketplace_net = float(
            _query(
                discounted,
                "SELECT sum(BilledCost) FROM read_parquet('{f}') "
                "WHERE ServiceProviderName <> 'AWS'",
            )[0][0]
        )
        assert marketplace_gross > 0
        assert _close(marketplace_net, 0.9 * marketplace_gross)
        _assert_scaled(discounted, baseline, 0.1)

        # The caveat has to say so, because its default claim is the opposite.
        readme = (discounted / "focus" / "README.md").read_text(encoding="utf-8")
        assert "opt Marketplace into its discount" in readme

    @pytest.mark.parametrize(
        "discount",
        [None, {"percent": 10}],
        ids=["no-discount-block", "discount-without-marketplace"],
    )
    def test_readme_keeps_the_pre_discount_text_when_marketplace_is_not_discounted(
        self, tmp_path: Path, discount: dict[str, Any] | None
    ) -> None:
        """A scenario that leaves Marketplace out writes the caveat it always did.

        The closing paragraph is spliced into the Marketplace template, so an
        extra newline on either side would leave the file ending in a blank line
        even though nothing is discounted. Both shapes are pinned: no `discount`
        block at all, and a `discount` block that does not opt Marketplace in.
        """
        out = _run(
            tmp_path,
            _scenario(events=[_LAUNCH], subscriptions=[_SUBSCRIPTION], discount=discount),
            "run",
        )
        readme = (out / "focus" / "README.md").read_text(encoding="utf-8")
        base = (_FOCUS_THINNESS_README if discount is None else _FOCUS_DISCOUNT_README).format(
            versions="v1.5"
        )
        assert readme == base + _FOCUS_MARKETPLACE_README.format(
            closing=_FOCUS_MARKETPLACE_NOT_DISCOUNTED
        )
        assert readme.endswith("is not amortized.\n")
        assert not readme.endswith("\n\n")


# ---------------------------------------------------------------------------
# Commitments
# ---------------------------------------------------------------------------


class TestCommitments:
    """A commitment and a discount compose: both cost bases fall by the rate."""

    @pytest.mark.parametrize(
        "commitments", [[_ri()], [_sp()]], ids=["reserved-instance", "savings-plan"]
    )
    def test_totals_fall_by_the_rate_and_no_rows_are_added(
        self, tmp_path: Path, commitments: list[dict[str, Any]]
    ) -> None:
        baseline = _run(tmp_path, _scenario(events=[_LAUNCH], commitments=commitments), "baseline")
        discounted = _run(
            tmp_path,
            _scenario(events=[_LAUNCH], commitments=commitments, discount={"percent": 10}),
            "discounted",
        )

        _assert_scaled(discounted, baseline, 0.1)

        plain_rows, plain_ids = _query(
            baseline, "SELECT count(*), count(DISTINCT InvoiceDetailId) FROM read_parquet('{f}')"
        )[0]
        rows, ids = _query(
            discounted, "SELECT count(*), count(DISTINCT InvoiceDetailId) FROM read_parquet('{f}')"
        )[0]
        assert rows == ids == plain_rows == plain_ids

        # A charge that bills nothing -- usage a commitment covered, unused
        # commitment -- still bills nothing, and its effective cost is net of the
        # rate rather than left at the amortized gross.
        zero_billed = _query(
            discounted,
            "SELECT count(*) FROM read_parquet('{f}') WHERE BilledCost = 0",
        )[0][0]
        assert zero_billed

    def test_unused_commitment_effective_cost_is_net_of_the_rate(self, tmp_path: Path) -> None:
        commitments = [_sp(hourly_commitment="0.2")]
        baseline = _run(tmp_path, _scenario(events=[_LAUNCH], commitments=commitments), "baseline")
        discounted = _run(
            tmp_path,
            _scenario(events=[_LAUNCH], commitments=commitments, discount={"percent": 10}),
            "discounted",
        )
        gross_billed, gross_effective = _query(
            baseline,
            "SELECT sum(BilledCost), sum(EffectiveCost) FROM read_parquet('{f}') "
            "WHERE CommitmentDiscountStatus = 'Unused'",
        )[0]
        net_billed, net_effective = _query(
            discounted,
            "SELECT sum(BilledCost), sum(EffectiveCost) FROM read_parquet('{f}') "
            "WHERE CommitmentDiscountStatus = 'Unused'",
        )[0]
        assert float(gross_billed) == 0.0
        assert float(net_billed) == 0.0
        assert float(gross_effective) > 0.0
        assert _close(float(net_effective), float(gross_effective) * 0.9)

    def test_covered_usage_takes_the_covering_commitments_rate(self, tmp_path: Path) -> None:
        """A commitment's amortization must scale by its own rate, not the service's.

        The scenario discounts EC2 deeper than the default, and a Compute Savings
        Plan's fee takes the default rate (it is not one service). If covered
        usage used the EC2 rate instead, a plan's covered and unused rows would no
        longer add up to its own net fee.
        """
        commitments = [_ri(), _sp(hourly_commitment="0.3", discount_rate="0.1")]
        baseline = _run(tmp_path, _scenario(events=[_LAUNCH], commitments=commitments), "baseline")
        discounted = _run(
            tmp_path,
            _scenario(
                events=[_LAUNCH],
                commitments=commitments,
                discount={"percent": 6, "services": {"ec2": 10}},
            ),
            "discounted",
        )

        # A reservation prices EC2, so it takes the 10% override; a savings plan
        # spans services, so it takes the 6% default. Both move together across
        # the fee row and the amortization it funds.
        for kind, factor in (("Reserved Instance", 0.90), ("Compute Savings Plan", 0.94)):
            gross_effective = _commitment_effective(baseline, kind)
            net_effective = _commitment_effective(discounted, kind)
            gross_billed = _commitment_billed(baseline, kind)
            net_billed = _commitment_billed(discounted, kind)
            assert gross_effective > 0, kind
            assert gross_billed > 0, kind
            assert _close(net_effective, gross_effective * factor), (
                kind,
                net_effective,
                gross_effective,
            )
            assert _close(net_billed, gross_billed * factor), (kind, net_billed, gross_billed)

        # Uncovered usage keeps the EC2 rate, so the whole run's two cost bases
        # still agree when the commitments are fully amortized.
        assert _close(_totals(discounted)[0], _totals(discounted)[1])


# ---------------------------------------------------------------------------
# Cross-renderer reconciliation
# ---------------------------------------------------------------------------


class TestCrossRendererReconciliation:
    """FOCUS's net totals equal CUR 2.0's cash and net-cash totals."""

    def test_focus_totals_match_cur2_nets(self, tmp_path: Path) -> None:
        events = [_LAUNCH, _VOLUMES]
        out = _run(
            tmp_path,
            _scenario(events=events, discount={"percent": 10}),
            "run",
            with_cur2=True,
        )

        ((focus_billed, focus_effective),) = _query(
            out,
            "SELECT sum(BilledCost), sum(EffectiveCost) FROM read_parquet('{f}')",
        )
        cur_glob = str(out / "cur2" / "data" / "BILLING_PERIOD=*" / "*.parquet")
        con = _connect()
        try:
            gross, net = con.execute(
                "SELECT sum(line_item_unblended_cost), sum(line_item_net_unblended_cost) "
                f"FROM read_parquet('{cur_glob}')"
            ).fetchone()
        finally:
            con.close()

        # CUR 2.0 bills the gross and offsets it with the discount line item, so
        # its cash total is the net the discount produces -- the number FOCUS
        # carries on the charge itself.
        assert _close(float(focus_billed), float(gross))
        assert _close(float(focus_effective), float(net))
        assert _close(float(net), float(gross))


# ---------------------------------------------------------------------------
# Daily granularity
# ---------------------------------------------------------------------------


class TestDailyGranularity:
    """``output.focus_granularity: daily`` rolls up the already-discounted values."""

    @pytest.mark.parametrize(
        "commitments",
        [None, [_sp(hourly_commitment="0.2")]],
        ids=["on-demand", "savings-plan"],
    )
    def test_daily_totals_equal_hourly_totals(
        self, tmp_path: Path, commitments: list[dict[str, Any]] | None
    ) -> None:
        """A daily row sums its hours' net amounts, so the totals cannot drift.

        Daily rendering rolls each UTC day up from rows the renderer already
        discounted, on both the on-demand and the commitment path, so the three
        cost bases have to add up to exactly what the hourly run reported.
        """
        events = [_LAUNCH, _VOLUMES]
        scenario = _scenario(
            duration_hours=26,
            events=events,
            commitments=commitments,
            discount={"percent": 10, "services": {"ebs": 0}},
        )
        hourly = _run(tmp_path, scenario, "hourly", granularity="hourly")
        daily = _run(tmp_path, scenario, "daily", granularity="daily")

        hourly_billed, hourly_effective, hourly_list = _totals(hourly)
        daily_billed, daily_effective, daily_list = _totals(daily)
        assert hourly_billed > 0
        assert _close(daily_billed, hourly_billed), (daily_billed, hourly_billed)
        assert _close(daily_effective, hourly_effective), (daily_effective, hourly_effective)
        assert _close(daily_list, hourly_list), (daily_list, hourly_list)

        # Fewer rows, and the discount still shows on the rows that remain: the
        # EC2 usage is net of the rate while the EBS volumes bill at list.
        hourly_rows, daily_rows = (
            _query(out, "SELECT count(*) FROM read_parquet('{f}')")[0][0] for out in (hourly, daily)
        )
        assert 0 < daily_rows < hourly_rows
        discounted_rows = _query(
            daily,
            "SELECT count(*) FROM read_parquet('{f}') "
            "WHERE ResourceType = 'ec2' AND BilledCost < ListCost",
        )[0][0]
        undiscounted_rows = _query(
            daily,
            "SELECT count(*) FROM read_parquet('{f}') "
            "WHERE ResourceType = 'ebs' AND BilledCost = ListCost",
        )[0][0]
        assert discounted_rows
        assert undiscounted_rows


# ---------------------------------------------------------------------------
# Absent or inert discount
# ---------------------------------------------------------------------------


class TestNoDiscount:
    """A scenario without a discount renders byte-for-byte as it always has."""

    def test_absent_discount_leaves_output_unchanged(self, tmp_path: Path) -> None:
        events = [_LAUNCH, _VOLUMES]
        without = _run(tmp_path, _scenario(events=events), "without")
        inert = _run(tmp_path, _scenario(events=events, discount={"percent": 0}), "inert")

        assert read_focus_table(without).equals(read_focus_table(inert))
        for out in (without, inert):
            readme = (out / "focus" / "README.md").read_text(encoding="utf-8")
            assert readme == _FOCUS_THINNESS_README.format(versions="v1.5")
            assert "A discounted charge" not in readme

        rows = read_focus_table(inert).to_pylist()
        assert rows
        for row in rows:
            assert row["ChargeCategory"] == "Usage"
            assert row["EffectiveCost"] == row["BilledCost"]
            assert row["ContractedCost"] == row["BilledCost"]

    def test_discounted_readme_describes_the_reduced_prices(self, tmp_path: Path) -> None:
        discounted = _run(
            tmp_path, _scenario(events=[_LAUNCH], discount={"percent": 10}), "discounted"
        )
        readme = (discounted / "focus" / "README.md").read_text(encoding="utf-8")
        assert "A discounted charge bills the reduced amount" in readme
        assert "no `Credit` row is emitted" in readme
        assert "negotiated discounts" not in readme
        assert "out of scope" in readme


class TestDeterminism:
    """Declaring a discount never introduces randomness or row-order drift."""

    def test_two_runs_are_identical(self, tmp_path: Path) -> None:
        scenario = _scenario(events=[_LAUNCH], discount={"percent": 10})
        first = _run(tmp_path, scenario, "first")
        second = _run(tmp_path, scenario, "second")
        assert read_focus_table(first).equals(read_focus_table(second))

    def test_rendering_in_tiny_chunks_changes_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Row numbering must survive a discount even at a one-row chunk size."""
        scenario = _scenario(events=[_LAUNCH], discount={"percent": 10})
        whole = _run(tmp_path, scenario, "whole")
        monkeypatch.setattr("curgen.observers.focus._RENDER_CHUNK_ROWS", 1)
        chunked = _run(tmp_path, scenario, "chunked")

        assert read_focus_table(chunked).equals(read_focus_table(whole))
        total, distinct = _query(
            chunked, "SELECT count(*), count(DISTINCT InvoiceDetailId) FROM read_parquet('{f}')"
        )[0]
        assert total == distinct
