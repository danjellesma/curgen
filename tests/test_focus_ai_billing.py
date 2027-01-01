"""FOCUS 1.5 AI model billing for Amazon Bedrock token charges.

Runs small real scenarios through the director and checks the rendered FOCUS rows:
token pricing in 1,000,000-token blocks, SKU price details by spec version,
commitment-path parity, daily roll-up, EDP discounts, unpriced cache fallbacks
and unknown models.
"""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from curgen.ai_models import MODEL_IDENTITIES, ModelIdentity, model_identity
from curgen.cli import EXIT_STRICT_DIAGNOSTICS, run_simulation
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.observers.focus import FocusObserver
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig
from tests.service_helpers import rates

ACCOUNT = "123456789012"
REGION = "us-east-1"
MILLION = Decimal("1000000")
AI_MODEL_KEYS = frozenset(
    {
        "TokenDirection",
        "TokenCacheAction",
        "ModelDeveloper",
        "ModelFamily",
        "ModelId",
        "ModelVersion",
    }
)

OPUS_RATES = rates(PricingLoader(), "bedrock")["models"]["Anthropic"]["Claude Opus 5.5"]["standard"]

OPUS_EVENT = {
    "hour": 0,
    "action": "create_bedrock_endpoints",
    "endpoint_name": "claude-chat",
    "provider": "Anthropic",
    "model_id": "Claude Opus 5.5",
    "tier": "standard",
    "hourly_input_tokens": 400_000,
    "hourly_output_tokens": 200_000,
    "hourly_cache_read_tokens": 6_000_000,
    "hourly_cache_write_tokens": 600_000,
}

OPUS_EXPECTED: dict[str, tuple[int, Decimal, str, str | None]] = {
    # meter: (raw tokens, block quantity, TokenDirection, TokenCacheAction)
    "Input Tokens": (400_000, Decimal("0.4"), "Input", "Uncached"),
    "Output Tokens": (200_000, Decimal("0.2"), "Output", None),
    "Cache Read Input Tokens": (6_000_000, Decimal("6"), "Input", "Read"),
    "Cache Write Input Tokens": (600_000, Decimal("0.6"), "Input", "Write"),
}

OPUS_RATE_KEYS = {
    "Input Tokens": "input_per_million",
    "Output Tokens": "output_per_million",
    "Cache Read Input Tokens": "cache_read_per_million",
    "Cache Write Input Tokens": "cache_write_per_million",
}


def _scenario(
    events: list[dict[str, Any]],
    *,
    hours: int,
    commitments: list[dict[str, Any]] | None = None,
    discount: dict[str, Any] | None = None,
) -> ScenarioConfig:
    raw: dict[str, Any] = {
        "scenario_name": "focus-ai-billing",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": hours,
            "accounts": [{"id": ACCOUNT, "name": "Production", "regions": [REGION]}],
        },
        "commitments": commitments or [],
        "demand": {"enabled": False},
        "scripted_events": events,
    }
    if discount is not None:
        raw["discount"] = discount
    return ScenarioConfig.model_validate(raw)


def _run(
    tmp_path: Path,
    events: list[dict[str, Any]],
    *,
    name: str = "run",
    hours: int = 2,
    versions: tuple[str, ...] = ("1.5",),
    commitments: list[dict[str, Any]] | None = None,
    discount: dict[str, Any] | None = None,
    granularity: str | None = None,
) -> Path:
    out = tmp_path / name
    out.mkdir(parents=True, exist_ok=True)
    scenario = _scenario(events, hours=hours, commitments=commitments, discount=discount)
    director = FluxDirector(scenario=scenario, output_dir=out)
    director.add_observer(
        FocusObserver(
            out,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
            versions=list(versions),
            granularity=granularity,
        )
    )
    director.run()
    return out


def _rows(out: Path, version: str = "1.5") -> list[dict[str, Any]]:
    return read_focus_table(out, version=version).to_pylist()


def _bedrock_by_meter(out: Path, version: str = "1.5") -> dict[str, dict[str, Any]]:
    rows = [row for row in _rows(out, version) if row["ServiceName"] == "Amazon Bedrock"]
    by_meter = {row["SkuMeter"]: row for row in rows}
    assert len(by_meter) == len(rows), "Bedrock rows should have distinct meters"
    return by_meter


