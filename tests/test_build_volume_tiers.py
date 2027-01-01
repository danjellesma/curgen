"""The volume-tier builder: adds AWS's later tiers and checks the existing first tiers.

Offers here are small synthetic files shaped like the public AWS Price List offers, so the
builder is tested without network access or downloaded offer files.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "curgen_build_volume_tiers", REPO_ROOT / "scripts" / "build_volume_tiers.py"
)
assert _spec is not None and _spec.loader is not None
build_tiers: ModuleType = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = build_tiers
_spec.loader.exec_module(build_tiers)

API_DATE = "2026-12-10"
DATA_TRANSFER_DATE = "2026-12-10"
CLOUDFRONT_DATE = "2026-10-19"


def _offer(
    offer_code: str,
    publication_date: str,
    rows: list[tuple[str, dict[str, Any], list[tuple[str, str, str, str]]]],
) -> dict[str, Any]:
    """Build an offer file; each row is ``(sku, attributes, dimensions)``."""
    products: dict[str, Any] = {}
    on_demand: dict[str, Any] = {}
    for sku, attributes, dimensions in rows:
        products[sku] = {"attributes": attributes}
        on_demand[sku] = {
            "TERM": {
                "priceDimensions": {
                    f"DIM{index}": {
                        "beginRange": begin,
                        "endRange": end,
                        "unit": unit,
                        "pricePerUnit": {"USD": price},
                    }
                    for index, (begin, end, unit, price) in enumerate(dimensions)
                }
            }
        }
    return {
        "offerCode": offer_code,
        "version": "test-version",
        "publicationDate": f"{publication_date}T00:00:00Z",
        "products": products,
        "terms": {"OnDemand": on_demand},
    }


def _apigateway_offer() -> dict[str, Any]:
    def requests(begin: str, end: str, price: str) -> tuple[str, str, str, str]:
        return begin, end, "Requests", price

    def messages(begin: str, end: str, price: str) -> tuple[str, str, str, str]:
        return begin, end, "Messages", price

    return _offer(
        "AmazonApiGateway",
        API_DATE,
        [
            (
                "REST-USE1",
                {"usagetype": "USE1-ApiGatewayRequest", "regionCode": "us-east-1"},
                [
                    requests("0", "333000000", "0.0000035000"),
                    requests("333000000", "1000000000", "0.0000028000"),
                    requests("1000000000", "20000000000", "0.0000023800"),
                    requests("20000000000", "Inf", "0.0000015100"),
                ],
            ),
            (
                "HTTP-USE1",
                {"usagetype": "USE1-ApiGatewayHttpRequest", "regionCode": "us-east-1"},
                [
                    requests("0", "300000000", "0.0000010000"),
                    requests("300000000", "Inf", "0.0000009000"),
                ],
            ),
            (
                "WS-USE1",
                {"usagetype": "USE1-ApiGatewayMessage", "regionCode": "us-east-1"},
                [
                    messages("0", "1000000000", "0.0000010000"),
                    messages("1000000000", "Inf", "0.0000008000"),
                ],
            ),
            (
                "REST-SAE1",
                {"usagetype": "SAE1-ApiGatewayRequest", "regionCode": "sa-east-1"},
                [
                    requests("0", "1000000000", "0.0000042500"),
                    requests("1000000000", "20000000000", "0.0000036100"),
                    requests("20000000000", "Inf", "0.0000022900"),
                ],
            ),
            (
                "HTTP-SAE1",
                {"usagetype": "SAE1-ApiGatewayHttpRequest", "regionCode": "sa-east-1"},
                [
                    requests("0", "300000000", "0.0000015900"),
                    requests("300000000", "Inf", "0.0000014300"),
                ],
            ),
            (
                "WS-SAE1",
                {"usagetype": "SAE1-ApiGatewayMessage", "regionCode": "sa-east-1"},
                [
                    messages("0", "1000000000", "0.0000015500"),
                    messages("1000000000", "Inf", "0.0000013500"),
                ],
            ),
            (
                "REST-EXTRA",
                {"usagetype": "SAW1-ApiGatewayRequest", "regionCode": "sa-west-1"},
                [
                    requests("0", "1000000000", "0.0000099900"),
                    requests("1000000000", "Inf", "0.0000099900"),
                ],
            ),
        ],
    )


def _data_transfer_offer() -> dict[str, Any]:
    def s3_tiers(
        first: str, second: str, third: str, fourth: str
    ) -> list[tuple[str, str, str, str]]:
        return [
            ("0", "10240", "GB", first),
            ("10240", "51200", "GB", second),
            ("51200", "153600", "GB", third),
            ("153600", "Inf", "GB", fourth),
        ]

    return _offer(
        "AWSDataTransfer",
        DATA_TRANSFER_DATE,
        [
            (
                "S3-USE1",
                {
                    "usagetype": "DataTransfer-Out-Bytes",
                    "fromLocationType": "AWS Region",
                    "toLocation": "External",
                    "fromRegionCode": "us-east-1",
                },
                s3_tiers("0.0900000000", "0.0850000000", "0.0700000000", "0.0500000000"),
            ),
            (
                "S3-SAE1",
                {
                    "usagetype": "SAE1-DataTransfer-Out-Bytes",
                    "fromLocationType": "AWS Region",
                    "toLocation": "External",
                    "fromRegionCode": "sa-east-1",
                },
                s3_tiers("0.1500000000", "0.1380000000", "0.1260000000", "0.1140000000"),
            ),
            (
                "S3-GLOBAL",
                {
                    "usagetype": "Global-DataTransfer-Out-Bytes",
                    "fromLocationType": "AWS Region",
                    "toLocation": "External",
                    "fromRegionCode": "",
                },
                [("0", "1024", "GB", "0.0000000000")],
            ),
            (
                "S3-LOCAL-ZONE",
                {
                    "usagetype": "LAX1-DataTransfer-Out-Bytes",
                    "fromLocationType": "AWS Region",
                    "toLocation": "External",
                    "fromRegionCode": "us-west-2-lax-1",
                },
                [("0", "10240", "GB", "9.9900000000"), ("10240", "Inf", "GB", "9.9900000000")],
            ),
            (
                "S3-WAVELENGTH",
                {
                    "usagetype": "WAV1-DataTransfer-Out-Bytes",
                    "fromLocationType": "AWS Wavelength Zone",
                    "toLocation": "External",
                    "fromRegionCode": "us-east-1",
                },
                [("0", "10240", "GB", "8.8800000000"), ("10240", "Inf", "GB", "8.8800000000")],
            ),
            (
                "S3-INTERNAL",
                {
                    "usagetype": "DataTransfer-Out-Bytes",
                    "fromLocationType": "AWS Region",
                    "toLocation": "Other",
                    "fromRegionCode": "us-east-1",
                },
                [("0", "10240", "GB", "7.7700000000"), ("10240", "Inf", "GB", "7.7700000000")],
            ),
        ],
    )


def _cloudfront_offer() -> dict[str, Any]:
    def bands(rates: tuple[str, str, str, str, str, str, str]) -> list[tuple[str, str, str, str]]:
        starts = [
            "0",
            "10240",
            "51200",
            "153600",
            "512000",
            "1048576",
            "5242880",
        ]
        ends = [*starts[1:], "Inf"]
        return [
            (start, end, "GB", rate) for start, end, rate in zip(starts, ends, rates, strict=True)
        ]

    return _offer(
        "AmazonCloudFront",
        CLOUDFRONT_DATE,
        [
            (
                "CF-US",
                {"usagetype": "US-DataTransfer-Out-Bytes"},
                bands(
                    (
                        "0.0850000000",
                        "0.0800000000",
                        "0.0600000000",
                        "0.0400000000",
                        "0.0300000000",
                        "0.0250000000",
                        "0.0200000000",
                    )
                ),
            ),
            (
                "CF-SA",
                {"usagetype": "SA-DataTransfer-Out-Bytes"},
                bands(
                    (
                        "0.1100000000",
                        "0.1050000000",
                        "0.0900000000",
                        "0.0800000000",
                        "0.0600000000",
                        "0.0500000000",
                        "0.0400000000",
                    )
                ),
            ),
            (
                "CF-GLOBAL",
                {"usagetype": "Global-DataTransfer-Out-Bytes"},
                [("0", "1024", "GB", "0.0000000000")],
            ),
        ],
    )


def _artifact() -> dict[str, Any]:
    return {
        "version": "2.6.0",
        "last_updated": "2026-12-15",
        "services": {
            "ec2": {"us-east-1": {"m5.large": {"hourly_price": 0.096}}},
            "apigateway": {
                "us-east-1": {
                    "REST": {"requests_per_million": 3.5},
                    "HTTP": {"requests_per_million": 1.0},
                    "WEBSOCKET": {
                        "connection_minutes_per_million": 0.25,
                        "messages_per_million": 1.0,
                    },
                },
                "sa-east-1": {
                    "REST": {"requests_per_million": 4.25},
                    "HTTP": {"requests_per_million": 1.59},
                    "WEBSOCKET": {
                        "connection_minutes_per_million": 0.388,
                        "messages_per_million": 1.55,
                    },
                },
            },
            "s3": {
                "us-east-1": {
                    "storage": {"STANDARD": {"per_gb_month": 0.023}},
                    "requests": {"get_per_1000": 0.0004},
                    "data_transfer": {"out_per_gb": 0.09},
                },
                "sa-east-1": {
                    "storage": {"STANDARD": {"per_gb_month": 0.04}},
                    "requests": {"get_per_1000": 0.0005},
                    "data_transfer": {"out_per_gb": 0.15},
                },
            },
            "cloudfront": {
                "us-east-1": {
                    "requests_per_10000": 0.01,
                    "data_transfer_first_10tb_per_gb": 0.085,
                    "data_transfer_next_40tb_per_gb": 0.08,
                    "data_transfer_next_100tb_per_gb": 0.06,
                    "data_transfer_next_350tb_per_gb": 0.04,
                    "data_transfer_next_524tb_per_gb": 0.03,
                    "data_transfer_over_1024tb_per_gb": 0.025,
                },
                "sa-east-1": {
                    "requests_per_10000": 0.022,
                    "data_transfer_first_10tb_per_gb": 0.11,
                    "data_transfer_next_40tb_per_gb": 0.105,
                    "data_transfer_next_100tb_per_gb": 0.09,
                    "data_transfer_next_350tb_per_gb": 0.08,
                    "data_transfer_next_524tb_per_gb": 0.06,
                    "data_transfer_over_1024tb_per_gb": 0.05,
                },
            },
        },
        "global": {"eks": {"cluster": {"extended_support_hourly_price": 0.5}}},
        "data_transfer": {"regional_per_gb": 0.01},
        "provenance": {
            "offers": {
                "AmazonApiGateway": API_DATE,
                "AWSDataTransfer": DATA_TRANSFER_DATE,
                "AmazonCloudFront": CLOUDFRONT_DATE,
                "AmazonS3": "2026-12-10",
            },
            "curation_notes": "Existing notes.",
            "omitted": ["rds.*.sqlserver-ee.db.m7i.*"],
            "derived": ["platform_premiums.ec2.*.*.*"],
        },
    }


def _build(
    artifact: dict[str, Any] | None = None,
    *,
    apigateway: dict[str, Any] | None = None,
    data_transfer: dict[str, Any] | None = None,
    cloudfront: dict[str, Any] | None = None,
) -> dict[str, Any]:
    built: dict[str, Any] = build_tiers.with_volume_tiers(
        _artifact() if artifact is None else artifact,
        _apigateway_offer() if apigateway is None else apigateway,
        _data_transfer_offer() if data_transfer is None else data_transfer,
        _cloudfront_offer() if cloudfront is None else cloudfront,
    )
    return built


def test_extracts_every_later_tier_and_leaves_other_prices_untouched() -> None:
    artifact = _artifact()
    before = copy.deepcopy(artifact)
    built = _build(artifact)

    expected = copy.deepcopy(artifact)
    expected["version"] = "2.7.0"
    us = expected["services"]["apigateway"]["us-east-1"]
    us["REST"]["requests_per_million_above"] = {
        "333000000": 2.8,
        "1000000000": 2.38,
        "20000000000": 1.51,
    }
    us["HTTP"]["requests_per_million_above"] = {"300000000": 0.9}
    us["WEBSOCKET"]["messages_per_million_above"] = {"1000000000": 0.8}
    sa = expected["services"]["apigateway"]["sa-east-1"]
    sa["REST"]["requests_per_million_above"] = {
        "1000000000": 3.61,
        "20000000000": 2.29,
    }
    sa["HTTP"]["requests_per_million_above"] = {"300000000": 1.43}
    sa["WEBSOCKET"]["messages_per_million_above"] = {"1000000000": 1.35}
    expected["services"]["s3"]["us-east-1"]["data_transfer"]["out_per_gb_above"] = {
        "10240": 0.085,
        "51200": 0.07,
        "153600": 0.05,
    }
    expected["services"]["s3"]["sa-east-1"]["data_transfer"]["out_per_gb_above"] = {
        "10240": 0.138,
        "51200": 0.126,
        "153600": 0.114,
    }
    expected["services"]["cloudfront"]["us-east-1"]["data_transfer_over_5120tb_per_gb"] = 0.02
    expected["services"]["cloudfront"]["sa-east-1"]["data_transfer_over_5120tb_per_gb"] = 0.04
    expected["provenance"]["curation_notes"] = "Existing notes." + build_tiers.CURATION_NOTE

    assert built == expected
    assert artifact == before, "the builder must not mutate its input"
    assert built["services"]["ec2"] == artifact["services"]["ec2"]
    assert built["global"] == artifact["global"]
    assert built["data_transfer"] == artifact["data_transfer"]

    # Running again on its own output changes nothing (the note is not repeated).
    again = _build(built)
    assert again == built
    assert again["provenance"]["curation_notes"].count(build_tiers.CURATION_NOTE) == 1


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda a: a["services"]["apigateway"]["us-east-1"]["REST"].update(
                requests_per_million=3.4
            ),
            "apigateway.us-east-1.REST.requests_per_million: artifact first tier is 3.4, "
            "offer's first tier is 3.5",
        ),
        (
            lambda a: a["services"]["apigateway"]["sa-east-1"]["WEBSOCKET"].update(
                messages_per_million=1.6
            ),
            "apigateway.sa-east-1.WEBSOCKET.messages_per_million: artifact first tier is 1.6, "
            "offer's first tier is 1.55",
        ),
        (
            lambda a: a["services"]["s3"]["us-east-1"]["data_transfer"].update(out_per_gb=0.1),
            "s3.us-east-1.data_transfer.out_per_gb: artifact first tier is 0.1, "
            "offer's first tier is 0.09",
        ),
        (
            lambda a: a["services"]["cloudfront"]["us-east-1"].update(
                data_transfer_first_10tb_per_gb=0.09
            ),
            "cloudfront.us-east-1.data_transfer_first_10tb_per_gb: artifact first tier is 0.09, "
            "offer's is 0.085",
        ),
        (
            lambda a: a["services"]["cloudfront"]["sa-east-1"].update(
                data_transfer_next_40tb_per_gb=0.1
            ),
            "cloudfront.sa-east-1.data_transfer_next_40tb_per_gb: artifact tier is 0.1, "
            "offer's is 0.105",
        ),
    ],
)
def test_a_first_or_existing_cloudfront_tier_mismatch_is_an_error(
    change: Callable[[dict[str, Any]], None], message: str
) -> None:
    artifact = _artifact()
    change(artifact)
    with pytest.raises(ValueError, match=re.escape(message)):
        _build(artifact)


@pytest.mark.parametrize(
    ("argument", "offer_code", "date"),
    [
        ("apigateway", "AmazonApiGateway", API_DATE),
        ("data_transfer", "AWSDataTransfer", DATA_TRANSFER_DATE),
        ("cloudfront", "AmazonCloudFront", CLOUDFRONT_DATE),
    ],
)
def test_an_offer_not_dated_like_the_artifact_is_refused(
    argument: str, offer_code: str, date: str
) -> None:
    offers: dict[str, dict[str, Any]] = {
        "apigateway": _apigateway_offer(),
        "data_transfer": _data_transfer_offer(),
        "cloudfront": _cloudfront_offer(),
    }
    offers[argument]["publicationDate"] = "2026-12-16T00:00:00Z"
    with pytest.raises(ValueError, match=f"the artifact's {offer_code} prices are dated {date}"):
        _build(**offers)


def test_s3_ignores_global_local_zone_and_non_external_rows() -> None:
    """Only AWS Region rows to External in the artifact's regions are read."""
    built = _build()
    assert built["services"]["s3"]["us-east-1"]["data_transfer"]["out_per_gb_above"] == {
        "10240": 0.085,
        "51200": 0.07,
        "153600": 0.05,
    }
    assert "sa-west-1" not in built["services"]["s3"]


