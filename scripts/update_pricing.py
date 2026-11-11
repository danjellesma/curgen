#!/usr/bin/env python3
"""
Fetch latest AWS pricing data and merge it into the bundled static pricing file.

This script:
1. Connects to AWS Pricing API via boto3
2. Fetches pricing for a subset of services (EC2, RDS, Lambda, S3, DynamoDB)
3. Saves the raw fetch to a timestamped snapshot: pricing/aws_pricing_{date}.json
4. Optionally deep-merges that snapshot into pricing/aws_pricing.json (--update-static)

pricing/aws_pricing.json today carries pricing for 20 services (see
`services` in the file, and PricingLoader in src/curgen/pricing.py for the
schema each service uses). This script only ever fetches 5 of those 20, so
step 4 is a *merge*, not an overwrite: it deep-merges the fetched subtree
into the existing services dict, leaving every other service and every
untouched key (e.g. rds.<region>.storage, rds engines this script does not
fetch) exactly as they were. --update-static is opt-in and off by default
specifically so an incomplete fetch can never silently clobber the other 15
services' data.

This is a deliberate manual, out-of-band step (see CONTRIBUTING.md) — it is not
wired into any CI or build target, and must not be run automatically. It
requires network access and AWS credentials; do not invoke it in tests.

Usage:
    python scripts/update_pricing.py
    python scripts/update_pricing.py --output pricing/aws_pricing_2026-02-01.json
    python scripts/update_pricing.py --regions us-east-1,us-west-2
    python scripts/update_pricing.py --update-static   # also merge into pricing/aws_pricing.json
"""

import argparse
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import ClientError, NoCredentialsError

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

# AWS regions to fetch pricing for. Only us-east-1 is populated in the
# committed pricing/aws_pricing.json today; the others are supported for
# whoever wants to extend regional coverage.
DEFAULT_REGIONS = [
    "us-east-1",
    "us-west-2",
    "eu-central-1",
    "eu-west-1",
    "ap-southeast-1",
    "ap-northeast-1",
]

# EC2 instance types to fetch pricing for.
EC2_INSTANCE_TYPES = [
    "t3.micro",
    "t3.small",
    "t3.medium",
    "t3.large",
    "m5.large",
    "m5.xlarge",
    "m5.2xlarge",
    "m5.4xlarge",
    "m5.8xlarge",
    "c5.large",
    "c5.xlarge",
    "c5.2xlarge",
    "r5.large",
    "r5.xlarge",
    "r5.2xlarge",
]

# RDS instance types
RDS_INSTANCE_TYPES = [
    "db.t3.micro",
    "db.t3.small",
    "db.t3.medium",
    "db.r5.large",
    "db.r5.xlarge",
    "db.r5.2xlarge",
]

# RDS engine keys, matching the keys PricingLoader._price_rds_uncached() looks
# up in pricing/aws_pricing.json (services.rds.<region>.<engine>.<instance>),
# mapped to the AWS Pricing API's `databaseEngine` filter value.
RDS_ENGINE_API_MAP = {
    "mysql": "MySQL",
    "postgres": "PostgreSQL",
    "mariadb": "MariaDB",
}