def _decimal(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _details(row: dict[str, Any]) -> dict[str, Any]:
    return json.loads(row["SkuPriceDetails"])


def _ri() -> dict[str, Any]:
    return {
        "type": "reserved_instance",
        "region": REGION,
        "instance_type": "m5.large",
        "count": 1,
        "payment_option": "No Upfront",
        "term": "1yr",
        "discount_rate": "0.25",
        "name": "ai-test-ri",
    }


def _model_rate(provider: str, model: str, key: str) -> Decimal:
    return Decimal(
        str(rates(PricingLoader(), "bedrock")["models"][provider][model]["standard"][key])
    )


class TestAiTokenRows:
    def test_four_rows_carry_exact_meters_units_quantities_and_prices(self, tmp_path: Path) -> None:
        out = _run(tmp_path, [OPUS_EVENT])
        rows = _bedrock_by_meter(out)
        assert set(rows) == set(OPUS_EXPECTED)

        for meter, (tokens, block_quantity, direction, cache_action) in OPUS_EXPECTED.items():
            row = rows[meter]
            block_rate = _model_rate("Anthropic", "Claude Opus 5.5", OPUS_RATE_KEYS[meter])

            assert row["ServiceName"] == "Amazon Bedrock"
            assert row["ServiceCategory"] == "AI and Machine Learning"
            assert row["ServiceSubcategory"] == "Generative AI"
            assert row["SkuMeter"] == meter
            assert row["ConsumedUnit"] == "Tokens"
            assert _decimal(row["ConsumedQuantity"]) == Decimal(tokens)
            assert row["PricingUnit"] == "1000000 Tokens"
            assert _decimal(row["PricingQuantity"]) == block_quantity
            for column in (
                "ListUnitPrice",
                "ContractedUnitPrice",
                "PricingCurrencyListUnitPrice",
                "PricingCurrencyContractedUnitPrice",
            ):
                assert _decimal(row[column]) == block_rate, (meter, column)

            # Cost and quantity identities hold exactly.
            assert _decimal(row["BilledCost"]) == _decimal(row["PricingQuantity"]) * _decimal(
                row["ListUnitPrice"]
            )
            assert _decimal(row["ConsumedQuantity"]) == (_decimal(row["PricingQuantity"]) * MILLION)

            details = _details(row)
            assert details["ModelDeveloper"] == "Anthropic"
            assert details["ModelId"] == "Claude Opus 5.5"
            assert details["ModelFamily"] == "Claude Opus"
            assert details["ModelVersion"] == "5.5"
            assert details["TokenDirection"] == direction
            if cache_action is None:
                assert "TokenCacheAction" not in details
            else:
                assert details["TokenCacheAction"] == cache_action
            assert details["x_Meter"] == meter
            assert details["x_Provider"] == "Anthropic"
            assert details["x_Model"] == "Claude Opus 5.5"
            assert details["x_Tier"] == "standard"
            assert details["x_Region"] == REGION

        assert len({row["SkuId"] for row in rows.values()}) == 4
        assert len({row["SkuPriceId"] for row in rows.values()}) == 4

    def test_output_row_never_carries_token_cache_action(self, tmp_path: Path) -> None:
        out = _run(tmp_path, [OPUS_EVENT])
        output_details = _details(_bedrock_by_meter(out)["Output Tokens"])
        assert output_details["TokenDirection"] == "Output"
        assert "TokenCacheAction" not in output_details

    def test_input_omits_uncached_when_model_has_no_cache_write_price(self, tmp_path: Path) -> None:
        event = {
            "hour": 0,
            "action": "create_bedrock_endpoints",
            "endpoint_name": "nova",
            "provider": "Amazon",
            "model_id": "Nova 2.0 Lite",
            "tier": "standard",
            "hourly_input_tokens": 2_000_000,
            "hourly_output_tokens": 100_000,
        }
        rows = _bedrock_by_meter(_run(tmp_path, [event]))
        input_details = _details(rows["Input Tokens"])
        assert input_details["TokenDirection"] == "Input"
        assert "TokenCacheAction" not in input_details
        assert input_details["ModelFamily"] == "Nova Lite"
        assert input_details["ModelVersion"] == "2.0"
        assert input_details["ModelDeveloper"] == "Amazon"
        assert input_details["ModelId"] == "Nova 2.0 Lite"
        assert _details(rows["Output Tokens"])["TokenDirection"] == "Output"

    def test_small_block_rate_is_not_rounded_before_block_conversion(self, tmp_path: Path) -> None:
        """Nova Micro's $0.00875/M cache-read price survives ten-decimal rounding."""
        event = {
            "hour": 0,
            "action": "create_bedrock_endpoints",
            "endpoint_name": "micro",
            "provider": "Amazon",
            "model_id": "Nova Micro",
            "tier": "standard",
            "hourly_input_tokens": 0,
            "hourly_output_tokens": 0,
            "hourly_cache_read_tokens": 1_000_000,
            "hourly_cache_write_tokens": 0,
        }
        rows = _bedrock_by_meter(_run(tmp_path, [event]))
        assert set(rows) == {"Cache Read Input Tokens"}
        row = rows["Cache Read Input Tokens"]
        assert _decimal(row["ListUnitPrice"]) == Decimal("0.00875")
        assert _decimal(row["BilledCost"]) == Decimal("0.00875")
        assert _decimal(row["PricingQuantity"]) == Decimal("1")
        details = _details(row)
        assert details["ModelFamily"] == "Nova Micro"
        assert "ModelVersion" not in details
        assert details["TokenCacheAction"] == "Read"

    def test_versions_differ_only_in_ai_detail_keys(self, tmp_path: Path) -> None:
        out = _run(
            tmp_path,
            [OPUS_EVENT],
            versions=("1.4", "1.5"),
        )
        rows_14 = _bedrock_by_meter(out, "1.4")
        rows_15 = _bedrock_by_meter(out, "1.5")
        assert set(rows_14) == set(rows_15) == set(OPUS_EXPECTED)

        shared_columns = [
            name
            for name in rows_14["Input Tokens"]
            if name in rows_15["Input Tokens"] and name != "SkuPriceDetails"
        ]
        for meter in OPUS_EXPECTED:
            row_14, row_15 = rows_14[meter], rows_15[meter]
            assert all(row_14[column] == row_15[column] for column in shared_columns), meter

            details_14 = _details(row_14)
            details_15 = _details(row_15)
            assert set(details_14) <= set(details_15)
            assert all(key.startswith("x_") for key in details_14), meter
            expected_new = (
                AI_MODEL_KEYS - {"TokenCacheAction"} if meter == "Output Tokens" else AI_MODEL_KEYS
            )
            assert expected_new <= set(details_15), meter
            assert {
                key: value for key, value in details_15.items() if key not in AI_MODEL_KEYS
            } == (details_14)

    def test_commitment_path_matches_plain_path(self, tmp_path: Path) -> None:
        plain = _run(tmp_path, [OPUS_EVENT], name="plain")
        committed = _run(tmp_path, [OPUS_EVENT], name="committed", commitments=[_ri()])

        reserved_rows = _rows(committed)
        assert any(row["CommitmentDiscountStatus"] == "Unused" for row in reserved_rows)
        assert all(row["CommitmentDiscountStatus"] is None for row in _rows(plain))

        by_meter_plain = _bedrock_by_meter(plain)
        by_meter_committed = _bedrock_by_meter(committed)
        assert set(by_meter_plain) == set(by_meter_committed)
        ignore = {"InvoiceDetailId"}
        for meter, plain_row in by_meter_plain.items():
            committed_row = by_meter_committed[meter]
            diffs = {
                column: (plain_row[column], committed_row[column])
                for column in plain_row
                if column not in ignore and plain_row[column] != committed_row[column]
            }
            assert not diffs, (meter, diffs)

    def test_equal_rate_input_and_output_stay_distinct_in_commitment_path(
        self, tmp_path: Path
    ) -> None:
        """Llama 3.3 70B bills input and output at the same $0.72/M rate."""
        event = {
            "hour": 0,
            "action": "create_bedrock_endpoints",
            "endpoint_name": "llama",
            "provider": "Meta",
            "model_id": "Llama 3.3 70B",
            "tier": "standard",
            "hourly_input_tokens": 400_000,
            "hourly_output_tokens": 200_000,
            "hourly_cache_read_tokens": 0,
            "hourly_cache_write_tokens": 0,
        }
        rows = _bedrock_by_meter(
            _run(tmp_path, [event], commitments=[_ri()], name="llama-committed")
        )
        assert set(rows) == {"Input Tokens", "Output Tokens"}
        assert _details(rows["Input Tokens"])["TokenDirection"] == "Input"
        assert _details(rows["Output Tokens"])["TokenDirection"] == "Output"
        assert rows["Input Tokens"]["SkuId"] != rows["Output Tokens"]["SkuId"]

    def test_daily_rollup_preserves_block_prices_and_totals(self, tmp_path: Path) -> None:
        hourly_rows = [
            row
            for row in _rows(
                _run(tmp_path, [OPUS_EVENT], hours=3, name="hourly", granularity="hourly")
            )
            if row["ServiceName"] == "Amazon Bedrock"
        ]
        hourly_by_meter: dict[str, list[dict[str, Any]]] = {}
        for row in hourly_rows:
            hourly_by_meter.setdefault(row["SkuMeter"], []).append(row)
        assert len(hourly_rows) == 8
        assert set(hourly_by_meter) == set(OPUS_EXPECTED)

        daily = _bedrock_by_meter(
            _run(tmp_path, [OPUS_EVENT], hours=3, name="daily", granularity="daily")
        )
        assert set(daily) == set(OPUS_EXPECTED)
        for meter, daily_row in daily.items():
            hourly_for_meter = hourly_by_meter[meter]
            assert len(hourly_for_meter) == 2
            assert daily_row["PricingUnit"] == "1000000 Tokens"
            expected_quantity = sum(
                (_decimal(row["PricingQuantity"]) for row in hourly_for_meter),
                Decimal(0),
            )
            expected_consumed = sum(
                (_decimal(row["ConsumedQuantity"]) for row in hourly_for_meter),
                Decimal(0),
            )
            expected_cost = sum(
                (_decimal(row["BilledCost"]) for row in hourly_for_meter), Decimal(0)
            )
            assert _decimal(daily_row["PricingQuantity"]) == expected_quantity, meter
            assert _decimal(daily_row["ConsumedQuantity"]) == expected_consumed, meter
            assert _decimal(daily_row["ListUnitPrice"]) == _decimal(
                hourly_for_meter[0]["ListUnitPrice"]
            ), meter
            assert _decimal(daily_row["BilledCost"]) == expected_cost, meter
            assert _decimal(daily_row["BilledCost"]) == (
                _decimal(daily_row["PricingQuantity"]) * _decimal(daily_row["ListUnitPrice"])
            ), meter

    def test_edp_discount_nets_contracted_price_and_costs(self, tmp_path: Path) -> None:
        out = _run(tmp_path, [OPUS_EVENT], discount={"percent": 20})
        rows = _bedrock_by_meter(out)
        fraction = Decimal("0.20")
        factor = Decimal("1") - fraction
        quantum = Decimal("0.0000000001")
        for meter, row in rows.items():
            list_price = _model_rate("Anthropic", "Claude Opus 5.5", OPUS_RATE_KEYS[meter])
            net_price = (list_price * factor).quantize(quantum)
            public_cost = _decimal(row["ListCost"])
            net_cost = (public_cost * factor).quantize(quantum)

            assert _decimal(row["ListUnitPrice"]) == list_price, meter
            assert _decimal(row["PricingCurrencyListUnitPrice"]) == list_price, meter
            assert _decimal(row["ContractedUnitPrice"]) == net_price, meter
            assert _decimal(row["PricingCurrencyContractedUnitPrice"]) == net_price, meter
            assert _decimal(row["BilledCost"]) == net_cost, meter
            assert _decimal(row["ContractedCost"]) == net_cost, meter
            assert _decimal(row["EffectiveCost"]) == net_cost, meter
            assert _decimal(row["PricingCurrencyEffectiveCost"]) == net_cost, meter
            assert _decimal(row["ListCost"]) == public_cost, meter
            assert _decimal(row["BilledCost"]) == _decimal(row["PricingQuantity"]) * net_price, (
                meter
            )
            assert _decimal(row["ListCost"]) == (_decimal(row["PricingQuantity"]) * list_price), (
                meter
            )
            assert _decimal(row["PricingQuantity"]) == OPUS_EXPECTED[meter][1], meter

    def test_unknown_model_omits_family_and_version(self, tmp_path: Path) -> None:
        event = {
            "hour": 0,
            "action": "create_bedrock_endpoints",
            "endpoint_name": "unknown",
            "provider": "Amazon",
            "model_id": "Nova 99",
            "tier": "standard",
            "hourly_input_tokens": 1_000,
            "hourly_output_tokens": 1_000,
        }
        rows = _bedrock_by_meter(_run(tmp_path, [event]))
        assert set(rows) == {"Input Tokens", "Output Tokens"}
        for meter, row in rows.items():
            details = _details(row)
            assert details["ModelDeveloper"] == "Amazon"
            assert details["ModelId"] == "Nova 99"
            assert "ModelFamily" not in details
            assert "ModelVersion" not in details
            assert details["TokenDirection"] == ("Input" if meter == "Input Tokens" else "Output")
            assert "TokenCacheAction" not in details
            assert details["x_Meter"] == meter


class TestUnpricedCacheTokens:
    def test_price_bedrock_records_a_zero_fallback_for_unpriced_cache_write(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        loader = PricingLoader()
        with caplog.at_level(logging.WARNING):
            items = loader.price_bedrock(
                "Amazon",
                "Nova 2.0 Lite",
                "standard",
                input_tokens_per_hour=1_000,
                cache_write_tokens_per_hour=500,
            )
        assert [item.meter for item in items] == ["Input Tokens"]
        expected_key = "models.Amazon.Nova 2.0 Lite.standard.cache_write_per_million"
        assert loader.fallbacks == [("bedrock", REGION, expected_key)]
        assert "cache write tokens are not billed" in caplog.text

    def test_cli_strict_fails_on_unpriced_cache_tokens(self, tmp_path: Path) -> None:
        scenario_path = tmp_path / "unpriced-cache.yaml"
        scenario_path.write_text(
            """\
scenario_name: unpriced-cache
company: Test Corp
seed: 42
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 2
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
demand:
  enabled: false
scripted_events:
  - hour: 0
    action: create_bedrock_endpoints
    endpoint_name: cache
    provider: Amazon
    model_id: "Nova 2.0 Lite"
    tier: standard
    hourly_input_tokens: 100000
    hourly_output_tokens: 10000
    hourly_cache_write_tokens: 50000
""",
            encoding="utf-8",
        )
        output = tmp_path / "out"
        code = run_simulation(
            str(scenario_path),
            str(output),
            strict=True,
            ground_truth=False,
            progress=False,
            quiet=True,
        )
        assert code == EXIT_STRICT_DIAGNOSTICS
        (run_dir,) = [path for path in output.iterdir() if path.is_dir()]
        manifest = json.loads((run_dir / "manifest.json").read_text())
        assert [
            "bedrock",
            REGION,
            "models.Amazon.Nova 2.0 Lite.standard.cache_write_per_million",
        ] in manifest["diagnostics"]["pricing_fallbacks"]


class TestModelTable:
    def test_every_model_in_the_price_book_is_curated(self) -> None:
        pricing = PricingLoader().pricing_data["services"]["bedrock"]
        models: set[str] = set()
        for region_data in pricing.values():
            if not isinstance(region_data, dict):
                continue
            for provider_models in region_data.get("models", {}).values():
                if not isinstance(provider_models, dict):
                    continue
                for model, tiers in provider_models.items():
                    if isinstance(tiers, dict) and tiers:
                        models.add(model)
        assert models
        assert models <= set(MODEL_IDENTITIES)
        assert set(MODEL_IDENTITIES) == models

    def test_curated_examples_and_missing_versions(self) -> None:
        assert model_identity("Claude Opus 5.5") == ModelIdentity("Claude Opus", "5.5")
        assert model_identity("Nova 2.0 Lite") == ModelIdentity("Nova Lite", "2.0")
        assert model_identity("Claude Haiku 5.5") == ModelIdentity("Claude Haiku", "5.5")
        assert model_identity("Llama 3.3 70B") == ModelIdentity("Llama", "3.3")
        for model in ("Nova Micro", "Command R", "Command R+", "gpt-oss-120b", "gpt-oss-20b"):
            identity = model_identity(model)
            assert identity is not None, model
            assert identity.version is None, model
        assert model_identity("Nova 99") is None
