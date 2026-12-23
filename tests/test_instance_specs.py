"""The vCPU and memory approximation split cost allocation divides a host by.

vCPU follows from the size and memory from the family, explicit exceptions beat that rule, and
no name raises. The shapes below are the ones AWS publishes, or the rule's own answer where the
module documents an approximation (metal).
"""

from __future__ import annotations

import pytest

from curgen.instance_specs import DEFAULT_SPEC, InstanceSpec, instance_spec


@pytest.mark.parametrize(
    ("instance_type", "vcpu", "memory_gib"),
    [
        # Derived: 4 vCPU per "xlarge", times the family's GiB per vCPU.
        ("m5.large", 2, 8),
        ("m6i.24xlarge", 96, 384),
        ("c5.xlarge", 4, 8),
        ("c7g.16xlarge", 64, 128),
        ("r5.2xlarge", 8, 64),
        ("x1e.8xlarge", 32, 512),
        ("z1d.large", 2, 16),
        ("i3.4xlarge", 16, 128),
        ("d3.xlarge", 4, 32),
        ("inf2.xlarge", 4, 16),
        # Starts with "t", but is not burstable.
        ("trn1.32xlarge", 128, 512),
        # Whole hosts.
        ("m5.metal", 96, 384),
        ("m5.metal-24xl", 96, 384),
        # Burstable: at least 2 vCPU from t3 on, and memory that does not follow vCPU.
        ("t2.nano", 1, 0.5),
        ("t2.micro", 1, 1),
        ("t2.large", 2, 8),
        ("t3.micro", 2, 1),
        ("t3.medium", 2, 4),
        ("t3.xlarge", 4, 16),
        ("t3a.medium", 2, 4),
        ("t4g.2xlarge", 8, 32),
        # Exceptions to the family rule.
        ("g5.2xlarge", 8, 32),
        ("p4d.24xlarge", 96, 1152),
        ("p5.48xlarge", 192, 2048),
        ("hpc6a.48xlarge", 96, 384),
        ("mac2.metal", 8, 24),
        # Case and surrounding space do not matter.
        (" M5.LARGE ", 2, 8),
    ],
)
def test_known_shapes(instance_type: str, vcpu: float, memory_gib: float) -> None:
    assert instance_spec(instance_type) == InstanceSpec(vcpu=vcpu, memory_gib=memory_gib)


@pytest.mark.parametrize(
    "instance_type",
    ["", "   ", "m5", "m5.", ".large", "not-an-instance", "m5.enormous", "m5.large.extra"],
)
def test_a_name_that_does_not_parse_gets_the_documented_default(instance_type: str) -> None:
    assert instance_spec(instance_type) == DEFAULT_SPEC == InstanceSpec(vcpu=2.0, memory_gib=8.0)
