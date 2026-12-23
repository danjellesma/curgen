"""FluxDirector mixin: elb resource lifecycle methods.

Split out of the former monolithic director.py.
ELBDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    ELBResource,
    ELBStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class ELBDirectorMixin(DirectorCoreMixin):
    def _generate_load_balancer_id(self) -> str:
        """Generate a unique load balancer resource ID.

        Uses the seeded random generator to ensure deterministic IDs.

        Returns:
            A unique ID in the format elb-{17 hex chars}.
        """
        return f"elb-{self.world.random.randbytes(9).hex()[:17]}"

    def _generate_load_balancer_name(self, base_name: str | None = None) -> str:
        """Generate a unique load balancer name.

        Args:
            base_name: Optional base name for the load balancer.

        Returns:
            A unique load balancer name.
        """
        suffix = self.world.random.randbytes(4).hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return f"lb-{suffix}"

    def _generate_load_balancer_arn(
        self,
        lb_name: str,
        lb_type: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for a load balancer.

        Args:
            lb_name: The load balancer name.
            lb_type: Type of load balancer (application, network, gateway).
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full load balancer ARN.
        """
        # Map lb_type to ARN resource type prefix
        type_prefix = {"application": "app", "network": "net", "gateway": "gwy"}.get(lb_type, "app")
        lb_id = self.world.random.randbytes(8).hex()[:16]
        return f"arn:aws:elasticloadbalancing:{region}:{account_id}:loadbalancer/{type_prefix}/{lb_name}/{lb_id}"

    def _generate_dns_name(
        self,
        lb_name: str,
        lb_type: str,  # noqa: ARG002 - DNS name format does not vary by LB type
        region: str,
    ) -> str:
        """Generate a DNS name for a load balancer.

        Args:
            lb_name: The load balancer name.
            lb_type: Type of load balancer.
            region: The AWS region.

        Returns:
            The DNS name for the load balancer.
        """
        lb_id = self.world.random.randbytes(6).hex()[:12]
        return f"{lb_name}-{lb_id}.{region}.elb.amazonaws.com"

    def create_load_balancer(
        self,
        lb_type: str,
        scheme: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        name: str | None = None,
        lcu_hours: float = 0.0,
    ) -> str:
        """Create a new Elastic Load Balancer.

        Creates a new ELBResource in PROVISIONING state, adds it to the world state,
        notifies observers, and schedules the transition to ACTIVE state.

        Args:
            lb_type: Type of load balancer (application, network, gateway).
            scheme: Load balancer scheme (internet-facing, internal).
            account_id: AWS account ID for the load balancer.
            region: AWS region for the load balancer.
            tags: Optional tags to apply to the load balancer.
            name: Optional name for the load balancer.
            lcu_hours: Initial LCU-hours consumed per hour for usage-based billing.

        Returns:
            The resource ID of the newly created load balancer.
        """
        resource_id = self._generate_load_balancer_id()
        lb_name = self._generate_load_balancer_name(name)
        lb_arn = self._generate_load_balancer_arn(lb_name, lb_type, account_id, region)
        dns_name = self._generate_dns_name(lb_name, lb_type, region)
        current_time = self._get_simulation_time()

        # Create the load balancer in PROVISIONING state
        resource = ELBResource(
            id=resource_id,
            resource_type="elb",
            account_id=account_id,
            region=region,
            state=ResourceState.PROVISIONING,
            created_at=current_time,
            tags=tags or {},
            load_balancer_arn=lb_arn,
            load_balancer_name=lb_name,
            lb_type=lb_type,
            scheme=scheme,
            lcu_hours=lcu_hours,
            dns_name=dns_name,
            target_groups=[],
            state_transitions=[
                ELBStateTransition(state=ResourceState.PROVISIONING, timestamp=current_time)
            ],
        )

        # Add to world state
        self.world.add_resource(resource)

        # Track resource creation
        self.total_resources_created += 1

        # Notify observers of the initial PROVISIONING state
        self._notify_state_change(
            resource, ResourceState.PROVISIONING, ResourceState.PROVISIONING, current_time
        )

        # Schedule transition to ACTIVE (15-45 seconds delay)
        delay_seconds = self.world.random.randint(15, 45)
        self.env.process(self._transition_elb_to_active(resource_id, delay_seconds))

        return resource_id

    def _transition_elb_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an ELB from PROVISIONING to ACTIVE.

        Args:
            resource_id: The ID of the ELB to transition.
            delay_seconds: Delay in seconds before transition.

        Yields:
            SimPy timeout events.
        """
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None:
            logger.warning("Resource %s not found during transition", resource_id)
            return

        if not isinstance(resource, ELBResource):
            logger.warning("Resource %s is not a ELBResource", resource_id)
            return

        if resource.state != ResourceState.PROVISIONING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Update state and record transition
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            ELBStateTransition(state=ResourceState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_load_balancer(self, resource_id: str) -> bool:
        """Delete an Elastic Load Balancer.

        Transitions the load balancer to TERMINATED state.
        Only ACTIVE or FAILED load balancers can be deleted.

        Args:
            resource_id: The ID of the load balancer to delete.

        Returns:
            True if deletion was initiated, False if the load balancer
            cannot be deleted (not found or already terminated).
        """
        resource = self.world.get_resource(resource_id)
        if resource is None:
            logger.warning("delete_load_balancer: resource %s not found", resource_id)
            return False

        if not isinstance(resource, ELBResource):
            logger.warning(
                "delete_load_balancer: resource %s is %s, expected ELBResource",
                resource_id,
                type(resource).__name__,
            )
            return False

        if resource.state not in (ResourceState.ACTIVE, ResourceState.FAILED):
            logger.warning(
                "delete_load_balancer: resource %s in state %s, expected ACTIVE or FAILED",
                resource_id,
                resource.state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Transition directly to TERMINATED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            ELBStateTransition(state=ResourceState.TERMINATED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

        return True

    def update_load_balancer(
        self,
        resource_id: str,
        lcu_hours: float | None = None,
    ) -> bool:
        """Update a load balancer's LCU-hours (capacity units consumed per hour).

        Represents billing drift: traffic through the load balancer grows or
        shrinks over time, changing the bill without any infrastructure
        change. ELB has no UPDATING state, so this mutates the priced
        attribute synchronously (mirrors NAT Gateway's update_nat_gateway).

        Args:
            resource_id: The ID of the load balancer to update.
            lcu_hours: New LCU-hours consumed per hour.

        Returns:
            True if the update was applied, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ELBResource):
            logger.warning(
                "update_load_balancer: resource %s not found or not a ELBResource",
                resource_id,
            )
            return False

        if resource.state != ResourceState.ACTIVE:
            logger.warning(
                "update_load_balancer: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.state,
            )
            return False

        current_time = self._get_simulation_time()

        if lcu_hours is not None:
            resource.lcu_hours = lcu_hours
            self._demand_rebase(resource, "lcu_hours")
        self._record_billing_change(resource, current_time)

        # Same-state "transition" purely to notify the ground-truth observer
        # of the attribute change (no state enum change to drive here).
        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )

        return True
