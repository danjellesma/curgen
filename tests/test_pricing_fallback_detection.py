"""Tests for pricing fallback *detection*, not just warning text.

`tests/test_pricing_fallback_warnings.py` already covers the "does a warning
get logged" question for a handful of hand-picked exception paths. This file
covers the newer contract added on top of that: `PricingLoader._lookup`
distinguishes region-absent / key-absent from "found", records every such
event exactly once via `PricingLoader.fallbacks` / `fallback_count`, and does
so correctly even when `functools.lru_cache` would otherwise skip re-running
the lookup that would have logged it.

Most tests here fail outright against the pre-`_lookup` pricing.py (verified
by running this file against `git show a09bc7e:src/curgen/pricing.py`): the
old code either didn't warn at all for these silent `.get(key, default)`
sites (EBS gp3, S3 region-absent) or had no `fallbacks`/`fallback_count` API
at all, so every test touching those properties raises `AttributeError`. The
one exception is `test_price_matches_pre_change_default`, which intentionally
also passes on the old code -- it's a "no price may change" regression guard,
not a detection test.
"""

from __future__ import annotations

import logging
import tempfile
import threading
from pathlib import Path

import pytest

from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import load_scenario

GOLDEN_SCENARIO = (
    Path(__file__).parent.parent / "scenarios" / "teaching" / "cost_change_detection.yaml"
)


@pytest.fixture
def loader() -> PricingLoader:
    return PricingLoader()


class TestEbsRegionAbsentFallback:
    """EBS gp3 in a region that has no EBS data at all."""

    def test_warns_and_is_recorded(
        self, loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING):
            price = loader.get_ebs_hourly_price("gp3", 100, region="xx-nowhere-1")

        assert "Pricing fallback:" in caplog.text
        assert loader.fallback_count == 1
        assert loader.fallbacks == [("ebs", "xx-nowhere-1", "gp3.gb_month_price")]
        # Fallback is the new us-east-1 gp3 rate: 100GB / 730h * $0.08/GB-mo.
        assert price == pytest.approx((100 / 730.0) * 0.08)

    def test_price_matches_new_default(self, loader: PricingLoader) -> None:
        """The fallback reflects the 2026-11 offer, not the old carried-over rate."""
        price = loader.get_ebs_hourly_price("gp3", 100, region="xx-nowhere-1")
        assert price == pytest.approx(0.08 * 100 / 730.0)


class TestS3RegionAbsentFallback:
    def test_s3_standard_in_absent_region_is_recorded(
        self, loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING):
            price = loader.get_s3_hourly_price("STANDARD", 1000.0, region="xx-nowhere-1")

        assert "Pricing fallback:" in caplog.text
        assert ("s3", "xx-nowhere-1", "storage.STANDARD.per_gb_month") in loader.fallbacks
        assert loader.fallback_count == 1
        assert price == pytest.approx((1000.0 / 730.0) * 0.023)


class TestEc2TypoFallback:
    def test_typo_instance_type_is_recorded(
        self, loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING):
            price = loader.get_hourly_price("ec2", "us-east-1", "m5.larg")

        assert "Pricing fallback:" in caplog.text
        assert loader.fallback_count == 1
        assert loader.fallbacks[0][0] == "ec2"
        assert loader.fallbacks[0][1] == "us-east-1"
        assert "m5.larg" in loader.fallbacks[0][2]
        assert price == 0.10


class TestRegionAbsentVsKeyAbsent:
    """_lookup must distinguish "region has no data at all" from "region
    exists but this specific key is missing" -- they're different bugs (a
    whole region never priced vs. one typo'd/new key) and the warning should
    say which.
    """

    def test_ebs_absent_region_reports_region_absent(
        self, loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING):
            loader.get_ebs_hourly_price("gp3", 100, region="xx-nowhere-1")
        assert "region absent" in caplog.text

    def test_ec2_typo_reports_key_absent(
        self, loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING):
            loader.get_hourly_price("ec2", "us-east-1", "m5.larg")
        assert "key absent" in caplog.text
        assert "m5.larg" in caplog.text


