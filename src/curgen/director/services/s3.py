"""FluxDirector mixin: s3 resource lifecycle methods.

Split out of the former monolithic director.py.
S3DirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    ResourceState,
    S3BucketResource,
    S3BucketState,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping
    from datetime import datetime

    from curgen.models import S3StorageClass

from curgen.billing_interval import extract_billing_key
from curgen.director.core import DirectorCoreMixin
from curgen.naming import friendly_name
from curgen.s3_storage import (
    RETRIEVAL_CLASSES,
    S3Charge,
    YoungData,
    access_error,
    access_tiers_error,
    can_transition,
    charges_from_key,
    charges_key,
    merge_charges,
    normalize_access_tiers,
)
from curgen.usage_tiers import first_billed_hour

logger = logging.getLogger(__name__)


class S3DirectorMixin(DirectorCoreMixin):
    # ========== S3 Bucket Methods ==========

    def _generate_s3_bucket_name(self, base_name: str | None = None) -> str:
        """Generate a unique S3 bucket name.

        Args:
            base_name: Optional base name for the bucket.

        Returns:
            A unique bucket name.
        """
        raw = self.world.random.randbytes(6)
        suffix = raw.hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return friendly_name(int.from_bytes(raw, "big"), "bucket")

    def _generate_s3_bucket_arn(self, bucket_name: str) -> str:
        """Generate an ARN for an S3 bucket.

        S3 bucket ARNs are unique in that they don't include region or account.

        Args:
            bucket_name: The bucket name.

        Returns:
            The full bucket ARN.
        """
        return f"arn:aws:s3:::{bucket_name}"

    def create_s3_bucket(
        self,
        bucket_name: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        storage_class: str = "STANDARD",
        versioning_enabled: bool = False,
        encryption_enabled: bool = True,
        storage_gb: float | None = None,
        data_transfer_gb: float = 0.0,
        object_count: int = 0,
        retrieval_gb: float = 0.0,
        retrieval_speed: str | None = None,
        access_tiers: Mapping[str, float] | None = None,
    ) -> str:
        """Create a new S3 bucket.

        Creates a new S3BucketResource in CREATING state, adds it to the world state,
        notifies observers, and schedules the transition to ACTIVE state.

        Args:
            bucket_name: Name of the S3 bucket (must be globally unique).
            account_id: AWS account ID for the bucket.
            region: AWS region for the bucket.
            tags: Optional tags to apply to the bucket.
            storage_class: Default storage class for objects (STANDARD, STANDARD_IA, etc.).
            versioning_enabled: Whether to enable versioning.
            encryption_enabled: Whether to enable server-side encryption.
            storage_gb: Initial stored data in GB, converted to bytes with the same
                1,073,741,824-byte GiB conversion the update path uses. Omitted
                leaves the bucket empty.
            data_transfer_gb: Estimated monthly data transfer out to the internet in GB.
            object_count: Number of objects, which Intelligent-Tiering monitoring and
                lifecycle transitions are billed by.
            retrieval_gb: GB read per month from a class that bills retrieval.
            retrieval_speed: ``standard`` (the default) or ``bulk``, for GLACIER.
            access_tiers: Share of the data in each Intelligent-Tiering access tier.
                Omitted leaves it all in Frequent Access.

        Returns:
            The resource ID (bucket name) of the newly created bucket.

        Raises:
            ValueError: If retrieval or access tiers do not fit the storage class.
        """
        from curgen.models import (
            S3StateTransition,
            S3StorageClass,
        )

        problem = self._s3_access_problem(
            storage_class, retrieval_gb, retrieval_speed, access_tiers
        )
        if problem is not None:
            raise ValueError(problem)

        bucket_arn = self._generate_s3_bucket_arn(bucket_name)
        current_time = self._get_simulation_time()

        # Parse storage class
        storage_class_enum = S3StorageClass(storage_class)
        storage_bytes = int(storage_gb * 1_073_741_824) if storage_gb is not None else 0

        resource = S3BucketResource(
            id=bucket_name,
            resource_type="s3",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            bucket_name=bucket_name,
            bucket_arn=bucket_arn,
            storage_class=storage_class_enum,
            versioning_enabled=versioning_enabled,
            encryption_enabled=encryption_enabled,
            storage_bytes=storage_bytes,
            data_transfer_gb=data_transfer_gb,
            object_count=object_count,
            retrieval_gb=retrieval_gb,
            retrieval_speed=retrieval_speed or "standard",
            access_tiers=normalize_access_tiers(access_tiers),
            s3_state=S3BucketState.CREATING,
        )

        resource.state_transitions.append(
            S3StateTransition(state=S3BucketState.CREATING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # S3 bucket creation is typically fast (5-10 seconds)
        delay_seconds = self.world.random.randint(5, 10)
        self.env.process(self._transition_s3_bucket_to_active(resource.id, delay_seconds))

        return resource.id

    def _transition_s3_bucket_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an S3 bucket from CREATING to ACTIVE."""
        from curgen.models import S3StateTransition

        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, S3BucketResource):
            logger.warning(
                "Resource %s not found or wrong type for S3Bucket transition", resource_id
            )
            return

        if resource.s3_state != S3BucketState.CREATING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.s3_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.s3_state = S3BucketState.ACTIVE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            S3StateTransition(state=S3BucketState.ACTIVE, timestamp=current_time)
        )

        self._s3_young_data[resource.id] = YoungData()
        self._grow_s3_data(resource, current_time)
        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_s3_bucket(self, resource_id: str) -> bool:
        """Delete an S3 bucket.

        Transitions the bucket from ACTIVE to DELETING to DELETED states.
        Only ACTIVE and empty buckets can be deleted (for simulation purposes,
        we allow deletion regardless of object count).

        Args:
            resource_id: The ID (bucket name) of the bucket to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        from curgen.models import S3StateTransition

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, S3BucketResource):
            logger.warning(
                "delete_s3_bucket: resource %s not found or not an S3BucketResource", resource_id
            )
            return False

        if resource.s3_state != S3BucketState.ACTIVE:
            logger.warning(
                "delete_s3_bucket: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.s3_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state
        self._bill_s3_early_delete(resource, 0, current_time)
        self._s3_young_data.pop(resource.id, None)

        resource.s3_state = S3BucketState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            S3StateTransition(state=S3BucketState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        delay_seconds = self.world.random.randint(5, 15)
        self.env.process(self._transition_s3_bucket_to_deleted(resource_id, delay_seconds))

        return True

    def _transition_s3_bucket_to_deleted(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an S3 bucket from DELETING to DELETED."""
        from curgen.models import S3StateTransition

        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, S3BucketResource):
            logger.warning(
                "Resource %s not found or wrong type for S3Bucket transition", resource_id
            )
            return

        if resource.s3_state != S3BucketState.DELETING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.s3_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.s3_state = S3BucketState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            S3StateTransition(state=S3BucketState.DELETED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def update_s3_bucket_storage(
        self,
        resource_id: str,
        storage_bytes: int | None = None,
        object_count: int | None = None,
        storage_class: str | None = None,
    ) -> bool:
        """Update storage metrics for an S3 bucket.

        Simulates storage growth or changes to an S3 bucket. Data that leaves a class
        before its minimum storage duration is billed for the rest of it. A new storage
        class rewrites the bucket's data into it and bills no transition requests; see
        :meth:`transition_s3_bucket` for a lifecycle rule, which does.

        Args:
            resource_id: The ID (bucket name) of the bucket to update.
            storage_bytes: New total storage in bytes (optional).
            object_count: New object count (optional).
            storage_class: New default storage class (optional).

        Returns:
            True if update was successful, False otherwise.
        """
        from curgen.models import S3StorageClass

        resource = self._active_s3_bucket(resource_id, "update_s3_bucket_storage")
        if resource is None:
            return False

        current_time = self._get_simulation_time()
        target_class = resource.storage_class.value if storage_class is None else storage_class
        moves = target_class != resource.storage_class.value
        stored_after = resource.storage_bytes if storage_bytes is None else storage_bytes
        self._bill_s3_early_delete(resource, 0 if moves else stored_after, current_time)

        if storage_bytes is not None:
            resource.storage_bytes = storage_bytes

        if object_count is not None:
            resource.object_count = object_count

        if moves:
            self._set_s3_storage_class(resource, S3StorageClass(target_class))
        self._grow_s3_data(resource, current_time)

        if storage_bytes is not None:
            self._demand_rebase(resource, "storage_bytes")
        self._finish_s3_update(resource, current_time)
        return True

    def transition_s3_bucket(self, resource_id: str, storage_class: str) -> bool:
        """Move a bucket's objects to another storage class with a lifecycle transition.

        Bills one transition request per object, once. Data that leaves its class before
        the minimum storage duration is billed for the rest of it, and starts the new
        class's duration again.

        Args:
            resource_id: The ID (bucket name) of the bucket.
            storage_class: The class to move the objects into.

        Returns:
            True if the objects moved, False if there is no such active bucket or S3
            Lifecycle cannot make this transition.
        """
        from curgen.models import S3StorageClass

        resource = self._active_s3_bucket(resource_id, "transition_s3_bucket")
        if resource is None:
            return False
        if not can_transition(resource.storage_class.value, resource.access_tiers, storage_class):
            logger.warning(
                "transition_s3_bucket: S3 Lifecycle cannot move %s from %s to %s",
                resource_id,
                resource.storage_class.value,
                storage_class,
            )
            return False

        current_time = self._get_simulation_time()
        self._bill_s3_early_delete(resource, 0, current_time)
        if resource.object_count:
            self._bill_s3_once(
                resource,
                S3Charge("lifecycle_transition", storage_class, Decimal(resource.object_count)),
                current_time,
            )
        self._set_s3_storage_class(resource, S3StorageClass(storage_class))
        self._grow_s3_data(resource, current_time)
        self._finish_s3_update(resource, current_time)
        return True

    def update_s3_bucket_access(
        self,
        resource_id: str,
        retrieval_gb: float | None = None,
        retrieval_speed: str | None = None,
        access_tiers: Mapping[str, float] | None = None,
    ) -> bool:
        """Change how much is read from a cold bucket, or how Intelligent-Tiering divides one.

        Args:
            resource_id: The ID (bucket name) of the bucket.
            retrieval_gb: GB read per month.
            retrieval_speed: ``standard`` or ``bulk``, for GLACIER.
            access_tiers: Share of the data in each Intelligent-Tiering access tier.

        Returns:
            True if the change was applied, False if there is no such active bucket or its
            storage class does not have the setting.
        """
        resource = self._active_s3_bucket(resource_id, "update_s3_bucket_access")
        if resource is None:
            return False
        problem = self._s3_access_problem(
            resource.storage_class.value, retrieval_gb, retrieval_speed, access_tiers
        )
        if problem is not None:
            logger.warning("update_s3_bucket_access: %s: %s", resource_id, problem)
            return False

        if retrieval_gb is not None:
            resource.retrieval_gb = retrieval_gb
        if retrieval_speed is not None:
            resource.retrieval_speed = retrieval_speed
        if access_tiers is not None:
            resource.access_tiers = normalize_access_tiers(access_tiers)
        self._finish_s3_update(resource, self._get_simulation_time())
        return True

    def _active_s3_bucket(self, resource_id: str, method: str) -> S3BucketResource | None:
        """Return an active bucket, or ``None`` after warning that there is none."""
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, S3BucketResource):
            logger.warning(
                "%s: resource %s not found or not an S3BucketResource", method, resource_id
            )
            return None
        if resource.s3_state != S3BucketState.ACTIVE:
            logger.warning(
                "%s: resource %s in state %s, expected ACTIVE",
                method,
                resource_id,
                resource.s3_state,
            )
            return None
        return resource

    @staticmethod
    def _s3_access_problem(
        storage_class: str,
        retrieval_gb: float | None,
        retrieval_speed: str | None,
        access_tiers: Mapping[str, float] | None,
    ) -> str | None:
        """Return why a bucket of this class cannot be read as described, if it cannot."""
        if access_tiers is not None:
            problem = access_tiers_error(access_tiers)
            if problem is not None:
                return problem
        return access_error(
            storage_class,
            retrieval_gb=retrieval_gb,
            retrieval_speed=retrieval_speed,
            access_tiers=access_tiers,
        )

    @staticmethod
    def _set_s3_storage_class(bucket: S3BucketResource, storage_class: S3StorageClass) -> None:
        """Change the class, and drop the settings the new class does not have."""
        bucket.storage_class = storage_class
        bucket.access_tiers = ()
        if storage_class.value not in RETRIEVAL_CLASSES:
            bucket.retrieval_gb = 0.0
        bucket.retrieval_speed = "standard"

    def _grow_s3_data(self, bucket: S3BucketResource, timestamp: datetime) -> None:
        """Start the minimum storage duration of data that has just arrived."""
        young = self._s3_young_data.get(bucket.id)
        if young is not None:
            young.grow(
                bucket.storage_class.value, bucket.storage_bytes, first_billed_hour(timestamp)
            )

    def _bill_s3_early_delete(
        self, bucket: S3BucketResource, stored_after: int, timestamp: datetime
    ) -> None:
        """Bill what is left of the minimum duration of data that leaves the class now."""
        young = self._s3_young_data.get(bucket.id)
        if young is None or stored_after >= bucket.storage_bytes:
            return
        charge = young.shrink(
            bucket.storage_class.value,
            bucket.storage_bytes,
            stored_after,
            first_billed_hour(timestamp),
        )
        if charge is not None:
            self._bill_s3_once(bucket, charge, timestamp)

    def _bill_s3_once(
        self, bucket: S3BucketResource, charge: S3Charge, timestamp: datetime
    ) -> None:
        """Bill ``charge`` in the first hour at or after ``timestamp``."""
        hour = first_billed_hour(timestamp)
        recorded = self._interval_ledger.one_time_intervals(hour).get(bucket.id)
        earlier = charges_from_key(recorded.key) if recorded is not None else ()
        key = charges_key(extract_billing_key(bucket), merge_charges(earlier, (charge,)))
        self._interval_ledger.record_one_time(bucket, hour, key)

    def _finish_s3_update(self, resource: S3BucketResource, current_time: datetime) -> None:
        """Record a changed bucket's new billing key and tell the observers."""
        old_state = resource.state
        old_tags = dict(resource.tags)
        self._record_billing_change(resource, current_time)

        # An S3 bucket's bill follows storage_bytes and storage_class, so an
        # update changes cost without changing the base ResourceState. Record
        # a same-state transition so ground truth emits a state_change with
        # the cost delta (same pattern as update_ecs_service).
        self._notify_state_change(resource, old_state, old_state, current_time)

        # Notify via tag change for tracking purposes
        new_tags = {
            **old_tags,
            "_storage_bytes": str(resource.storage_bytes),
            "_object_count": str(resource.object_count),
        }
        resource.tags = new_tags
        self._notify_tag_change(resource, old_tags, new_tags, current_time)
        resource.tags = old_tags