def test_rejects_a_gap_between_tiers() -> None:
    offer = _apigateway_offer()
    dimensions = offer["terms"]["OnDemand"]["REST-USE1"]["TERM"]["priceDimensions"]
    dimensions["DIM1"]["endRange"] = "1000000001"
    with pytest.raises(ValueError, match="previous ended at 1000000001"):
        _build(apigateway=offer)


def test_main_rerun_reproduces_the_artifact_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build_tiers, "script_commit", lambda: "abc")
    monkeypatch.setattr(build_tiers, "origin", lambda _path: "test origin")
    artifact_path = tmp_path / "artifact.json"
    artifact_path.write_text(json.dumps(_artifact(), indent=2, sort_keys=True) + "\n")
    paths = {
        "apigateway": tmp_path / "apigateway.json",
        "data_transfer": tmp_path / "data_transfer.json",
        "cloudfront": tmp_path / "cloudfront.json",
    }
    paths["apigateway"].write_text(json.dumps(_apigateway_offer()))
    paths["data_transfer"].write_text(json.dumps(_data_transfer_offer()))
    paths["cloudfront"].write_text(json.dumps(_cloudfront_offer()))

    first = tmp_path / "handoff-1"
    second = tmp_path / "handoff-2"
    args = [
        str(paths["apigateway"]),
        str(paths["data_transfer"]),
        str(paths["cloudfront"]),
    ]
    assert build_tiers.main([*args, str(first), "--artifact", str(artifact_path)]) == 0
    assert (
        build_tiers.main(
            [
                *args,
                str(second),
                "--artifact",
                str(first / "aws_pricing.json"),
            ]
        )
        == 0
    )
    assert (first / "aws_pricing.json").read_bytes() == (second / "aws_pricing.json").read_bytes()
    assert (first / "aws_pricing.json").read_bytes().endswith(b"\n")


@pytest.mark.parametrize(
    ("current", "expected"), [("2.6.0", "2.7.0"), ("2.7.0", "2.7.0"), ("2.10.0", "2.10.0")]
)
def test_a_newer_schema_version_is_kept(current: str, expected: str) -> None:
    assert build_tiers.schema_version({"version": current}, "2.7.0") == expected
