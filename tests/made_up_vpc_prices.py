"""Made-up Amazon VPC prices. They are not AWS's.

Every rate is different, so a test that reads the wrong key gets the wrong answer, and each
is round enough to work an expected cost out by hand. Tests of what CURGen does with a price
use these; tests of the prices themselves read the bundled artifact.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.service_helpers import REGION

MADE_UP_VPC_RATES: dict[str, Any] = {
    "public_ipv4": {"in_use_hourly_price": 0.03, "idle_hourly_price": 0.07},
    "interface_endpoint": {
        "hourly_price": 0.11,
        "data_processing_per_gb": 0.05,
        "data_processing_per_gb_above": {"1000": 0.02, "3000": 0.01},
    },
    "transit_gateway": {"attachment_hourly_price": 0.13, "data_processing_per_gb": 0.04},
}


def made_up_pricing_file(directory: Path) -> Path:
    """Write an artifact that prices Amazon VPC in us-east-1 and nothing else."""
    path = directory / "made_up_pricing.json"
    services = {"vpc": {REGION: MADE_UP_VPC_RATES}}
    path.write_text(json.dumps({"version": "test", "services": services}))
    return path
