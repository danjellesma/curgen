#!/usr/bin/env python3
"""
Compare two AWS pricing JSON files and generate a diff report.

This script:
1. Loads two pricing JSON files (old and new), each shaped like
   pricing/aws_pricing.json: {"version", "last_updated", "services", "global"}
2. Walks every numeric leaf under "services" and under the top-level "global"
   block (any depth — the shape varies by service; see src/curgen/pricing.py's
   PricingLoader for how each service's subtree is read) and diffs old vs new
3. Generates a detailed diff report showing changes
4. Identifies significant changes (>10% for major services)
5. Outputs summary statistics

Usage:
    python scripts/compare_pricing.py old.json new.json
    python scripts/compare_pricing.py old.json new.json --output diff_report.md
    python scripts/compare_pricing.py old.json new.json --threshold 0.15
"""

import argparse
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Services whose price changes trigger the exit-2 "requires review" gate.
MAJOR_SERVICES = {"ec2", "rds", "lambda", "s3", "dynamodb"}


def _walk_numeric_leaves(
    data: dict[str, Any], path: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], float]]:
    """Recursively yield (path, value) for every numeric leaf in a nested dict.

    Non-numeric leaves (e.g. "description", "unit" string fields) are skipped.
    bool is excluded even though it is technically an int subclass.
    """
    for key, value in data.items():
        if isinstance(value, dict):
            yield from _walk_numeric_leaves(value, (*path, key))
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            yield (*path, key), float(value)


@dataclass
class PriceChange:
    """Represents a single price change between old and new pricing."""

    service: str
    region: str
    resource_type: str
    subtype: str | None
    old_price: float
    new_price: float
    change_percent: float
    is_major_service: bool

    @property
    def change_magnitude(self) -> str:
        """Categorize the magnitude of change."""
        abs_change = abs(self.change_percent)
        if abs_change >= 50:
            return "CRITICAL"
        elif abs_change >= 25:
            return "HIGH"
        elif abs_change >= 10:
            return "MEDIUM"
        else:
            return "LOW"

    def __str__(self) -> str:
        """Format price change as a string."""
        direction = "↑" if self.change_percent > 0 else "↓"
        return (
            f"{self.service}/{self.region}/{self.resource_type}"
            f"{f'/{self.subtype}' if self.subtype else ''}: "
            f"${self.old_price:.6f} → ${self.new_price:.6f} "
            f"({direction}{abs(self.change_percent):.1f}%)"
        )


