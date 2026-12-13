"""Approximate EC2 instance specs, derived from the instance type name.

The bundled pricing snapshot carries prices but no instance hardware, so split cost
allocation (see :mod:`curgen.split_cost`) has no vCPU or memory figure to divide a
container host's cost by. Rather than ship an exhaustive instance table that would
drift from AWS's catalogue, this module derives a plausible spec from the type name:
a size → vCPU table, multiplied by a per-family GiB-per-vCPU ratio, plus a short
list of explicit exceptions where that arithmetic is known to be wrong.

This is an approximation, used only to make split cost allocation data internally
consistent. It is not a source of truth for instance hardware and nothing else in
CURGen should read it.

Unknown or unparsable names fall back to :data:`DEFAULT_SPEC` (2 vCPU, 8 GiB)
instead of raising, so a scenario naming a made-up instance type still renders.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True)
class InstanceSpec:
    """vCPU count and memory footprint of an EC2 instance type."""

    vcpu: float
    memory_gib: float


#: Used for anything that does not parse as ``<family>.<size>`` or whose size is unknown.
DEFAULT_SPEC: Final[InstanceSpec] = InstanceSpec(vcpu=2.0, memory_gib=8.0)

#: vCPU by size suffix. ``<N>xlarge`` is handled arithmetically, not by this table.
_SIZE_VCPU: Final[dict[str, float]] = {
    "nano": 1.0,
    "micro": 1.0,
    "small": 1.0,
    "medium": 2.0,
    "large": 2.0,
    "xlarge": 4.0,
}

#: Every shape in the ``metal`` family is a whole host; 24xlarge-class is the largest
#: shape AWS publishes per family, so 96 vCPU is the closest single figure.
_METAL_VCPU: Final[float] = 96.0

_N_XLARGE: Final[re.Pattern[str]] = re.compile(r"^(\d+)xlarge$")

#: GiB of memory per vCPU, keyed on the family's leading letter(s). Real families vary
#: within a letter (``m5`` is 4 GiB/vCPU, ``m7g`` slightly more), so these are the
#: modal ratio for the letter rather than a per-type fact.
_FAMILY_MEMORY_RATIO: Final[dict[str, float]] = {
    "a": 2.0,  # a1, Arm general purpose
    "c": 2.0,  # compute optimised
    "d": 8.0,  # dense storage
    "f": 4.0,  # FPGA
    "g": 4.0,  # GPU
    "h": 4.0,  # Hadoop/EMR
    "i": 8.0,  # storage optimised (NVMe)
    "m": 4.0,  # general purpose
    "p": 8.0,  # GPU training
    "r": 8.0,  # memory optimised
    "t": 4.0,  # burstable; the common sizes are overridden below
    "x": 16.0,  # extra-large memory
    "z": 8.0,  # high frequency
}

#: Families whose name is longer than one letter, matched before the single-letter table.
_LONG_FAMILY_MEMORY_RATIO: Final[dict[str, float]] = {
    "hpc": 4.0,
    "inf": 4.0,
    "mac": 4.0,
    "trn": 4.0,
}

#: Ratio used for a family letter that is not in either table above.
_DEFAULT_RATIO: Final[float] = 4.0

#: Burstable families: vCPU by size. The size → vCPU ratio is not linear, because the
#: socket minimum is 2 vCPU from t3 onwards and 1 vCPU for t2's smallest shapes.
_BURSTABLE_VCPU: Final[dict[str, dict[str, float]]] = {
    "t2": {
        "nano": 1.0,
        "micro": 1.0,
        "small": 1.0,
        "medium": 2.0,
        "large": 2.0,
        "xlarge": 4.0,
        "2xlarge": 8.0,
    },
    "t3": {
        "nano": 2.0,
        "micro": 2.0,
        "small": 2.0,
        "medium": 2.0,
        "large": 2.0,
        "xlarge": 4.0,
        "2xlarge": 8.0,
    },
}

#: Memory by size for the burstable families: 0.5 GiB per vCPU for t2, 2 GiB per vCPU
#: from t3 up.
_BURSTABLE_MEMORY_GIB: Final[dict[str, float]] = {
    "nano": 0.5,
    "micro": 1.0,
    "small": 2.0,
    "medium": 4.0,
    "large": 8.0,
    "xlarge": 16.0,
    "2xlarge": 32.0,
}

#: t3a and t4g share t3's vCPU layout.
_BURSTABLE_FAMILIES: Final[dict[str, dict[str, float]]] = {
    "t2": _BURSTABLE_VCPU["t2"],
    "t3": _BURSTABLE_VCPU["t3"],
    "t3a": _BURSTABLE_VCPU["t3"],
    "t4g": _BURSTABLE_VCPU["t3"],
}

#: Explicit sizes for the burstable families, keyed by full instance type.
_BURSTABLE_SPECS: Final[dict[str, InstanceSpec]] = {
    f"{family}.{size}": InstanceSpec(vcpu=vcpu, memory_gib=_BURSTABLE_MEMORY_GIB[size])
    for family, sizes in _BURSTABLE_FAMILIES.items()
    for size, vcpu in sizes.items()
}

#: Shapes where the family ratio or the linear ``Nxlarge`` rule is visibly wrong and that
#: a scenario is likely to name: GPU shapes are not linear in the family letter, the HPC
#: generations each have their own vCPU curve, and Apple silicon is not a 96-vCPU host.
_EXCEPTION_SPECS: Final[dict[str, InstanceSpec]] = {
    "g5.xlarge": InstanceSpec(vcpu=4.0, memory_gib=16.0),
    "g5.2xlarge": InstanceSpec(vcpu=8.0, memory_gib=32.0),
    "p4d.24xlarge": InstanceSpec(vcpu=96.0, memory_gib=1152.0),
    "p5.48xlarge": InstanceSpec(vcpu=192.0, memory_gib=2048.0),
    "hpc6a.48xlarge": InstanceSpec(vcpu=96.0, memory_gib=384.0),
    "hpc7g.16xlarge": InstanceSpec(vcpu=64.0, memory_gib=128.0),
    "mac1.metal": InstanceSpec(vcpu=12.0, memory_gib=32.0),
    "mac2.metal": InstanceSpec(vcpu=8.0, memory_gib=24.0),
}

#: Every explicit exception, checked before the derivation rule.
_OVERRIDES: Final[dict[str, InstanceSpec]] = {**_BURSTABLE_SPECS, **_EXCEPTION_SPECS}


def _size_vcpu(size: str) -> float | None:
    """Return the vCPU count for a size suffix, or ``None`` if the suffix is unknown."""
    known = _SIZE_VCPU.get(size)
    if known is not None:
        return known
    if size.startswith("metal"):
        return _METAL_VCPU
    match = _N_XLARGE.match(size)
    if match is None:
        return None
    return 4.0 * int(match.group(1))


def _family_ratio(family: str) -> float:
    """Return the GiB-per-vCPU ratio for a family name such as ``m`` or ``inf``."""
    long_ratio = _LONG_FAMILY_MEMORY_RATIO.get(family)
    if long_ratio is not None:
        return long_ratio
    if not family:
        return _DEFAULT_RATIO
    return _FAMILY_MEMORY_RATIO.get(family[0], _DEFAULT_RATIO)


def _leading_letters(text: str) -> str:
    """Return the run of letters ``text`` starts with, lowercased (``hpc6a`` → ``hpc``)."""
    end = 0
    while end < len(text) and text[end].isalpha():
        end += 1
    return text[:end]


def instance_spec(instance_type: str) -> InstanceSpec:
    """Approximate the vCPU and memory of an EC2 instance type.

    Args:
        instance_type: An EC2 instance type, e.g. ``m5.large``, ``c7g.16xlarge``,
            ``t3.micro``, ``m5.metal``. Matching ignores case and surrounding space.

    Returns:
        The derived :class:`InstanceSpec`. Names that do not parse as
        ``<family>.<size>``, or that carry an unrecognised size, return
        :data:`DEFAULT_SPEC` (2 vCPU, 8 GiB) rather than raising.
    """
    key = instance_type.strip().lower()
    override = _OVERRIDES.get(key)
    if override is not None:
        return override

    family_part, _, size = key.partition(".")
    if not family_part or not size:
        return DEFAULT_SPEC
    vcpu = _size_vcpu(size)
    if vcpu is None:
        return DEFAULT_SPEC
    return InstanceSpec(vcpu=vcpu, memory_gib=vcpu * _family_ratio(_leading_letters(family_part)))
