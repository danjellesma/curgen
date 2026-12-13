"""Tests for the instance-spec approximation used by split cost allocation.

The point of the module is that it is small and total: a handful of derived facts hold
for any name, exceptions beat the derivation, and nothing raises on nonsense. These
tests pin those behaviours rather than any particular instance's real hardware.
"""

from __future__ import annotations

import dataclasses

import pytest

from curgen.instance_specs import DEFAULT_SPEC, InstanceSpec, instance_spec


class TestDerivation:
    """vCPU comes from the size, memory from the family's GiB-per-vCPU ratio."""

    @pytest.mark.parametrize(
        ("instance_type", "vcpu", "memory_gib"),
        [
            ("m5.large", 2.0, 8.0),
            ("m5.4xlarge", 16.0, 64.0),
            ("m6i.24xlarge", 96.0, 384.0),
            ("c5.xlarge", 4.0, 8.0),
            ("c7g.16xlarge", 64.0, 128.0),
            ("r5.2xlarge", 8.0, 64.0),
            ("r6g.12xlarge", 48.0, 384.0),
            ("x1e.8xlarge", 32.0, 512.0),
            ("z1d.large", 2.0, 16.0),
            ("i3.4xlarge", 16.0, 128.0),
            ("d3.xlarge", 4.0, 32.0),
            ("hpc6a.48xlarge", 96.0, 384.0),
            ("inf2.xlarge", 4.0, 16.0),
            ("trn1.2xlarge", 8.0, 32.0),
        ],
    )
    def test_known_shapes(self, instance_type: str, vcpu: float, memory_gib: float) -> None:
        spec = instance_spec(instance_type)
        assert (spec.vcpu, spec.memory_gib) == (vcpu, memory_gib)

    def test_nxlarge_is_arithmetic(self) -> None:
        for n in (2, 4, 8, 12, 16):
            spec = instance_spec(f"m5.{n}xlarge")
            assert spec.vcpu == 4.0 * n
            assert spec.memory_gib == 4.0 * spec.vcpu

    def test_metal_is_treated_as_a_whole_host(self) -> None:
        assert instance_spec("m5.metal") == InstanceSpec(vcpu=96.0, memory_gib=384.0)
        assert instance_spec("m5.metal-24xl").vcpu == 96.0

    def test_family_led_the_burstable_way_is_not_burstable(self) -> None:
        # A family letter that merely starts with "t" must not pick up the burstable table.
        assert instance_spec("trn1.32xlarge").vcpu == 128.0


class TestOverrides:
    """The explicit table wins over the derivation where the ratio is wrong."""

    @pytest.mark.parametrize(
        ("instance_type", "vcpu", "memory_gib"),
        [
            ("t2.nano", 1.0, 0.5),
            ("t2.micro", 1.0, 1.0),
            ("t2.large", 2.0, 8.0),
            ("t3.micro", 2.0, 1.0),
            ("t3.small", 2.0, 2.0),
            ("t3.medium", 2.0, 4.0),
            ("t3.large", 2.0, 8.0),
            ("t3.xlarge", 4.0, 16.0),
            ("t3.2xlarge", 8.0, 32.0),
            ("t3a.medium", 2.0, 4.0),
            ("t4g.small", 2.0, 2.0),
            ("t4g.2xlarge", 8.0, 32.0),
        ],
    )
    def test_burstable(self, instance_type: str, vcpu: float, memory_gib: float) -> None:
        spec = instance_spec(instance_type)
        assert (spec.vcpu, spec.memory_gib) == (vcpu, memory_gib)

    @pytest.mark.parametrize(
        ("instance_type", "vcpu", "memory_gib"),
        [
            ("g5.xlarge", 4.0, 16.0),
            ("g5.2xlarge", 8.0, 32.0),
            ("p4d.24xlarge", 96.0, 1152.0),
            ("p5.48xlarge", 192.0, 2048.0),
            ("mac2.metal", 8.0, 24.0),
        ],
    )
    def test_non_linear_shapes(self, instance_type: str, vcpu: float, memory_gib: float) -> None:
        spec = instance_spec(instance_type)
        assert (spec.vcpu, spec.memory_gib) == (vcpu, memory_gib)

    def test_burstable_differs_from_the_family_ratio(self) -> None:
        # t3.micro through the t→4 derivation would be 2 vCPU / 8 GiB.
        assert instance_spec("t3.micro").memory_gib != 8.0


class TestFallback:
    """Unknown input degrades to a documented default instead of raising."""

    @pytest.mark.parametrize(
        "instance_type",
        ["", "   ", "m5", "m5.", ".large", "not-an-instance", "m5.enormous", "m5.large.extra"],
    )
    def test_garbage_returns_the_default(self, instance_type: str) -> None:
        assert instance_spec(instance_type) == DEFAULT_SPEC

    def test_default_is_documented_shape(self) -> None:
        assert InstanceSpec(vcpu=2.0, memory_gib=8.0) == DEFAULT_SPEC


class TestPurity:
    """The spec is a value: same input, same output, and immutable."""

    def test_case_and_whitespace_insensitive(self) -> None:
        assert instance_spec("M5.LARGE") == instance_spec(" m5.large ")

    def test_repeatable(self) -> None:
        assert instance_spec("c6i.8xlarge") == instance_spec("c6i.8xlarge")

    def test_frozen(self) -> None:
        spec = instance_spec("m5.large")
        with pytest.raises(dataclasses.FrozenInstanceError):
            spec.vcpu = 3.0  # type: ignore[misc]

    def test_memory_scales_with_vcpu_within_a_family(self) -> None:
        for n in (2, 4, 8):
            spec = instance_spec(f"r6i.{n}xlarge")
            assert spec.vcpu == 4 * n
            assert spec.memory_gib == 8 * spec.vcpu