class PricingComparator:
    """Compare two pricing data files and generate diff reports."""

    def __init__(self, old_pricing: dict[str, Any], new_pricing: dict[str, Any]) -> None:
        """Initialize the comparator with old and new pricing data.

        Args:
            old_pricing: Dictionary containing old pricing data
            new_pricing: Dictionary containing new pricing data
        """
        self.old_pricing = old_pricing
        self.new_pricing = new_pricing
        self.changes: list[PriceChange] = []

    def compare(self) -> list[PriceChange]:
        """Compare pricing data and return list of changes.

        Walks every numeric leaf under "services" in both files generically
        (service -> region -> ... nesting varies by service), rather than
        hand-coding a walker per service. New/removed leaves are not reported
        as changes (only leaves present, and different, in both).

        Returns:
            List of PriceChange objects representing all price changes.
        """
        self.changes = []

        old_services = self.old_pricing.get("services", {})
        new_services = self.new_pricing.get("services", {})

        old_leaves = dict(_walk_numeric_leaves(old_services))
        new_leaves = dict(_walk_numeric_leaves(new_services))
        # Region-independent values live under a top-level "global" block; keep them in
        # the same comparison under a ("global",) path prefix.
        old_leaves.update(_walk_numeric_leaves(self.old_pricing.get("global", {}), ("global",)))
        new_leaves.update(_walk_numeric_leaves(self.new_pricing.get("global", {}), ("global",)))

        for path in old_leaves.keys() & new_leaves.keys():
            old_price = old_leaves[path]
            new_price = new_leaves[path]
            if old_price == new_price or old_price == 0:
                continue

            service = path[0]
            region = path[1] if len(path) > 1 else "n/a"
            resource_type = (
                ".".join(path[2:-1]) if len(path) > 3 else (path[-1] if len(path) > 2 else "n/a")
            )
            subtype = path[-1] if len(path) > 3 else None
            change_percent = ((new_price - old_price) / old_price) * 100

            self.changes.append(
                PriceChange(
                    service=service,
                    region=region,
                    resource_type=resource_type,
                    subtype=subtype,
                    old_price=old_price,
                    new_price=new_price,
                    change_percent=change_percent,
                    is_major_service=service in MAJOR_SERVICES,
                )
            )

        return self.changes

    def get_summary(self, threshold: float = 10.0) -> dict[str, Any]:
        """Generate summary statistics for pricing changes.

        Args:
            threshold: Percentage threshold for significant changes (default: 10%)

        Returns:
            Dict containing summary statistics
        """
        if not self.changes:
            return {
                "total_changes": 0,
                "significant_changes": 0,
                "major_service_changes": 0,
                "by_magnitude": {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0},
                "by_service": {},
                "requires_issue": False,
            }

        significant_changes = [c for c in self.changes if abs(c.change_percent) >= threshold]
        major_service_changes = [c for c in significant_changes if c.is_major_service]

        by_magnitude = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0}
        for change in self.changes:
            by_magnitude[change.change_magnitude] += 1

        by_service: dict[str, int] = {}
        for change in self.changes:
            by_service[change.service] = by_service.get(change.service, 0) + 1

        return {
            "total_changes": len(self.changes),
            "significant_changes": len(significant_changes),
            "major_service_changes": len(major_service_changes),
            "by_magnitude": by_magnitude,
            "by_service": by_service,
            "requires_issue": len(major_service_changes) > 0,
        }

    def generate_markdown_report(self, threshold: float = 10.0) -> str:
        """Generate a markdown report of pricing changes.

        Args:
            threshold: Percentage threshold for significant changes (default: 10%)

        Returns:
            Markdown-formatted report string
        """
        summary = self.get_summary(threshold)

        lines = [
            "# AWS Pricing Update Report",
            "",
            f"**Date:** {self.new_pricing.get('last_updated', 'Unknown')}",
            "",
            "## Summary",
            "",
            f"- **Total price changes:** {summary['total_changes']}",
            f"- **Significant changes (>{threshold}%):** {summary['significant_changes']}",
            f"- **Major service changes:** {summary['major_service_changes']}",
            "",
            "### Changes by Magnitude",
            "",
        ]

        for magnitude in ["CRITICAL", "HIGH", "MEDIUM", "LOW"]:
            count = summary["by_magnitude"][magnitude]
            lines.append(f"- **{magnitude}:** {count}")

        lines.extend(["", "### Changes by Service", ""])

        for service, count in sorted(summary["by_service"].items()):
            lines.append(f"- **{service}:** {count} changes")

        significant_changes = [c for c in self.changes if abs(c.change_percent) >= threshold]

        if significant_changes:
            lines.extend(["", f"## Significant Changes (>{threshold}%)", ""])

            by_service: dict[str, list[PriceChange]] = {}
            for change in significant_changes:
                by_service.setdefault(change.service, []).append(change)

            for service in sorted(by_service.keys()):
                lines.extend([f"### {service.upper()}", ""])

                service_changes = sorted(
                    by_service[service], key=lambda c: abs(c.change_percent), reverse=True
                )

                for change in service_changes:
                    lines.append(f"- {change}")

                lines.append("")

        lines.extend(["## Recommendation", ""])

        if summary["requires_issue"]:
            lines.append(
                f"⚠️  **Action required:** {summary['major_service_changes']} "
                f"significant changes detected in major services. "
                "Please review these changes carefully before merging."
            )
        else:
            lines.append(
                "✅ No significant changes detected in major services. Pricing update can proceed."
            )

        return "\n".join(lines)


def main() -> None:
    """Main entry point for pricing comparison script."""
    parser = argparse.ArgumentParser(
        description="Compare two AWS pricing JSON files and generate diff report"
    )
    parser.add_argument("old_pricing", type=Path, help="Path to old pricing JSON file")
    parser.add_argument("new_pricing", type=Path, help="Path to new pricing JSON file")
    parser.add_argument(
        "--output",
        type=Path,
        help="Output path for markdown report (default: stdout)",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=10.0,
        help="Percentage threshold for significant changes (default: 10.0)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output summary as JSON instead of markdown",
    )

    args = parser.parse_args()

    try:
        with open(args.old_pricing) as f:
            old_pricing = json.load(f)
        with open(args.new_pricing) as f:
            new_pricing = json.load(f)
    except FileNotFoundError as e:
        print(f"Error: File not found: {e.filename}")
        exit(1)
    except json.JSONDecodeError as e:
        print(f"Error: Invalid JSON file: {e}")
        exit(1)

    comparator = PricingComparator(old_pricing, new_pricing)
    comparator.compare()

    if args.json:
        summary = comparator.get_summary(args.threshold)
        output = json.dumps(summary, indent=2)
    else:
        output = comparator.generate_markdown_report(args.threshold)

    if args.output:
        with open(args.output, "w") as f:
            f.write(output)
        print(f"Report written to {args.output}")
    else:
        print(output)

    summary = comparator.get_summary(args.threshold)
    if summary["requires_issue"]:
        exit(2)  # Special exit code for significant changes


if __name__ == "__main__":
    main()
