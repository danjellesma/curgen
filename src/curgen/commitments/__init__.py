"""AWS commitment models, normalization and pricing for CURGen.

This package covers the Reserved Instance and Savings Plan vocabulary a
scenario uses: the frozen commitment models, the AWS instance-size
normalization table, and the provider that turns a commitment into per-unit
hourly rates from the commitment pricing artifact.
"""

from __future__ import annotations

from curgen.commitments.engine import (
    HourAllocationResult,
    HourCommitmentSummary,
    WindowAllocationResult,
    allocate_hour,
    allocate_window,
)
from curgen.commitments.models import (
    Commitment,
    CommitmentFamily,
    CommitmentLedger,
    CommitmentTerm,
    PaymentOption,
    ReservedInstanceCommitment,
    RIOfferingClass,
    RIScope,
    SavingsPlanCommitment,
    SavingsPlanOfferingType,
    build_ri_arn,
    build_sp_arn,
    generate_ri_id,
    generate_sp_id,
    generate_subscription_id,
)
from curgen.commitments.normalization import (
    INSTANCE_SIZE_NORMALIZATION_FACTORS,
    METAL_NORMALIZATION_FACTORS,
    is_size_flexible,
    normalization_factor,
    parse_instance_family_and_size,
    rds_multi_az_multiplier,
    unit_normalization_factor,
)
from curgen.commitments.pricing import (
    CommitmentPricingProvider,
    CommitmentRates,
    SavingsPlanCommitmentSplit,
    get_sp_commitment_split,
    payment_option_split,
)
from curgen.commitments.records import (
    AllocatedUsageRow,
    CommitmentFeeRow,
    HourlyUsageRow,
    RIHourTally,
    uncovered_to_allocated,
)
from curgen.commitments.ri_allocator import (
    PeriodRIAccumulator,
    RIHourAllocationResult,
    allocate_ris_for_hour,
    ri_covers_row,
)
from curgen.commitments.sp_allocator import (
    SPHourAllocationResult,
    allocate_sps_for_hour,
    classify_sp_usage_component,
    sp_covers_row,
)

__all__ = [
    "INSTANCE_SIZE_NORMALIZATION_FACTORS",
    "METAL_NORMALIZATION_FACTORS",
    "AllocatedUsageRow",
    "Commitment",
    "CommitmentFamily",
    "CommitmentFeeRow",
    "CommitmentLedger",
    "CommitmentPricingProvider",
    "CommitmentRates",
    "CommitmentTerm",
    "HourAllocationResult",
    "HourCommitmentSummary",
    "HourlyUsageRow",
    "PaymentOption",
    "PeriodRIAccumulator",
    "RIHourAllocationResult",
    "RIHourTally",
    "RIOfferingClass",
    "RIScope",
    "ReservedInstanceCommitment",
    "SPHourAllocationResult",
    "SavingsPlanCommitment",
    "SavingsPlanCommitmentSplit",
    "SavingsPlanOfferingType",
    "WindowAllocationResult",
    "allocate_hour",
    "allocate_ris_for_hour",
    "allocate_sps_for_hour",
    "allocate_window",
    "build_ri_arn",
    "build_sp_arn",
    "classify_sp_usage_component",
    "generate_ri_id",
    "generate_sp_id",
    "generate_subscription_id",
    "get_sp_commitment_split",
    "is_size_flexible",
    "normalization_factor",
    "parse_instance_family_and_size",
    "payment_option_split",
    "rds_multi_az_multiplier",
    "ri_covers_row",
    "sp_covers_row",
    "uncovered_to_allocated",
    "unit_normalization_factor",
]