class TestNoFalsePositives:
    """A fully-priced us-east-1 lookup across every service (including
    secondary branches: spot, asymmetric, websocket, provisioned, io1, gp3
    with iops/throughput, request/transfer tiers, dedicated master) must
    record nothing. If any of these ever go nonzero, it's either a genuine
    pricing-data gap (fix pricing/aws_pricing.json) or a false positive in
    _lookup (fix the helper) -- never something to silence here.
    """

    def test_known_lookups_record_no_fallbacks(self, loader: PricingLoader) -> None:
        loader.get_hourly_price("ec2", "us-east-1", "m5.large")

        loader.get_ebs_hourly_price("gp3", 100, iops=4000, throughput=200, region="us-east-1")
        loader.get_ebs_hourly_price("io1", 100, iops=1000, region="us-east-1")

        loader.get_rds_hourly_price(
            engine="mysql",
            db_instance_class="db.t3.micro",
            allocated_storage=20,
            storage_type="gp2",
            region="us-east-1",
        )
        loader.get_rds_hourly_price(
            engine="postgres",
            db_instance_class="db.m5.large",
            allocated_storage=100,
            storage_type="io1",
            iops=2000,
            region="us-east-1",
        )

        loader.get_s3_hourly_price(
            "STANDARD",
            100.0,
            region="us-east-1",
            put_requests=1000,
            get_requests=1000,
            data_transfer_gb=50.0,
        )

        loader.get_lambda_hourly_price(memory_mb=128, region="us-east-1")
        loader.get_dynamodb_hourly_price(billing_mode="PAY_PER_REQUEST", region="us-east-1")
        loader.get_dynamodb_hourly_price(
            billing_mode="PROVISIONED",
            read_capacity_units=5,
            write_capacity_units=5,
            region="us-east-1",
        )

        loader.get_elb_hourly_price(lb_type="application", region="us-east-1", lcu_hours=10.0)
        loader.get_elb_hourly_price(lb_type="network", region="us-east-1", lcu_hours=10.0)
        loader.get_elb_hourly_price(lb_type="gateway", region="us-east-1", lcu_hours=10.0)

        loader.get_eks_cluster_hourly_price(region="us-east-1")
        loader.get_eks_nodegroup_hourly_price(
            instance_types=["t3.medium"], desired_size=2, region="us-east-1"
        )

        loader.get_ecs_fargate_hourly_price(cpu="256", memory="512", region="us-east-1")

        loader.get_opensearch_hourly_price(
            instance_type="m5.large.search",
            instance_count=2,
            ebs_volume_size=100,
            region="us-east-1",
            dedicated_master_enabled=True,
            dedicated_master_type="m5.large.search",
            dedicated_master_count=3,
        )

        loader.get_elasticache_hourly_price(
            node_type="cache.t3.micro", engine="redis", num_nodes=2, region="us-east-1"
        )
        loader.get_redshift_hourly_price(
            node_type="dc2.large", number_of_nodes=2, region="us-east-1"
        )

        loader.get_sqs_hourly_price(
            fifo_queue=False, monthly_requests=1_000_000, region="us-east-1"
        )
        loader.get_sqs_hourly_price(fifo_queue=True, monthly_requests=1_000_000, region="us-east-1")

        loader.get_sns_hourly_price(monthly_notifications=1_000_000, region="us-east-1")
        loader.get_sns_hourly_price(
            monthly_notifications=1_000_000, region="us-east-1", fifo_topic=True
        )

        loader.get_natgateway_hourly_price(data_processed_gb=100.0, region="us-east-1")
        loader.get_cloudwatchlogs_hourly_price(
            stored_gb=100.0, ingested_gb_per_month=50.0, region="us-east-1"
        )

        loader.get_cloudfront_hourly_price(
            monthly_requests=1_000_000, data_transfer_gb=100.0, region="us-east-1"
        )
        # Push data transfer well past the first 10TB tier so the upper tiers get read too.
        loader.get_cloudfront_hourly_price(
            monthly_requests=1_000_000, data_transfer_gb=20 * 1024 * 1024, region="us-east-1"
        )

        loader.get_kms_hourly_price(
            key_spec="SYMMETRIC_DEFAULT", monthly_requests=100_000, region="us-east-1"
        )
        loader.get_kms_hourly_price(
            key_spec="RSA_2048", monthly_requests=100_000, region="us-east-1"
        )

        loader.get_apigateway_hourly_price(
            api_type="REST", monthly_requests=1_000_000, region="us-east-1"
        )
        loader.get_apigateway_hourly_price(
            api_type="HTTP", monthly_requests=1_000_000, region="us-east-1"
        )
        loader.get_apigateway_hourly_price(
            api_type="WEBSOCKET", monthly_requests=1_000_000, region="us-east-1"
        )

        loader.get_secretsmanager_hourly_price(monthly_api_calls=100_000, region="us-east-1")

        assert loader.fallback_count == 0, f"Unexpected fallbacks: {loader.fallbacks}"
        assert loader.fallbacks == []

    def test_golden_scenario_records_no_fallbacks(self) -> None:
        """The committed golden scenario is entirely us-east-1 with full pricing
        coverage. If this ever goes nonzero, it's either a genuine pricing-data
        gap (fix the JSON) or a false positive in _lookup (fix the helper) --
        never something to silence in the test.
        """
        scenario = load_scenario(str(GOLDEN_SCENARIO))
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp)
            director = FluxDirector(
                scenario=scenario,
                output_dir=output_dir,
                scenario_path=str(GOLDEN_SCENARIO),
            )
            director.add_observer(
                CUR2Observer(
                    output_dir=output_dir,
                    world_state=director.world,
                    pricing_loader=director.pricing_loader,
                    interval_ledger=director.interval_ledger,
                    scenario=scenario,
                )
            )
            director.add_observer(
                GroundTruthObserver(
                    output_dir=output_dir,
                    world_state=director.world,
                    pricing_loader=director.pricing_loader,
                )
            )
            director.run()

            assert director.pricing_loader.fallback_count == 0, (
                f"Unexpected pricing fallbacks in golden scenario: "
                f"{director.pricing_loader.fallbacks}"
            )


