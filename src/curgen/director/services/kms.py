"""FluxDirector mixin: kms resource lifecycle methods.

Split out of the former monolithic director.py.
KMSDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Literal

import simpy

from curgen.models import (
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import SECONDS_PER_HOUR, DirectorCoreMixin

logger = logging.getLogger(__name__)


class KMSDirectorMixin(DirectorCoreMixin):
    #: Latest deletion-schedule token per key ARN. A timer carries the token
    #: its request was scheduled with and only deletes the key while that token
    #: is still current, so cancelling or rescheduling invalidates older timers.
    #: Initialised lazily because this mixin has no constructor of its own.
    _kms_deletion_tokens: dict[str, object]

    def _kms_deletion_token_map(self) -> dict[str, object]:
        tokens: dict[str, object] | None = getattr(self, "_kms_deletion_tokens", None)
        if tokens is None:
            tokens = {}
            self._kms_deletion_tokens = tokens
        return tokens

    # ========== KMS Key Methods ==========

    def _generate_kms_key_id(self) -> str:
        """Generate a unique KMS key ID.

        Returns:
            A unique key ID in UUID format.
        """
        # KMS key IDs are UUIDs
        random_bytes = self.world.random.randbytes(16)
        hex_str = random_bytes.hex()
        return f"{hex_str[:8]}-{hex_str[8:12]}-{hex_str[12:16]}-{hex_str[16:20]}-{hex_str[20:32]}"

    def _generate_kms_key_arn(
        self,
        key_id: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for a KMS key.

        Args:
            key_id: The KMS key ID.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full key ARN.
        """
        return f"arn:aws:kms:{region}:{account_id}:key/{key_id}"

    def create_kms_key(
        self,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        alias: str | None = None,
        key_spec: Literal[
            "SYMMETRIC_DEFAULT", "RSA_2048", "RSA_4096", "ECC_NIST_P256"
        ] = "SYMMETRIC_DEFAULT",
        key_usage: Literal["ENCRYPT_DECRYPT", "SIGN_VERIFY"] = "ENCRYPT_DECRYPT",
        key_manager: Literal["CUSTOMER", "AWS"] = "CUSTOMER",
        monthly_requests: int = 10000,
        description: str = "",
    ) -> str:
        """Create a new KMS key.

        Creates a new KMSKeyResource in CREATING state, adds it to the world state,
        notifies observers, and schedules the transition to ENABLED state.

        Args:
            account_id: AWS account ID for the key.
            region: AWS region for the key.
            tags: Optional tags to apply to the key.
            alias: Optional alias for the key (e.g., alias/my-key).
            key_spec: Key specification (SYMMETRIC_DEFAULT, RSA_2048, RSA_4096, ECC_NIST_P256).
            key_usage: Key usage type (ENCRYPT_DECRYPT, SIGN_VERIFY).
            key_manager: Key manager (CUSTOMER or AWS). AWS managed keys bill requests only.
            monthly_requests: Estimated monthly API requests for cost calculation.
            description: Optional description of the key.

        Returns:
            The resource ID (ARN) of the newly created key.
        """
        from curgen.models import KMSKeyResource, KMSKeyState, KMSStateTransition

        key_id = self._generate_kms_key_id()
        key_arn = self._generate_kms_key_arn(key_id, account_id, region)
        current_time = self._get_simulation_time()

        resource = KMSKeyResource(
            id=key_arn,
            resource_type="kms",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            key_id=key_id,
            key_arn=key_arn,
            alias=alias,
            key_spec=key_spec,
            key_usage=key_usage,
            key_manager=key_manager,
            monthly_requests=monthly_requests,
            kms_state=KMSKeyState.CREATING,
            description=description,
        )

        resource.state_transitions.append(
            KMSStateTransition(state=KMSKeyState.CREATING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # KMS keys are created almost instantly (1-5 seconds)
        delay_seconds = self.world.random.randint(1, 5)
        self.env.process(self._transition_kms_to_enabled(key_arn, delay_seconds))

        return key_arn

    def _transition_kms_to_enabled(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a KMS key from CREATING to ENABLED."""
        from curgen.models import KMSKeyResource, KMSKeyState, KMSStateTransition

        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, KMSKeyResource):
            logger.warning("Resource %s not found or wrong type for KMSKey transition", resource_id)
            return

        if resource.kms_state != KMSKeyState.CREATING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.kms_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.kms_state = KMSKeyState.ENABLED
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            KMSStateTransition(state=KMSKeyState.ENABLED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def disable_kms_key(self, resource_id: str) -> bool:
        """Disable a KMS key.

        Transitions the key from ENABLED to DISABLED state.
        Only ENABLED keys can be disabled.

        Args:
            resource_id: The ID (ARN) of the key to disable.

        Returns:
            True if disabling was successful, False otherwise.
        """
        from curgen.models import KMSKeyResource, KMSKeyState, KMSStateTransition

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, KMSKeyResource):
            logger.warning(
                "disable_kms_key: resource %s not found or not a KMSKeyResource", resource_id
            )
            return False

        if resource.key_manager == "AWS":
            logger.warning(
                "disable_kms_key: resource %s is an AWS managed key and cannot be disabled",
                resource_id,
            )
            return False

        if resource.kms_state != KMSKeyState.ENABLED:
            logger.warning(
                "disable_kms_key: resource %s in state %s, expected ENABLED",
                resource_id,
                resource.kms_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.kms_state = KMSKeyState.DISABLED
        self.world.update_resource_state(resource.id, ResourceState.STOPPED, current_time)
        resource.state_transitions.append(
            KMSStateTransition(state=KMSKeyState.DISABLED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.STOPPED, current_time)

        return True

    def enable_kms_key(self, resource_id: str) -> bool:
        """Enable a disabled KMS key.

        Transitions the key from DISABLED to ENABLED state.
        Only DISABLED keys can be enabled.

        Args:
            resource_id: The ID (ARN) of the key to enable.

        Returns:
            True if enabling was successful, False otherwise.
        """
        from curgen.models import KMSKeyResource, KMSKeyState, KMSStateTransition

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, KMSKeyResource):
            logger.warning(
                "enable_kms_key: resource %s not found or not a KMSKeyResource", resource_id
            )
            return False

        if resource.kms_state != KMSKeyState.DISABLED:
            logger.warning(
                "enable_kms_key: resource %s in state %s, expected DISABLED",
                resource_id,
                resource.kms_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.kms_state = KMSKeyState.ENABLED
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            KMSStateTransition(state=KMSKeyState.ENABLED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

        return True

    def delete_kms_key(self, resource_id: str, pending_window_days: int = 30) -> bool:
        """Schedule a KMS key for deletion.

        Transitions the key from ENABLED or DISABLED to PENDING_DELETION state.
        The key will be actually deleted after the pending window.

        Args:
            resource_id: The ID (ARN) of the key to delete.
            pending_window_days: Number of days before actual deletion (7-30).

        Returns:
            True if deletion scheduling was successful, False otherwise.
        """
        from curgen.models import KMSKeyResource, KMSKeyState, KMSStateTransition

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, KMSKeyResource):
            logger.warning(
                "delete_kms_key: resource %s not found or not a KMSKeyResource", resource_id
            )
            return False

        if resource.key_manager == "AWS":
            logger.warning(
                "delete_kms_key: resource %s is an AWS managed key and cannot be deleted",
                resource_id,
            )
            return False

        if resource.kms_state not in (KMSKeyState.ENABLED, KMSKeyState.DISABLED):
            logger.warning(
                "delete_kms_key: resource %s in state %s, expected ENABLED or DISABLED",
                resource_id,
                resource.kms_state,
            )
            return False

        # Clamp pending window to valid range
        pending_window_days = max(7, min(30, pending_window_days))

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.kms_state = KMSKeyState.PENDING_DELETION
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.deletion_date = current_time + timedelta(days=pending_window_days)
        resource.state_transitions.append(
            KMSStateTransition(state=KMSKeyState.PENDING_DELETION, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        # Schedule actual deletion (in simulation, we use a shorter time - 1 hour per day)
        # For a 30-day window, this would be 30 hours in simulation time.
        delay_seconds = pending_window_days * SECONDS_PER_HOUR
        token = object()
        self._kms_deletion_token_map()[resource_id] = token
        self.env.process(self._transition_kms_to_deleted(resource_id, delay_seconds, token))

        return True

    def _transition_kms_to_deleted(
        self, resource_id: str, delay_seconds: int, token: object
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a KMS key from PENDING_DELETION to DELETED."""
        from curgen.models import KMSKeyResource, KMSKeyState, KMSStateTransition

        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, KMSKeyResource):
            logger.warning("Resource %s not found or wrong type for KMSKey transition", resource_id)
            return

        if self._kms_deletion_token_map().get(resource_id) is not token:
            logger.debug(
                "Resource %s deletion timer is stale: schedule was cancelled or replaced",
                resource_id,
            )
            return

        if resource.kms_state != KMSKeyState.PENDING_DELETION:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.kms_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.kms_state = KMSKeyState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            KMSStateTransition(state=KMSKeyState.DELETED, timestamp=current_time)
        )
        self._kms_deletion_token_map().pop(resource_id, None)

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def cancel_kms_key_deletion(self, resource_id: str) -> bool:
        """Cancel a scheduled KMS key deletion.

        Transitions the key from PENDING_DELETION back to DISABLED state.

        Args:
            resource_id: The ID (ARN) of the key to cancel deletion for.

        Returns:
            True if cancellation was successful, False otherwise.
        """
        from curgen.models import KMSKeyResource, KMSKeyState, KMSStateTransition

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, KMSKeyResource):
            logger.warning(
                "cancel_kms_key_deletion: resource %s not found or not a KMSKeyResource",
                resource_id,
            )
            return False

        if resource.kms_state != KMSKeyState.PENDING_DELETION:
            logger.warning(
                "cancel_kms_key_deletion: resource %s in state %s, expected PENDING_DELETION",
                resource_id,
                resource.kms_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.kms_state = KMSKeyState.DISABLED
        self.world.update_resource_state(resource.id, ResourceState.STOPPED, current_time)
        resource.deletion_date = None
        self._kms_deletion_token_map().pop(resource_id, None)
        resource.state_transitions.append(
            KMSStateTransition(state=KMSKeyState.DISABLED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.STOPPED, current_time)

        return True
