"""FluxDirector mixin: cloudfront resource lifecycle methods.

Split out of the former monolithic director.py.
CloudFrontDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    CloudFrontDistributionResource,
    CloudFrontPriceClass,
    CloudFrontState,
    CloudFrontStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class CloudFrontDirectorMixin(DirectorCoreMixin):
    # ========== CloudFront Distribution Methods ==========

    def _generate_distribution_id(self) -> str:
        """Generate a unique CloudFront distribution ID.

        Returns:
            A distribution ID in the format EXXXXXXXXX (14 alphanumeric characters).
        """
        chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        suffix = "".join(self.world.random.choice(chars) for _ in range(13))
        return f"E{suffix}"

    def _generate_distribution_arn(
        self,
        distribution_id: str,
        account_id: str,
    ) -> str:
        """Generate an ARN for a CloudFront distribution.

        Note: CloudFront is a global service, so ARNs do not include a region.

        Args:
            distribution_id: The CloudFront distribution ID.
            account_id: The AWS account ID.

        Returns:
            The full distribution ARN.
        """
        return f"arn:aws:cloudfront::{account_id}:distribution/{distribution_id}"

    def _generate_cloudfront_domain_name(self, distribution_id: str) -> str:
        """Generate a CloudFront domain name for a distribution.

        Args:
            distribution_id: The CloudFront distribution ID.

        Returns:
            The CloudFront domain name (e.g., d111111abcdef8.cloudfront.net).
        """
        # Convert distribution ID to lowercase and use it as subdomain
        subdomain = distribution_id.lower()
        return f"{subdomain}.cloudfront.net"

    def create_cloudfront_distribution(
        self,
        account_id: str,
        region: str = "us-east-1",
        origin_domain: str | None = None,
        price_class: CloudFrontPriceClass = "PriceClass_All",
        enabled: bool = True,
        http_version: str = "http2",
        default_root_object: str = "index.html",
        monthly_requests: int = 1000000,
        data_transfer_gb: float = 100.0,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create a new CloudFront distribution.

        Creates a new CloudFrontDistributionResource in DEPLOYING state, adds it to
        the world state, notifies observers, and schedules the transition to DEPLOYED state.

        Args:
            account_id: AWS account ID for the distribution.
            region: AWS region for cost attribution (CloudFront is global).
            origin_domain: Domain name of the origin server.
            price_class: Price class for the distribution.
            enabled: Whether the distribution is enabled.
            http_version: HTTP version to use.
            default_root_object: Default root object.
            monthly_requests: Estimated monthly requests for cost calculation.
            data_transfer_gb: Estimated monthly data transfer in GB for cost calculation.
            tags: Optional tags to apply to the distribution.

        Returns:
            The resource ID (ARN) of the newly created CloudFront distribution.
        """
        distribution_id = self._generate_distribution_id()
        distribution_arn = self._generate_distribution_arn(distribution_id, account_id)
        domain_name = self._generate_cloudfront_domain_name(distribution_id)
        current_time = self._get_simulation_time()

        # Generate origin domain if not provided
        actual_origin_domain = origin_domain or f"origin-{distribution_id.lower()}.example.com"

        resource = CloudFrontDistributionResource(
            id=distribution_arn,
            resource_type="cloudfront",
            account_id=account_id,
            region=region,
            state=ResourceState.PENDING,
            created_at=current_time,
            tags=tags or {},
            distribution_id=distribution_id,
            distribution_arn=distribution_arn,
            domain_name=domain_name,
            origin_domain=actual_origin_domain,
            price_class=price_class,
            enabled=enabled,
            http_version=http_version,
            default_root_object=default_root_object,
            monthly_requests=monthly_requests,
            data_transfer_gb=data_transfer_gb,
            cloudfront_state=CloudFrontState.DEPLOYING,
        )

        resource.state_transitions.append(
            CloudFrontStateTransition(state=CloudFrontState.DEPLOYING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.PENDING, ResourceState.PENDING, current_time
        )

        # CloudFront distributions take 5-15 minutes to deploy, simulate with 60-180 seconds
        delay_seconds = self.world.random.randint(60, 180)
        self.env.process(self._transition_cloudfront_to_deployed(distribution_arn, delay_seconds))

        return distribution_arn

    def _transition_cloudfront_to_deployed(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a CloudFront distribution from DEPLOYING to DEPLOYED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, CloudFrontDistributionResource):
            logger.warning(
                "Resource %s not found or wrong type for CloudFrontDistribution transition",
                resource_id,
            )
            return

        if resource.cloudfront_state != CloudFrontState.DEPLOYING:
            logger.debug(
                "Resource %s in unexpected state %s", resource_id, resource.cloudfront_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.cloudfront_state = CloudFrontState.DEPLOYED
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            CloudFrontStateTransition(state=CloudFrontState.DEPLOYED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def disable_cloudfront_distribution(self, resource_id: str) -> bool:
        """Disable a CloudFront distribution.

        Transitions the distribution from DEPLOYED to DISABLING to DISABLED states.
        Only DEPLOYED distributions can be disabled.

        Args:
            resource_id: The ID (ARN) of the CloudFront distribution to disable.

        Returns:
            True if disable was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, CloudFrontDistributionResource):
            logger.warning(
                "disable_cloudfront_distribution: resource %s not found or not a CloudFrontDistributionResource",
                resource_id,
            )
            return False

        if resource.cloudfront_state != CloudFrontState.DEPLOYED:
            logger.warning(
                "disable_cloudfront_distribution: resource %s in state %s, expected DEPLOYED",
                resource_id,
                resource.cloudfront_state,
            )
            return False

        current_time = self._get_simulation_time()

        resource.cloudfront_state = CloudFrontState.DISABLING
        resource.enabled = False
        resource.state_transitions.append(
            CloudFrontStateTransition(state=CloudFrontState.DISABLING, timestamp=current_time)
        )
        self._record_billing_change(resource, current_time)

        self._notify_state_change(resource, resource.state, resource.state, current_time)

        # Disabling takes 5-10 minutes, simulate with 60-120 seconds
        delay_seconds = self.world.random.randint(60, 120)
        self.env.process(self._transition_cloudfront_to_disabled(resource_id, delay_seconds))

        return True

    def _transition_cloudfront_to_disabled(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a CloudFront distribution from DISABLING to DISABLED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, CloudFrontDistributionResource):
            logger.warning(
                "Resource %s not found or wrong type for CloudFrontDistribution transition",
                resource_id,
            )
            return

        if resource.cloudfront_state != CloudFrontState.DISABLING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.cloudfront_state
            )
            return

        current_time = self._get_simulation_time()

        resource.cloudfront_state = CloudFrontState.DISABLED
        resource.state_transitions.append(
            CloudFrontStateTransition(state=CloudFrontState.DISABLED, timestamp=current_time)
        )

        self._notify_state_change(resource, resource.state, resource.state, current_time)

    def delete_cloudfront_distribution(self, resource_id: str) -> bool:
        """Delete a CloudFront distribution.

        Transitions the distribution from DISABLED to DELETING to DELETED states.
        Only DISABLED distributions can be deleted (must be disabled first).

        Args:
            resource_id: The ID (ARN) of the CloudFront distribution to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, CloudFrontDistributionResource):
            logger.warning(
                "delete_cloudfront_distribution: resource %s not found or not a CloudFrontDistributionResource",
                resource_id,
            )
            return False

        # CloudFront distributions must be disabled before deletion
        if resource.cloudfront_state != CloudFrontState.DISABLED:
            logger.warning(
                "delete_cloudfront_distribution: resource %s in state %s, expected DISABLED",
                resource_id,
                resource.cloudfront_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.cloudfront_state = CloudFrontState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            CloudFrontStateTransition(state=CloudFrontState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        # Deletion takes 5-10 minutes, simulate with 60-120 seconds
        delay_seconds = self.world.random.randint(60, 120)
        self.env.process(self._transition_cloudfront_to_deleted(resource_id, delay_seconds))

        return True

    def _transition_cloudfront_to_deleted(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a CloudFront distribution from DELETING to DELETED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, CloudFrontDistributionResource):
            logger.warning(
                "Resource %s not found or wrong type for CloudFrontDistribution transition",
                resource_id,
            )
            return

        if resource.cloudfront_state != CloudFrontState.DELETING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.cloudfront_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.cloudfront_state = CloudFrontState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            CloudFrontStateTransition(state=CloudFrontState.DELETED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)
