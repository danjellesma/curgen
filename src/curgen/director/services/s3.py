"""FluxDirector mixin: s3 resource lifecycle methods.

Split out of the former monolithic director.py.
S3DirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    ResourceState,
    S3BucketResource,
    S3BucketState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin
from curgen.naming import friendly_name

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

        Returns:
            The resource ID (bucket name) of the newly created bucket.
        """
        from curgen.models import (
            S3StateTransition,
            S3StorageClass,
        )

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
            object_count=0,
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

        Simulates storage growth or changes to an S3 bucket.

        Args:
            resource_id: The ID (bucket name) of the bucket to update.
            storage_bytes: New total storage in bytes (optional).
            object_count: New object count (optional).
            storage_class: New default storage class (optional).

        Returns:
            True if update was successful, False otherwise.
        """
        from curgen.models import S3StorageClass

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, S3BucketResource):
            logger.warning(
                "update_s3_bucket_storage: resource %s not found or not an S3BucketResource",
                resource_id,
            )
            return False

        if resource.s3_state != S3BucketState.ACTIVE:
            logger.warning(
                "update_s3_bucket_storage: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.s3_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state
        old_tags = dict(resource.tags)

        if storage_bytes is not None:
            resource.storage_bytes = storage_bytes

        if object_count is not None:
            resource.object_count = object_count

        if storage_class is not None:
            resource.storage_class = S3StorageClass(storage_class)

        if storage_bytes is not None:
            self._demand_rebase(resource, "storage_bytes")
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

        return True
