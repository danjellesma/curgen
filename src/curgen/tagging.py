"""Tag-based allocation realism: canonical tags projected into a messy bill.

Scenarios declare tag keys their cost-allocation model depends on. Real AWS bills do
not show those keys and values cleanly: some resources are untagged, required keys
are missing, a key is spelled several ways, values arrive re-cased, a tag activates
only after a migration date, and some keys are filled from a default instead of being
present on the resource. This module models that messiness as a deterministic
projection of each resource's canonical tags (``resource.tags``) into the tags a
renderer shows.

The projection is deliberately *read-only*: it never mutates ``resource.tags``.
Selectors, scripted ``modify_tags`` updates, ECS sizing plumbing (``_cpu`` /
``_memory``) and split-cost ECS host discovery all keep reading canonical tags, while
CUR 2.0, FOCUS and split-cost rows read the projected tags snapshotted by the billing
interval ledger. Ground truth records the canonical tags, alongside a
description of what the projection changed and when activation-gated keys appear.

Every choice is drawn from a string-seeded :class:`random.Random` rooted in the
scenario seed and the resource ID, never from the simulation's shared RNG, so adding a
tagging policy or changing its knobs cannot shift resource IDs or event timing.
"""

from __future__ import annotations

import random
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from curgen.service_names import UNIDENTIFIED_RESOURCE_TYPES
from curgen.timestamps import format_utc

if TYPE_CHECKING:
    from curgen.models import Resource
    from curgen.scenario import ScenarioConfig, SimulationConfig

#: Tag keys that belong to the platform rather than the customer's allocation
#: vocabulary and must never be dropped, renamed, re-cased or default-filled.
PROTECTED_TAG_KEYS: frozenset[str] = frozenset({"Name", "ecs-cluster"})


def is_protected_tag_key(key: str) -> bool:
    """Return whether a tag key is protected from projection.

    Underscore-prefixed keys are simulator-internal plumbing (for example ECS
    ``_cpu`` / ``_memory``), and :data:`PROTECTED_TAG_KEYS` holds platform keys
    the rest of CURGen relies on.

    Args:
        key: Tag key to test.

    Returns:
        True when the key must pass through the projector untouched.
    """
    return key.startswith("_") or key in PROTECTED_TAG_KEYS


def normalized_key_name(key: str) -> str:
    """Spell a tag key or cost category name the way AWS normalizes CUR 2.0 map keys.

    AWS documents that CUR 2.0 normalizes resource tag and cost category names, with
    the rules it uses for Athena column names: an underscore before each uppercase
    letter, lowercase, every other character an underscore, and no repeated, leading or
    trailing underscores. So ``CostCenter`` and ``cost-center`` are both
    ``cost_center``, and ``app.kubernetes.io/name`` is ``app_kubernetes_io_name``.

    Args:
        key: The name as the customer wrote it.

    Returns:
        The normalized name, without a source prefix.
    """
    spaced = re.sub(r"([A-Z])", r"_\1", key).lower()
    return re.sub(r"[\W_]+", "_", spaced).strip("_")