class TestOmittedKeysResolveToFallbacks:
    """Every key the artifact omits deliberately must resolve to a fallback.

    These are data gaps the offer does not fill (a missing meter or a
    licence-excluded row), not loader bugs. The fallback is what keeps a run
    going; the recorded key is how ``--strict`` surfaces it.
    """

    def test_s3_deep_archive_storage_falls_back(self, loader: PricingLoader) -> None:
        price = loader.get_s3_hourly_price("DEEP_ARCHIVE", 1000.0, region="us-east-1")
        assert price > 0
        assert (
            "s3",
            "us-east-1",
            "storage.DEEP_ARCHIVE.per_gb_month",
        ) in loader.fallbacks

    def test_ecs_fargate_spot_falls_back(self, loader: PricingLoader) -> None:
        price = loader.get_ecs_fargate_hourly_price(
            cpu="256", memory="512", region="us-east-1", spot=True
        )
        assert price > 0
        assert ("ecs", "us-east-1", "fargate_spot.cpu_per_vcpu_hour") in loader.fallbacks
        assert ("ecs", "us-east-1", "fargate_spot.memory_per_gb_hour") in loader.fallbacks

    def test_sns_fifo_in_govcloud_falls_back(self, loader: PricingLoader) -> None:
        price = loader.get_sns_hourly_price(
            monthly_notifications=1_000_000, region="us-gov-east-1", fifo_topic=True
        )
        assert price > 0
        assert ("sns", "us-gov-east-1", "publish.fifo_per_million") in loader.fallbacks

    def test_sns_standard_in_govcloud_does_not_fall_back(self, loader: PricingLoader) -> None:
        price = loader.get_sns_hourly_price(
            monthly_notifications=1_000_000, region="us-gov-east-1", fifo_topic=False
        )
        assert price > 0
        assert loader.fallback_count == 0


class TestWarnsOnceDespiteDifferentCacheKeys:
    """Two DIFFERENT lru_cache keys that resolve to the SAME missing pricing
    key must still warn only once -- this is what actually exercises dedup,
    since identical arguments would just hit the cache and never re-run
    _price_ebs_uncached at all.
    """

    def test_same_key_path_different_call_args_warns_once(
        self, loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING):
            loader.get_ebs_hourly_price("gp3", 100, region="xx-nowhere-1")
            loader.get_ebs_hourly_price("gp3", 200, region="xx-nowhere-1")

        assert loader.fallback_count == 1
        assert caplog.text.count("Pricing fallback:") == 1


class TestTwoInstancesDoNotShareFallbackState:
    """The caching trap: pricing methods are memoized via a per-instance
    functools.lru_cache built in __init__ (bound to that instance's own
    _price_*_uncached methods), so two PricingLoader instances never share a
    cache. Fallback recording must be equally per-instance: a second loader
    in the same process (e.g. a second FluxDirector run) must independently
    see and record its own fallback, not inherit a "no cache miss" from a
    module/class-level cache.
    """

    def test_two_loaders_each_record_independently(self) -> None:
        loader_a = PricingLoader()
        loader_b = PricingLoader()

        loader_a.get_ebs_hourly_price("gp3", 100, region="xx-nowhere-1")
        assert loader_a.fallback_count == 1
        assert loader_b.fallback_count == 0

        loader_b.get_ebs_hourly_price("gp3", 100, region="xx-nowhere-1")
        assert loader_b.fallback_count == 1
        assert loader_a.fallback_count == 1

        assert loader_a.fallbacks == loader_b.fallbacks

    def test_two_flux_director_runs_each_get_their_own_pricing_loader(self) -> None:
        """FluxDirector constructs its own PricingLoader per instance
        (director/core.py), so two runs in one process never share fallback
        state through the director either.
        """
        scenario = load_scenario(str(GOLDEN_SCENARIO))
        with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
            director_a = FluxDirector(
                scenario=scenario, output_dir=Path(tmp_a), scenario_path=str(GOLDEN_SCENARIO)
            )
            director_b = FluxDirector(
                scenario=scenario, output_dir=Path(tmp_b), scenario_path=str(GOLDEN_SCENARIO)
            )
            assert director_a.pricing_loader is not director_b.pricing_loader

            director_a.pricing_loader.get_ebs_hourly_price("gp3", 100, region="xx-nowhere-1")
            assert director_a.pricing_loader.fallback_count == 1
            assert director_b.pricing_loader.fallback_count == 0


class TestFallbackLockIsThreadSafe:
    """A loader shared across threads must not double-count or crash when
    several threads hit the same fallback at once.
    """

    def test_concurrent_identical_fallback_is_recorded_once(self, loader: PricingLoader) -> None:
        def hit() -> None:
            loader.get_ebs_hourly_price("gp3", 100, region="xx-nowhere-1")

        threads = [threading.Thread(target=hit) for _ in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert loader.fallback_count == 1