def _deep_merge(base: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge `update` into `base`, returning `base`.

    Leaf values in `update` overwrite the same key in `base`; keys present in
    `base` but absent from `update` (at any depth) are left untouched. This
    is what lets a 5-service fetch merge safely into a 20-service file.
    """
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
    return base


class PricingFetcher:
    """Fetches AWS pricing data from the Pricing API."""

    def __init__(self, regions: list[str] | None = None) -> None:
        """Initialize the pricing fetcher.

        Args:
            regions: List of AWS regions to fetch pricing for. Defaults to DEFAULT_REGIONS.
        """
        self.regions = regions or DEFAULT_REGIONS
        # Pricing API is only available in us-east-1
        self.pricing_client = boto3.client("pricing", region_name="us-east-1")

    def fetch_ec2_pricing(self) -> dict[str, Any]:
        """Fetch EC2 instance pricing for all configured regions and instance types.

        Returns:
            Dict shaped like services.ec2 in pricing/aws_pricing.json:
            region -> instance_type -> {hourly_price, vcpus, memory_gb, description}.
        """
        logger.info("Fetching EC2 pricing...")
        pricing_data: dict[str, Any] = {}

        for region in self.regions:
            logger.info(f"  Region: {region}")
            pricing_data[region] = {}

            for instance_type in EC2_INSTANCE_TYPES:
                try:
                    pricing_data[region][instance_type] = self._get_ec2_price(region, instance_type)
                except Exception as e:
                    logger.warning(f"    Failed to fetch {instance_type} price: {e}")

        logger.info(f"Fetched EC2 pricing for {len(pricing_data)} regions")
        return pricing_data

    def _get_ec2_price(self, region: str, instance_type: str) -> dict[str, Any]:
        """Get EC2 on-demand Linux pricing and sizing for one instance type.

        PricingLoader has no OS dimension for EC2 (see get_ec2_hourly_price),
        so only Linux/Shared-tenancy pricing is fetched here.

        Args:
            region: AWS region code (e.g., 'us-east-1')
            instance_type: EC2 instance type (e.g., 't3.medium')

        Returns:
            {"hourly_price": float, "vcpus": int, "memory_gb": float, "description": str}

        Raises:
            ValueError: If pricing data cannot be found
        """
        region_name_map = {
            "us-east-1": "US East (N. Virginia)",
            "us-west-2": "US West (Oregon)",
            "eu-central-1": "EU (Frankfurt)",
            "eu-west-1": "EU (Ireland)",
            "ap-southeast-1": "Asia Pacific (Singapore)",
            "ap-northeast-1": "Asia Pacific (Tokyo)",
        }
        region_name = region_name_map.get(region, region)

        filters = [
            {"Type": "TERM_MATCH", "Field": "location", "Value": region_name},
            {"Type": "TERM_MATCH", "Field": "instanceType", "Value": instance_type},
            {"Type": "TERM_MATCH", "Field": "operatingSystem", "Value": "Linux"},
            {"Type": "TERM_MATCH", "Field": "tenancy", "Value": "Shared"},
            {"Type": "TERM_MATCH", "Field": "capacitystatus", "Value": "Used"},
            {"Type": "TERM_MATCH", "Field": "preInstalledSw", "Value": "NA"},
        ]

        try:
            response = self.pricing_client.get_products(
                ServiceCode="AmazonEC2", Filters=filters, MaxResults=1
            )

            if not response.get("PriceList"):
                raise ValueError(f"No pricing data found for {instance_type}")

            price_item = json.loads(response["PriceList"][0])
            on_demand = price_item["terms"]["OnDemand"]
            price_dimensions = list(on_demand.values())[0]["priceDimensions"]
            price_per_unit = list(price_dimensions.values())[0]["pricePerUnit"]["USD"]

            attrs = price_item.get("product", {}).get("attributes", {})
            vcpus = int(attrs["vcpu"]) if "vcpu" in attrs else 0
            memory_match = re.match(r"([\d.]+)", attrs.get("memory", "0"))
            memory_gb = float(memory_match.group(1)) if memory_match else 0.0

            return {
                "hourly_price": float(price_per_unit),
                "vcpus": vcpus,
                "memory_gb": memory_gb,
                "description": f"{vcpus} vCPUs, {memory_gb} GB RAM",
            }

        except (ClientError, KeyError, IndexError, json.JSONDecodeError) as e:
            raise ValueError(f"Failed to parse pricing for {instance_type}: {str(e)}") from e

    def fetch_rds_pricing(self) -> dict[str, Any]:
        """Fetch RDS instance pricing for all configured regions.

        Returns:
            Dict shaped like services.rds in pricing/aws_pricing.json:
            region -> engine -> instance_type -> {hourly_price}.
        """
        logger.info("Fetching RDS pricing...")
        pricing_data: dict[str, Any] = {}

        for region in self.regions:
            logger.info(f"  Region: {region}")
            pricing_data[region] = {}

            for engine in RDS_ENGINE_API_MAP:
                pricing_data[region][engine] = {}

                for instance_type in RDS_INSTANCE_TYPES:
                    try:
                        price = self._get_rds_price(region, instance_type, engine)
                        pricing_data[region][engine][instance_type] = {"hourly_price": price}
                    except Exception as e:
                        logger.warning(f"    Failed to fetch {instance_type} {engine} price: {e}")

        logger.info(f"Fetched RDS pricing for {len(pricing_data)} regions")
        return pricing_data

    def _get_rds_price(self, region: str, instance_type: str, engine: str) -> float:
        """Get RDS instance hourly price for a Single-AZ configuration.

        Args:
            region: AWS region code
            instance_type: RDS instance type (e.g., 'db.t3.medium')
            engine: Engine key as stored in pricing/aws_pricing.json (e.g. 'mysql')

        Returns:
            Hourly price in USD

        Raises:
            ValueError: If pricing data cannot be found
        """
        region_name_map = {
            "us-east-1": "US East (N. Virginia)",
            "us-west-2": "US West (Oregon)",
            "eu-central-1": "EU (Frankfurt)",
            "eu-west-1": "EU (Ireland)",
            "ap-southeast-1": "Asia Pacific (Singapore)",
            "ap-northeast-1": "Asia Pacific (Tokyo)",
        }
        region_name = region_name_map.get(region, region)
        database_engine = RDS_ENGINE_API_MAP[engine]

        filters = [
            {"Type": "TERM_MATCH", "Field": "location", "Value": region_name},
            {"Type": "TERM_MATCH", "Field": "instanceType", "Value": instance_type},
            {"Type": "TERM_MATCH", "Field": "databaseEngine", "Value": database_engine},
            {"Type": "TERM_MATCH", "Field": "deploymentOption", "Value": "Single-AZ"},
        ]

        try:
            response = self.pricing_client.get_products(
                ServiceCode="AmazonRDS", Filters=filters, MaxResults=1
            )

            if not response.get("PriceList"):
                raise ValueError(f"No pricing data found for {instance_type} {engine}")

            price_item = json.loads(response["PriceList"][0])
            on_demand = price_item["terms"]["OnDemand"]
            price_dimensions = list(on_demand.values())[0]["priceDimensions"]
            price_per_unit = list(price_dimensions.values())[0]["pricePerUnit"]["USD"]

            return float(price_per_unit)

        except (ClientError, KeyError, IndexError, json.JSONDecodeError) as e:
            raise ValueError(
                f"Failed to parse pricing for {instance_type} {engine}: {str(e)}"
            ) from e

    def fetch_lambda_pricing(self) -> dict[str, Any]:
        """Build Lambda pricing in the services.lambda.<region> shape.

        Lambda's on-demand request/duration rates are effectively flat across
        commercial regions, so these are book values rather than API calls
        (matching the approach the pre-existing script took). base_hourly_rates
        is derived from duration_price_per_gb_second so it doesn't drift from
        the underlying per-GB-second rate.

        Returns:
            Dict shaped like services.lambda: region -> {pricing, base_hourly_rates}.
        """
        logger.info("Fetching Lambda pricing...")
        pricing_data: dict[str, Any] = {}

        request_price_per_million = 0.20
        duration_price_per_gb_second = 0.0000166667

        for region in self.regions:
            logger.info(f"  Region: {region}")
            base_hourly_rates = {}
            for memory_mb in (128, 256, 512, 1024, 2048, 3072, 4096):
                gb = memory_mb / 1024
                hourly_price = round(gb * duration_price_per_gb_second * 3600, 4)
                base_hourly_rates[str(memory_mb)] = {
                    "hourly_price": hourly_price,
                    "description": f"{memory_mb} MB function base hourly rate (minimal invocations)",
                }

            pricing_data[region] = {
                "pricing": {
                    "request_price_per_million": request_price_per_million,
                    "request_price_per_request": request_price_per_million / 1_000_000,
                    "duration_price_per_gb_second": duration_price_per_gb_second,
                    "description": (
                        f"Lambda pricing: ${request_price_per_million} per 1M requests, "
                        f"${duration_price_per_gb_second} per GB-second"
                    ),
                },
                "base_hourly_rates": base_hourly_rates,
            }

        logger.info(f"Fetched Lambda pricing for {len(pricing_data)} regions")
        return pricing_data

    def fetch_s3_pricing(self) -> dict[str, Any]:
        """Build S3 pricing in the services.s3.<region> shape.

        These are book values (Standard tier, first 50TB/mo), not API calls —
        the S3 Pricing API requires a separate filter combination per storage
        class and this mirrors the pre-existing script's approach.

        Returns:
            Dict shaped like services.s3: region -> {storage, requests, data_transfer}.
        """
        logger.info("Fetching S3 pricing...")
        pricing_data: dict[str, Any] = {}

        for region in self.regions:
            logger.info(f"  Region: {region}")
            pricing_data[region] = {
                "storage": {
                    "STANDARD": {"per_gb_month": 0.023, "unit": "GB-Mo"},
                    "STANDARD_IA": {"per_gb_month": 0.0125, "unit": "GB-Mo"},
                    "GLACIER": {"per_gb_month": 0.004, "unit": "GB-Mo"},
                },
                "requests": {
                    "put_per_1000": 0.005,
                    "get_per_1000": 0.0004,
                    "put_unit": "Requests",
                    "get_unit": "Requests",
                },
                "data_transfer": {"out_per_gb": 0.09, "unit": "GB"},
            }

        logger.info(f"Fetched S3 pricing for {len(pricing_data)} regions")
        return pricing_data

    def fetch_dynamodb_pricing(self) -> dict[str, Any]:
        """Build DynamoDB pricing in the services.dynamodb.<region> shape.

        Book values, not API calls — see fetch_s3_pricing docstring for why.

        Returns:
            Dict shaped like services.dynamodb: region -> {provisioned, on_demand, storage}.
        """
        logger.info("Fetching DynamoDB pricing...")
        pricing_data: dict[str, Any] = {}

        for region in self.regions:
            logger.info(f"  Region: {region}")
            pricing_data[region] = {
                "provisioned": {
                    "write_capacity_unit_per_hour": 0.00065,
                    "read_capacity_unit_per_hour": 0.00013,
                    "description": "Provisioned capacity pricing per capacity unit per hour",
                },
                "on_demand": {
                    "write_request_per_million": 1.25,
                    "read_request_per_million": 0.25,
                    "description": "On-demand pricing per million requests",
                },
                "storage": {
                    "gb_per_month": 0.25,
                    "gb_per_hour": 0.000342,
                    "description": "Storage pricing per GB ($0.25/GB-month = ~$0.000342/GB-hour)",
                },
            }

        logger.info(f"Fetched DynamoDB pricing for {len(pricing_data)} regions")
        return pricing_data

    def fetch_all_pricing(self) -> dict[str, Any]:
        """Fetch pricing for all supported services.

        Returns:
            A services-shaped dict (service -> region -> ...), ready to be
            deep-merged into an existing pricing/aws_pricing.json's "services".
        """
        logger.info("Starting pricing data fetch...")

        services = {
            "ec2": self.fetch_ec2_pricing(),
            "rds": self.fetch_rds_pricing(),
            "lambda": self.fetch_lambda_pricing(),
            "s3": self.fetch_s3_pricing(),
            "dynamodb": self.fetch_dynamodb_pricing(),
        }

        logger.info("Pricing data fetch complete")
        return services


def save_pricing_data(
    fetched_services: dict[str, Any],
    output_path: Path,
    static_path: Path,
    update_static: bool,
) -> None:
    """Save a fetched-services snapshot and optionally merge it into the static file.

    Args:
        fetched_services: Result of PricingFetcher.fetch_all_pricing() —
            service -> region -> ... (5 services' worth).
        output_path: Path to save the timestamped snapshot to. The snapshot
            is the fetched subset in the same {version, last_updated, services}
            envelope as the static file, not the raw fetch dict, so it can
            also be used standalone (e.g. as compare_pricing.py input).
        static_path: Path to pricing/aws_pricing.json.
        update_static: If True, deep-merge fetched_services into static_path's
            existing "services" and write it back. If False (the default),
            static_path is left untouched — only the timestamped snapshot is written.
    """
    snapshot = {
        "version": "0.0.0-fetch-snapshot",
        "last_updated": datetime.now().strftime("%Y-%m-%d"),
        "services": fetched_services,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w") as f:
        json.dump(snapshot, f, indent=2)
    logger.info(f"Saved pricing snapshot to {output_path}")

    if not update_static:
        logger.info(
            f"Not touching {static_path} (pass --update-static to merge this snapshot into it)"
        )
        return

    if static_path.exists():
        with open(static_path) as f:
            static_data: dict[str, Any] = json.load(f)
    else:
        static_data = {"version": "0.0.0", "last_updated": "", "services": {}}

    static_data.setdefault("services", {})
    _deep_merge(static_data["services"], fetched_services)
    static_data["last_updated"] = snapshot["last_updated"]

    with open(static_path, "w") as f:
        json.dump(static_data, f, indent=2)
    logger.info(f"Merged fetched pricing into {static_path}")


def main() -> None:
    """Main entry point for pricing update script."""
    parser = argparse.ArgumentParser(
        description="Fetch AWS pricing data and optionally merge it into pricing/aws_pricing.json"
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Output path for the timestamped snapshot file (default: pricing/aws_pricing_{date}.json)",
    )
    parser.add_argument(
        "--regions",
        type=str,
        help="Comma-separated list of AWS regions (default: us-east-1,us-west-2,eu-central-1,eu-west-1,ap-southeast-1,ap-northeast-1)",
    )
    parser.add_argument(
        "--update-static",
        action="store_true",
        help="Deep-merge the fetched snapshot into pricing/aws_pricing.json (off by default: "
        "this script only fetches 5 of 20 services, so merging is opt-in to avoid surprise scope)",
    )

    args = parser.parse_args()

    regions = None
    if args.regions:
        regions = [r.strip() for r in args.regions.split(",")]

    if args.output:
        output_path = args.output
    else:
        date_str = datetime.now().strftime("%Y-%m-%d")
        output_path = Path(__file__).parent.parent / "pricing" / f"aws_pricing_{date_str}.json"

    static_path = Path(__file__).parent.parent / "pricing" / "aws_pricing.json"

    try:
        fetcher = PricingFetcher(regions=regions)
        fetched_services = fetcher.fetch_all_pricing()

        save_pricing_data(
            fetched_services,
            output_path,
            static_path,
            update_static=args.update_static,
        )

        logger.info("Pricing update complete!")

    except NoCredentialsError:
        logger.error("AWS credentials not found. Please configure AWS credentials (aws configure).")
        exit(1)
    except ClientError as e:
        logger.error(f"AWS API error: {e}")
        exit(1)
    except Exception as e:
        logger.error(f"Unexpected error: {e}")
        exit(1)


if __name__ == "__main__":
    main()