class TaggingPolicyConfig(BaseModel):
    """Scenario-level tagging realism policy.

    Attributes:
        required_tags: Cost-allocation tag keys the model expects on resources.
        default_tags: Projection-only fallback values filled when a key is absent.
        untagged_share: Per-resource probability of showing no customer tags except
            protected ones.
        missing_key_rate: Per-required-key probability of dropping a canonically present
            key.
        key_variants: Alternative spellings keyed by canonical tag key.
        key_variant_share: Probability a listed canonical key is shown with one of its
            variants.
        value_case_variant_share: Probability a value is shown re-cased.
        activation_days: Days after the simulation's UTC start date before a required
            key starts appearing.
    """

    model_config = ConfigDict(extra="forbid")

    required_tags: list[str] = Field(default_factory=list)
    default_tags: dict[str, str] = Field(default_factory=dict)
    untagged_share: float = Field(default=0.0, ge=0.0, le=1.0)
    missing_key_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    key_variants: dict[str, list[str]] = Field(default_factory=dict)
    key_variant_share: float = Field(default=0.0, ge=0.0, le=1.0)
    value_case_variant_share: float = Field(default=0.0, ge=0.0, le=1.0)
    activation_days: dict[str, Annotated[int, Field(ge=0)]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_policy(self) -> TaggingPolicyConfig:
        """Reject policy keys, variants and activation gates that cannot be applied.

        Protected keys are forbidden everywhere, variants cannot collide with any
        canonical key or with each other, and activation gates may only name a
        required tag. Failing at load time keeps a typo from silently doing nothing
        mid-run.
        """
        seen_required: set[str] = set()
        for tag in self.required_tags:
            if not tag:
                raise ValueError("tagging_policy.required_tags entries must be non-empty")
            if is_protected_tag_key(tag):
                raise ValueError(
                    f"tagging_policy.required_tags may not include protected tag {tag!r}"
                )
            if tag in seen_required:
                raise ValueError(f"tagging_policy.required_tags has duplicate tag {tag!r}")
            seen_required.add(tag)

        for key in sorted(self.default_tags):
            if not key:
                raise ValueError("tagging_policy.default_tags keys must be non-empty")
            if is_protected_tag_key(key):
                raise ValueError(
                    f"tagging_policy.default_tags may not include protected tag {key!r}"
                )

        for canonical in sorted(self.key_variants):
            if not canonical:
                raise ValueError("tagging_policy.key_variants keys must be non-empty")
            if is_protected_tag_key(canonical):
                raise ValueError(
                    f"tagging_policy.key_variants may not include protected tag {canonical!r}"
                )

        canonical_keys = set(self.required_tags) | set(self.default_tags) | set(self.key_variants)
        seen_variants: dict[str, str] = {}
        for canonical in sorted(self.key_variants):
            variants = self.key_variants[canonical]
            if not variants:
                raise ValueError(
                    f"tagging_policy.key_variants[{canonical!r}] must list at least one variant"
                )
            local_seen: set[str] = set()
            for variant in variants:
                if not variant:
                    raise ValueError(
                        f"tagging_policy.key_variants[{canonical!r}] has an empty variant"
                    )
                if is_protected_tag_key(variant):
                    raise ValueError(
                        f"tagging_policy.key_variants[{canonical!r}] may not use protected "
                        f"variant {variant!r}"
                    )
                if variant in local_seen:
                    raise ValueError(
                        f"tagging_policy.key_variants[{canonical!r}] repeats variant {variant!r}"
                    )
                local_seen.add(variant)
                if variant == canonical:
                    raise ValueError(
                        f"tagging_policy.key_variants[{canonical!r}] may not list its own "
                        f"canonical spelling {variant!r}"
                    )
                if variant in canonical_keys:
                    raise ValueError(
                        f"tagging_policy.key_variants[{canonical!r}] variant {variant!r} "
                        "collides with a canonical tag key"
                    )
                if variant in seen_variants:
                    raise ValueError(
                        f"tagging_policy.key_variants spelling {variant!r} appears under "
                        f"both {seen_variants[variant]!r} and {canonical!r}"
                    )
                seen_variants[variant] = canonical

        if self.key_variant_share > 0 and not self.key_variants:
            raise ValueError(
                "tagging_policy.key_variant_share is greater than 0 but key_variants is empty"
            )

        for key in sorted(self.activation_days):
            if not key:
                raise ValueError("tagging_policy.activation_days keys must be non-empty")
            if is_protected_tag_key(key):
                raise ValueError(
                    f"tagging_policy.activation_days may not include protected tag {key!r}"
                )
            if key not in seen_required:
                raise ValueError(
                    f"tagging_policy.activation_days key {key!r} must be listed in required_tags"
                )
        return self


def _as_utc(timestamp: datetime) -> datetime:
    """Return ``timestamp`` as a timezone-aware UTC datetime.

    Naive values are read as UTC, matching the director's clock convention.

    Args:
        timestamp: Timestamp to normalize.

    Returns:
        An equivalent UTC-aware datetime.
    """
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


def _canonical_customer_tags(tags: Mapping[str, str]) -> dict[str, str]:
    """Return a tag mapping's non-underscore canonical tags.

    Args:
        tags: Canonical tags to filter.

    Returns:
        A new dict of customer-visible canonical tags, including protected keys.
    """
    return {key: value for key, value in tags.items() if not key.startswith("_")}


@dataclass(frozen=True)
class _Projection:
    """The steady-state projection of one resource's canonical customer tags."""

    customer_tags: dict[str, str]
    untagged: bool
    dropped_keys: tuple[str, ...]
    key_spellings: dict[str, str]
    value_cases: dict[str, str]


class TaggingProjector:
    """Apply a resolved tagging policy deterministically to resources.

    Attributes:
        policy: The validated tagging policy being applied.
    """

    def __init__(
        self,
        *,
        policy: TaggingPolicyConfig,
        seed: int,
        simulation: SimulationConfig,
    ) -> None:
        self.policy = policy
        self._seed = seed
        start = simulation.start_date
        self._aware_clock = start.tzinfo is not None
        start_date_utc: date = _as_utc(start).date()
        self._activation_utc_by_key: dict[str, datetime] = {}
        for key, days in policy.activation_days.items():
            boundary_date = start_date_utc + timedelta(days=days)
            self._activation_utc_by_key[key] = datetime(
                boundary_date.year, boundary_date.month, boundary_date.day, tzinfo=UTC
            )

    @property
    def has_activation_days(self) -> bool:
        """Whether the policy gates any key behind an activation date."""
        return bool(self.policy.activation_days)

    def _to_clock(self, boundary_utc: datetime) -> datetime:
        """Return a UTC boundary in the scenario's naive or aware clock convention.

        Args:
            boundary_utc: UTC-aware activation boundary.

        Returns:
            A UTC-aware datetime for aware scenarios, or a naive UTC datetime for
            naive scenarios.
        """
        if self._aware_clock:
            return boundary_utc
        return boundary_utc.replace(tzinfo=None)

    def activation_timestamp(self, canonical_key: str) -> datetime:
        """Return the UTC-midnight boundary at which ``canonical_key`` activates.

        Args:
            canonical_key: A key declared in ``activation_days``.

        Returns:
            The activation boundary in the scenario's clock convention.

        Raises:
            KeyError: If ``canonical_key`` has no ``activation_days`` entry.
        """
        try:
            boundary = self._activation_utc_by_key[canonical_key]
        except KeyError:
            raise KeyError(
                f"Tag key {canonical_key!r} has no tagging_policy.activation_days entry"
            ) from None
        return self._to_clock(boundary)

    def latest_activation_boundary(self, timestamp: datetime) -> datetime | None:
        """Return the latest activation boundary at or before ``timestamp``.

        Args:
            timestamp: Simulation timestamp to compare.

        Returns:
            The latest boundary not after ``timestamp`` in the scenario's clock
            convention, or None when no boundary has been reached.
        """
        if not self._activation_utc_by_key:
            return None
        ts_utc = _as_utc(timestamp)
        latest = max(
            (boundary for boundary in self._activation_utc_by_key.values() if boundary <= ts_utc),
            default=None,
        )
        if latest is None:
            return None
        return self._to_clock(latest)

    def activation_boundaries_between(self, start: datetime, end: datetime) -> list[datetime]:
        """Return activation boundaries strictly inside ``(start, end)``.

        Args:
            start: Span start timestamp.
            end: Span end timestamp.

        Returns:
            Sorted, deduplicated boundaries in the scenario's clock convention.
        """
        if not self._activation_utc_by_key:
            return []
        start_utc = _as_utc(start)
        end_utc = _as_utc(end)
        boundaries = sorted(
            {
                boundary
                for boundary in self._activation_utc_by_key.values()
                if start_utc < boundary < end_utc
            }
        )
        return [self._to_clock(boundary) for boundary in boundaries]

    def _project_from_tags(self, resource_id: str, tags: Mapping[str, str]) -> _Projection:
        """Project canonical tags without activation gating.

        Args:
            resource_id: Resource ID seeding the deterministic draws.
            tags: Full canonical tag mapping, including protected/internal keys.

        Returns:
            The steady-state projection and ground-truth description metadata.
        """
        canonical = _canonical_customer_tags(tags)
        prefix = f"{self._seed}:tagging:{resource_id}"
        policy = self.policy

        if policy.untagged_share > 0:
            untagged_rng = random.Random(f"{prefix}:untagged")
            if untagged_rng.random() < policy.untagged_share:
                protected = {
                    key: value for key, value in canonical.items() if is_protected_tag_key(key)
                }
                dropped = tuple(sorted(key for key in canonical if not is_protected_tag_key(key)))
                return _Projection(
                    customer_tags=protected,
                    untagged=True,
                    dropped_keys=dropped,
                    key_spellings={},
                    value_cases={},
                )

        current: dict[str, str] = dict(canonical)
        dropped_list: list[str] = []
        if policy.missing_key_rate > 0:
            for required_key in sorted(policy.required_tags):
                if required_key not in current:
                    continue
                missing_rng = random.Random(f"{prefix}:missing:{required_key}")
                if missing_rng.random() < policy.missing_key_rate:
                    del current[required_key]
                    dropped_list.append(required_key)
        dropped_set = set(dropped_list)
        for key in sorted(policy.default_tags):
            if key in dropped_set:
                continue
            if key not in current:
                current[key] = policy.default_tags[key]

        key_spellings: dict[str, str] = {}
        projected: dict[str, str] = {}
        canonical_for_shown: dict[str, str] = {}
        blocked = set(tags) | set(current)
        for canonical_key in sorted(current):
            value = current[canonical_key]
            shown_key = canonical_key
            if policy.key_variant_share > 0 and canonical_key in policy.key_variants:
                variants = policy.key_variants[canonical_key]
                key_rng = random.Random(f"{prefix}:key:{canonical_key}")
                if key_rng.random() < policy.key_variant_share:
                    eligible = [variant for variant in variants if variant not in blocked]
                    if eligible:
                        shown_key = eligible[key_rng.randrange(len(eligible))]
                        key_spellings[canonical_key] = shown_key
            projected[shown_key] = value
            canonical_for_shown[shown_key] = canonical_key
            blocked.add(shown_key)

        value_cases: dict[str, str] = {}
        if policy.value_case_variant_share > 0:
            for shown_key in sorted(projected):
                canonical_key = canonical_for_shown[shown_key]
                if is_protected_tag_key(canonical_key) or is_protected_tag_key(shown_key):
                    continue
                value = projected[shown_key]
                case_rng = random.Random(f"{prefix}:case:{canonical_key}")
                if case_rng.random() < policy.value_case_variant_share:
                    candidates: list[str] = []
                    for candidate in (value.lower(), value.upper(), value.title()):
                        if candidate != value and candidate not in candidates:
                            candidates.append(candidate)
                    if candidates:
                        shown_value = candidates[case_rng.randrange(len(candidates))]
                        projected[shown_key] = shown_value
                        value_cases[canonical_key] = shown_value

        return _Projection(
            customer_tags=dict(sorted(projected.items())),
            untagged=False,
            dropped_keys=tuple(sorted(dropped_list)),
            key_spellings=dict(sorted(key_spellings.items())),
            value_cases=dict(sorted(value_cases.items())),
        )

    def project_tags_from_tags(
        self,
        resource_id: str,
        tags: Mapping[str, str],
        timestamp: datetime,
    ) -> dict[str, str]:
        """Return projected tags from a resource ID and tag snapshot.

        Internal underscore keys and protected keys pass through untouched. The
        result is a new dict; ``tags`` is never modified.

        Args:
            resource_id: Resource ID seeding the deterministic draws.
            tags: Canonical tag snapshot, including internal/protected keys.
            timestamp: Simulation timestamp used for activation gating.

        Returns:
            The full projected tag mapping for the billing ledger.
        """
        projection = self._project_from_tags(resource_id, tags)
        projected = dict(projection.customer_tags)
        if self.policy.activation_days:
            ts_utc = _as_utc(timestamp)
            for canonical_key in sorted(self.policy.activation_days):
                boundary = self._activation_utc_by_key[canonical_key]
                if ts_utc < boundary:
                    shown_key = projection.key_spellings.get(canonical_key, canonical_key)
                    projected.pop(shown_key, None)

        internal = {key: value for key, value in tags.items() if key.startswith("_")}
        result: dict[str, str] = {}
        for key in sorted(internal):
            result[key] = internal[key]
        for key in sorted(projected):
            result[key] = projected[key]
        return result

    def project_tags(self, resource: Resource, timestamp: datetime) -> dict[str, str]:
        """Return the tag mapping shown for ``resource`` at ``timestamp``.

        Delegates to :meth:`project_tags_from_tags` using the resource's current
        canonical tags. ``resource.tags`` is never modified.

        Args:
            resource: Resource whose canonical tags to project.
            timestamp: Simulation timestamp used for activation gating.

        Returns:
            The full projected tag mapping for the billing ledger.
        """
        return self.project_tags_from_tags(resource.id, resource.tags, timestamp)

    def tag_truth_entry(self, resource: Resource) -> dict[str, object]:
        """Return the ground-truth tag description for one resource.

        Activation is reported in its own map; the projected block describes the
        steady-state tags after all activation boundaries.

        Args:
            resource: Resource to describe.

        Returns:
            A JSON-serializable per-resource ground-truth entry.
        """
        canonical = _canonical_customer_tags(resource.tags)
        if resource.resource_type in UNIDENTIFIED_RESOURCE_TYPES:
            projection = _Projection({}, True, tuple(sorted(canonical)), {}, {})
        else:
            projection = self._project_from_tags(resource.id, resource.tags)
        return {
            "resource_id": resource.aws_id,
            "resource_type": resource.resource_type,
            "account_id": resource.account_id,
            "canonical_tags": dict(sorted(canonical.items())),
            "true_allocation": {
                required_key: canonical.get(required_key)
                for required_key in sorted(self.policy.required_tags)
            },
            "projected": {
                "untagged": projection.untagged,
                "dropped_keys": list(projection.dropped_keys),
                "key_spellings": dict(sorted(projection.key_spellings.items())),
                "value_cases": dict(sorted(projection.value_cases.items())),
            },
            "activation": {
                key: format_utc(self.activation_timestamp(key))
                for key in sorted(self.policy.activation_days)
            },
        }

    def tag_truth_document(self, resources: Iterable[Resource]) -> dict[str, object]:
        """Return the complete ``tag_truth.json`` document for a run.

        Args:
            resources: Resources to describe.

        Returns:
            The document with schema version, policy echo and resources sorted by
            resource ID. Resources that share an ID because its name was reused are in
            creation order, and each carries a ``created_at`` to tell them apart.
        """
        ordered = sorted(resources, key=lambda resource: (resource.aws_id, resource.lifetime))
        reused_ids = {resource.aws_id for resource in ordered if resource.lifetime > 1}
        entries = []
        for resource in ordered:
            entry = self.tag_truth_entry(resource)
            if resource.aws_id in reused_ids:
                entry["created_at"] = format_utc(resource.created_at)
            entries.append(entry)
        return {
            "schema_version": 1,
            "tagging_policy": self.policy.model_dump(mode="json"),
            "resources": entries,
        }


def resolve_tagging_policy(scenario: ScenarioConfig) -> TaggingProjector | None:
    """Resolve a scenario's tagging policy into a projector.

    Args:
        scenario: The validated scenario.

    Returns:
        A :class:`TaggingProjector` when ``tagging_policy`` is declared, otherwise
        None.
    """
    if scenario.tagging_policy is None:
        return None
    return TaggingProjector(
        policy=scenario.tagging_policy,
        seed=scenario.seed,
        simulation=scenario.simulation,
    )
