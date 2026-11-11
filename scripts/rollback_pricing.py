#!/usr/bin/env python3
"""
Rollback pricing to a previous version.

This script restores pricing/aws_pricing.json from a timestamped snapshot
(as produced by scripts/update_pricing.py) or from a specific pricing file.

Usage:
    python scripts/rollback_pricing.py                    # Restore from most recent snapshot
    python scripts/rollback_pricing.py --date 2026-01-25  # Restore from specific date
    python scripts/rollback_pricing.py --file pricing/aws_pricing_2026-01-25.json
"""

import argparse
import json
import shutil
from datetime import datetime
from pathlib import Path

STATIC_FILENAME = "aws_pricing.json"


def find_latest_pricing_backup(pricing_dir: Path) -> Path | None:
    """Find the most recent timestamped pricing snapshot.

    Args:
        pricing_dir: Directory containing pricing files

    Returns:
        Path to most recent snapshot, or None if none found
    """
    pattern = "aws_pricing_*.json"
    candidates = list(pricing_dir.glob(pattern))

    # Exclude the live static file and any backups this script itself created
    # (a rollback should never offer a backup-of-a-backup as its source).
    candidates = [c for c in candidates if c.name != STATIC_FILENAME and "_backup_" not in c.name]

    if not candidates:
        return None

    # Sort by modification time (most recent first)
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def find_pricing_by_date(pricing_dir: Path, date_str: str) -> Path | None:
    """Find pricing snapshot for a specific date.

    Args:
        pricing_dir: Directory containing pricing files
        date_str: Date string in format YYYY-MM-DD

    Returns:
        Path to pricing file for that date, or None if not found
    """
    filename = f"aws_pricing_{date_str}.json"
    backup_path = pricing_dir / filename

    if backup_path.exists():
        return backup_path
    return None


def validate_pricing_file(pricing_path: Path) -> bool:
    """Validate that a pricing file has the expected structure.

    Matches the schema PricingLoader expects (src/curgen/pricing.py):
    top-level {"version", "last_updated", "services"}.

    Args:
        pricing_path: Path to pricing file to validate

    Returns:
        True if valid, False otherwise
    """
    try:
        with open(pricing_path) as f:
            data = json.load(f)

        if "version" not in data:
            print(f"Error: Missing 'version' key in {pricing_path}")
            return False

        if "services" not in data:
            print(f"Error: Missing 'services' key in {pricing_path}")
            return False

        services = data.get("services", {})
        if not services:
            print(f"Error: No services found in {pricing_path}")
            return False

        print(f"Pricing file validation passed: {len(services)} services found")
        return True

    except json.JSONDecodeError as e:
        print(f"Error: Invalid JSON in {pricing_path}: {e}")
        return False
    except OSError as e:
        print(f"Error validating {pricing_path}: {e}")
        return False


def rollback_pricing(source_path: Path, static_path: Path, create_backup: bool = True) -> bool:
    """Rollback pricing to a previous version.

    Args:
        source_path: Path to pricing file to restore from
        static_path: Path to pricing/aws_pricing.json to update
        create_backup: If True, create backup of current static file

    Returns:
        True if rollback successful, False otherwise
    """
    if not validate_pricing_file(source_path):
        print(f"Source file validation failed: {source_path}")
        return False

    if create_backup and static_path.exists():
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = static_path.parent / f"aws_pricing_backup_{timestamp}.json"
        shutil.copy2(static_path, backup_path)
        print(f"Created backup of current static file: {backup_path}")

    try:
        shutil.copy2(source_path, static_path)
        print(f"Successfully rolled back pricing to {source_path.name}")
        print(f"Static pricing file updated: {static_path}")
        return True
    except OSError as e:
        print(f"Error during rollback: {e}")
        return False


def main() -> None:
    """Main entry point for pricing rollback script."""
    parser = argparse.ArgumentParser(description="Rollback pricing to a previous version")
    parser.add_argument(
        "--date",
        type=str,
        help="Date of pricing snapshot to restore (format: YYYY-MM-DD)",
    )
    parser.add_argument(
        "--file",
        type=Path,
        help="Specific pricing file to restore from",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Do not create backup of current static file",
    )
    parser.add_argument(
        "--pricing-dir",
        type=Path,
        help="Directory containing pricing files (default: pricing/)",
    )

    args = parser.parse_args()

    pricing_dir = args.pricing_dir or Path(__file__).parent.parent / "pricing"

    static_path = pricing_dir / STATIC_FILENAME

    source_path: Path | None = None

    if args.file:
        source_path = args.file
        if not source_path.exists():
            print(f"Error: File not found: {source_path}")
            exit(1)
    elif args.date:
        source_path = find_pricing_by_date(pricing_dir, args.date)
        if source_path is None:
            print(f"Error: No pricing snapshot found for date: {args.date}")
            print(f"Expected file: {pricing_dir / f'aws_pricing_{args.date}.json'}")
            exit(1)
    else:
        source_path = find_latest_pricing_backup(pricing_dir)
        if source_path is None:
            print(f"Error: No pricing snapshots found in {pricing_dir}")
            print("Available snapshots should match pattern: aws_pricing_YYYY-MM-DD.json")
            exit(1)
        print(f"Using most recent snapshot: {source_path.name}")

    print(f"\nRolling back pricing from: {source_path}")
    print(f"Target static file: {static_path}")

    if rollback_pricing(source_path, static_path, create_backup=not args.no_backup):
        print("\n✅ Rollback successful!")
        print("\nNext steps:")
        print("1. Run tests to verify pricing: make test-fast")
        print(
            "2. Test generation with new pricing: uv run curgen run "
            "--scenario=scenarios/teaching/cost_change_detection.yaml --output=./output --dry-run"
        )
        print("3. If issues persist, check logs and consider rolling back further")
    else:
        print("\n❌ Rollback failed!")
        exit(1)


if __name__ == "__main__":
    main()
