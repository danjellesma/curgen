"""FluxDirector mixin: secrets_manager resource lifecycle methods.

Split out of the former monolithic director.py.
SecretsManagerDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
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
    SecretsManagerResource,
    SecretsManagerState,
    SecretsManagerStateTransition,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin
from curgen.naming import friendly_name

logger = logging.getLogger(__name__)


class SecretsManagerDirectorMixin(DirectorCoreMixin):
    # ========== Secrets Manager Methods ==========

    def _generate_secret_name(self, base_name: str | None = None) -> str:
        """Generate a unique Secrets Manager secret name.

        Args:
            base_name: Optional base name for the secret.

        Returns:
            A unique secret name.
        """
        raw = self.world.random.randbytes(4)
        suffix = raw.hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return friendly_name(int.from_bytes(raw, "big"), "secret")

    def _generate_secret_arn(
        self,
        secret_name: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for a Secrets Manager secret.

        Args:
            secret_name: The secret name.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full secret ARN with random suffix.
        """
        # AWS Secrets Manager ARNs have a 6-character random suffix
        random_suffix = self.world.random.randbytes(3).hex()
        return f"arn:aws:secretsmanager:{region}:{account_id}:secret:{secret_name}-{random_suffix}"

    def create_secret(
        self,
        secret_name: str,
        account_id: str,
        region: str,
        kms_key_id: str | None = None,
        rotation_enabled: bool = False,
        monthly_api_calls: int = 10000,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create a new Secrets Manager secret.

        Creates a new SecretsManagerResource in CREATING state, adds it to the world
        state, notifies observers, and schedules the transition to ACTIVE state.

        Args:
            secret_name: Name of the secret.
            account_id: AWS account ID.
            region: AWS region.
            kms_key_id: Optional KMS key ID for encryption.
            rotation_enabled: Whether automatic rotation is enabled.
            monthly_api_calls: Estimated monthly API calls for cost calculation.
            tags: Optional tags.

        Returns:
            The resource ID (ARN) of the newly created secret.
        """
        secret_arn = self._generate_secret_arn(secret_name, account_id, region)
        # Extract secret_id from ARN (the last part after :secret:)
        secret_id = secret_arn.split(":secret:")[-1]
        current_time = self._get_simulation_time()

        resource = SecretsManagerResource(
            id=secret_arn,
            resource_type="secretsmanager",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            secret_id=secret_id,
            secret_arn=secret_arn,
            secret_name=secret_name,
            kms_key_id=kms_key_id,
            rotation_enabled=rotation_enabled,
            monthly_api_calls=monthly_api_calls,
            secrets_state=SecretsManagerState.CREATING,
        )

        resource.state_transitions.append(
            SecretsManagerStateTransition(
                state=SecretsManagerState.CREATING, timestamp=current_time
            )
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # Secrets Manager secrets are typically available quickly
        delay_seconds = self.world.random.randint(2, 5)
        self.env.process(self._transition_secret_to_active(secret_arn, delay_seconds))

        return secret_arn

    def _transition_secret_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a Secrets Manager secret from CREATING to ACTIVE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, SecretsManagerResource):
            logger.warning(
                "Resource %s not found or wrong type for SecretsManager transition", resource_id
            )
            return

        if resource.secrets_state != SecretsManagerState.CREATING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.secrets_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.secrets_state = SecretsManagerState.ACTIVE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            SecretsManagerStateTransition(state=SecretsManagerState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_secret(self, resource_id: str) -> bool:
        """Delete a Secrets Manager secret.

        Transitions the secret from ACTIVE to DELETING to DELETED states.
        Only ACTIVE secrets can be deleted.

        Args:
            resource_id: The ID (ARN) of the secret to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, SecretsManagerResource):
            logger.warning(
                "delete_secret: resource %s not found or not a SecretsManagerResource", resource_id
            )
            return False

        if resource.secrets_state != SecretsManagerState.ACTIVE:
            logger.warning(
                "delete_secret: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.secrets_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.secrets_state = SecretsManagerState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            SecretsManagerStateTransition(
                state=SecretsManagerState.DELETING, timestamp=current_time
            )
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        # Secrets Manager deletion is quick
        delay_seconds = self.world.random.randint(2, 5)
        self.env.process(self._transition_secret_to_deleted(resource_id, delay_seconds))

        return True

    def _transition_secret_to_deleted(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a Secrets Manager secret from DELETING to DELETED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, SecretsManagerResource):
            logger.warning(
                "Resource %s not found or wrong type for SecretsManager transition", resource_id
            )
            return

        if resource.secrets_state != SecretsManagerState.DELETING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.secrets_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.secrets_state = SecretsManagerState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            SecretsManagerStateTransition(state=SecretsManagerState.DELETED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def update_secret(
        self,
        resource_id: str,
        monthly_api_calls: int | None = None,
        rotation_enabled: bool | None = None,
    ) -> bool:
        """Update a Secrets Manager secret's usage volume.

        Changes the monthly API call volume that drives the secret's price
        and/or whether automatic rotation is enabled, without any state
        transition (Secrets Manager has no UPDATING state).

        Args:
            resource_id: The ID (ARN) of the secret to update.
            monthly_api_calls: New estimated monthly API calls for cost calculation.
            rotation_enabled: New automatic rotation setting.

        Returns:
            True if the update was applied, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, SecretsManagerResource):
            logger.warning(
                "update_secret: resource %s not found or not a SecretsManagerResource",
                resource_id,
            )
            return False

        if resource.secrets_state != SecretsManagerState.ACTIVE:
            logger.warning(
                "update_secret: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.secrets_state,
            )
            return False

        current_time = self._get_simulation_time()

        if monthly_api_calls is not None:
            resource.monthly_api_calls = monthly_api_calls
            self._demand_rebase(resource, "monthly_api_calls")
        if rotation_enabled is not None:
            resource.rotation_enabled = rotation_enabled
        self._record_billing_change(resource, current_time)

        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )

        return True
