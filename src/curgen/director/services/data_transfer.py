"""FluxDirector mixin: scenario-declared inter-AZ data transfer.

AWS bills traffic between Availability Zones of one region from both ends:
each side pays ``DataTransfer-Regional-Bytes`` at the same per-GB rate, in the
Availability Zone its own resource sits in. A scenario declares a flow as a
source selector, a destination selector and one-way GB per hour; the director
turns it into two synthetic :class:`~curgen.models.DataTransferResource`
sides per distinct zone pair, one billed in the source zone and one in the
destination zone, so the interval ledger and every renderer see AWS's
two-sided charge.

Flow groups are resolved once, at the flow's ``start_hour``, and kept for the
flow's lifetime: traffic follows the groups present when the flow starts.
Pattern-driven flows re-price their synthetic sides every hour and notify
observers of the change, so ground truth's per-event deltas reconcile with its
hourly checkpoints. Nothing here draws from ``world.random``: every ID is
derived from the flow and zone-pair index.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from curgen.director.core import DirectorCoreMixin
from curgen.expansion import UsageGeneratorSpec
from curgen.models import DataTransferResource, Resource, ResourceState
from curgen.scenario import InterAZTransferConfig
from curgen.selector import select_resources
from curgen.zones import resolve_availability_zone

logger = logging.getLogger(__name__)

#: Resource types AWS prices per Availability Zone. A flow can only split its
#: declared GB/hour across zones when its selectors resolve to these; a
#: regional or global resource (S3, Lambda, ...) has no zone to bill in. Mirrors
#: the zonal product list CUR 2.0 and FOCUS use.
ZONAL_TRAFFIC_RESOURCE_TYPES: frozenset[str] = frozenset(
    {"ec2", "ebs", "rds", "elasticache", "opensearch", "redshift"}
)

#: ``line_item_product_family``/diagnostic label for one rendered side.
_TRAFFIC_ACTION = "inter_az_traffic"


@dataclass
class _TrafficFlowState:
    """Runtime state of one declared flow.

    Attributes:
        flow: The validated scenario declaration.
        spec: The usage-generator spec built from ``flow.pattern``.
        started: Whether the synthetic resources have been created.
        ended: Whether the flow reached its ``end_hour`` and was terminated.
        skipped: Whether start-up diagnostics decided the flow cannot run. A
            skipped flow is not retried, so a broken selector reports once.
        resource_ids: Synthetic resource IDs this flow currently bills.
        pair_count: Number of cross-zone pairs the GB/hour is split across.
    """

    flow: InterAZTransferConfig
    spec: UsageGeneratorSpec | None = None
    started: bool = False
    ended: bool = False
    skipped: bool = False
    resource_ids: list[str] = field(default_factory=list)
    pair_count: int = 0


class TrafficDirectorMixin(DirectorCoreMixin):
    """Director methods that turn declared inter-AZ flows into billed usage."""

    def _update_traffic(self, hour: int, timestamp: datetime) -> None:
        """Advance every declared traffic flow for one simulation hour.

        Called from the hour tick after scripted events and before the hour
        boundary, so a flow that starts at this hour bills the hour beginning
        at ``timestamp`` and a pattern change re-prices from the same point.

        Args:
            hour: The simulation hour (0-indexed).
            timestamp: The simulation timestamp at this hour boundary.
        """
        traffic = self.scenario.traffic
        if traffic is None or not traffic.inter_az:
            return
        if not self._traffic_states:
            self._traffic_states = [_TrafficFlowState(flow=flow) for flow in traffic.inter_az]
        for index, state in enumerate(self._traffic_states):
            typed_state: _TrafficFlowState = state
            if typed_state.skipped or typed_state.ended:
                continue
            if not typed_state.started:
                if hour < typed_state.flow.start_hour:
                    continue
                if not self._start_traffic_flow(index, typed_state, hour, timestamp):
                    continue
            end_hour = typed_state.flow.end_hour
            if end_hour is not None and hour >= end_hour:
                self._stop_traffic_flow(typed_state, timestamp)
                continue
            self._update_traffic_value(typed_state, hour, timestamp)

    def _start_traffic_flow(
        self,
        flow_index: int,
        state: _TrafficFlowState,
        hour: int,
        timestamp: datetime,
    ) -> bool:
        """Resolve a flow's groups and create its synthetic billed sides.

        Args:
            flow_index: Position of the flow in ``traffic.inter_az``.
            state: The flow's runtime state, mutated on success.
            hour: The simulation hour the flow starts.
            timestamp: The simulation timestamp of that hour.

        Returns:
            True when resources were created, False when the flow was skipped.
        """
        flow = state.flow
        source = self._select_traffic_group(flow.from_selector, flow.account_id)
        if not source:
            self._record_traffic_skip(flow, hour, "source selector matched no zonal resources")
            state.skipped = True
            return False
        destination = self._select_traffic_group(flow.to_selector, flow.account_id)
        if not destination:
            self._record_traffic_skip(flow, hour, "destination selector matched no zonal resources")
            state.skipped = True
            return False

        regions = {resource.region for resource in (*source, *destination)}
        if len(regions) != 1:
            self._record_traffic_skip(
                flow,
                hour,
                f"selected resources span multiple regions: {', '.join(sorted(regions))}",
            )
            state.skipped = True
            return False
        region = next(iter(regions))

        source_zones = self._traffic_representatives(source)
        destination_zones = self._traffic_representatives(destination)
        if not source_zones or not destination_zones:
            self._record_traffic_skip(flow, hour, "selected resources have no Availability Zone")
            state.skipped = True
            return False

        pairs = [
            (from_zone, to_zone)
            for from_zone in sorted(source_zones)
            for to_zone in sorted(destination_zones)
            if from_zone != to_zone
        ]
        if not pairs:
            self._record_traffic_skip(
                flow,
                hour,
                "every source and destination pair is in the same Availability Zone",
            )
            state.skipped = True
            return False

        state.pair_count = len(pairs)
        state.spec = self._traffic_spec(flow)
        gb_per_pair = self._traffic_gb_per_side(state, 0)
        for pair_index, (from_zone, to_zone) in enumerate(pairs):
            source_resource = source_zones[from_zone]
            destination_resource = destination_zones[to_zone]
            self._create_traffic_side(
                resource_id=f"dt-{flow_index}-{pair_index}-out",
                representative=source_resource,
                region=region,
                billed_zone=from_zone,
                from_zone=from_zone,
                to_zone=to_zone,
                from_region_code=region,
                to_region_code=region,
                gb_per_hour=gb_per_pair,
                flow_name=flow.name,
                timestamp=timestamp,
                state=state,
            )
            self._create_traffic_side(
                resource_id=f"dt-{flow_index}-{pair_index}-in",
                representative=destination_resource,
                region=region,
                billed_zone=to_zone,
                from_zone=from_zone,
                to_zone=to_zone,
                from_region_code=region,
                to_region_code=region,
                gb_per_hour=gb_per_pair,
                flow_name=flow.name,
                timestamp=timestamp,
                state=state,
            )
        state.started = True
        return True

    def _select_traffic_group(self, selector: str, account_id: str | None) -> list[Resource]:
        """Select a flow's side, narrowed to zonal resources and one account.

        Args:
            selector: The flow's selector string.
            account_id: Optional account filter.

        Returns:
            Matching active zonal resources, in resource-ID order.
        """
        selected = select_resources(
            self.world, selector, len(self.world.resources), resource_type=None
        )
        return [
            resource
            for resource in selected
            if resource.resource_type in ZONAL_TRAFFIC_RESOURCE_TYPES
            and (account_id is None or resource.account_id == account_id)
        ]

    @staticmethod
    def _traffic_representatives(resources: list[Resource]) -> dict[str, Resource]:
        """Pick one deterministic representative per distinct zone.

        The lowest resource ID in each zone wins, so the same estate always
        produces the same synthetic account, tags and IDs.

        Args:
            resources: The flow-side resources, already filtered.

        Returns:
            A zone-to-representative map, empty when nothing resolves a zone.
        """
        representatives: dict[str, Resource] = {}
        for resource in sorted(resources, key=lambda item: item.id):
            zone = resolve_availability_zone(
                resource.aws_id, resource.region, resource.availability_zone
            )
            if zone is not None and zone not in representatives:
                representatives[zone] = resource
        return representatives

    @staticmethod
    def _traffic_spec(flow: InterAZTransferConfig) -> UsageGeneratorSpec:
        """Build the usage-curve spec for a flow's pattern block."""
        pattern = flow.pattern
        return UsageGeneratorSpec(
            pattern=pattern.type,
            base_value=flow.gb_per_hour,
            growth_rate=pattern.growth_rate,
            amplitude=pattern.amplitude,
            period_hours=pattern.period_hours,
            step_hour=pattern.step_hour,
            seed=pattern.seed,
            noise_scale=pattern.noise_scale,
            min_value=pattern.min_gb_per_hour,
            max_value=pattern.max_gb_per_hour,
            target_attribute="gb_per_hour",
        )

    @staticmethod
    def _traffic_gb_per_side(state: _TrafficFlowState, hour_offset: int) -> float:
        """Evaluate the pattern and split it across the flow's zone pairs."""
        spec = state.spec
        if spec is None:
            return 0.0
        evaluated = spec.evaluate(hour_offset)
        if isinstance(evaluated, list):
            evaluated = evaluated[0]
        value = max(0.0, float(evaluated))
        return value / state.pair_count

    def _create_traffic_side(
        self,
        *,
        resource_id: str,
        representative: Resource,
        region: str,
        billed_zone: str,
        from_zone: str,
        to_zone: str,
        from_region_code: str,
        to_region_code: str,
        gb_per_hour: float,
        flow_name: str | None,
        timestamp: datetime,
        state: _TrafficFlowState,
    ) -> None:
        """Add one synthetic side of a connection and open its billing interval.

        Args:
            resource_id: Deterministic synthetic ID.
            representative: The real resource whose account and tags are copied.
            region: The region both groups share.
            billed_zone: The zone this side bills in.
            from_zone: Source Availability Zone of the connection.
            to_zone: Destination Availability Zone of the connection.
            from_region_code: Source region code.
            to_region_code: Destination region code.
            gb_per_hour: GB this side bills each hour.
            flow_name: The scenario flow name, if any.
            timestamp: Creation timestamp and interval start.
            state: The flow's runtime state, which records the new ID.
        """
        resource = DataTransferResource(
            id=resource_id,
            account_id=representative.account_id,
            region=region,
            state=ResourceState.ACTIVE,
            created_at=timestamp,
            tags=dict(representative.tags),
            availability_zone=billed_zone,
            from_zone=from_zone,
            to_zone=to_zone,
            from_region_code=from_region_code,
            to_region_code=to_region_code,
            gb_per_hour=gb_per_hour,
            flow=flow_name,
        )
        self.world.add_resource(resource)
        self.total_resources_created += 1
        state.resource_ids.append(resource.id)
        self._record_billing_change(resource, timestamp)
        self._notify_state_change(resource, ResourceState.PENDING, ResourceState.ACTIVE, timestamp)

    def _update_traffic_value(
        self, state: _TrafficFlowState, hour: int, timestamp: datetime
    ) -> None:
        """Re-price every side of a running flow, notifying on a real change.

        Args:
            state: The running flow's state.
            hour: The simulation hour.
            timestamp: The hour's timestamp, used for the interval split and the
                ground-truth event.
        """
        gb_per_side = self._traffic_gb_per_side(state, hour - state.flow.start_hour)
        for resource_id in state.resource_ids:
            resource = self.world.get_resource(resource_id)
            if not isinstance(resource, DataTransferResource):
                continue
            if resource.gb_per_hour == gb_per_side:
                continue
            resource.gb_per_hour = gb_per_side
            self._record_billing_change(resource, timestamp)
            self._notify_state_change(
                resource, ResourceState.ACTIVE, ResourceState.ACTIVE, timestamp
            )

    def _stop_traffic_flow(self, state: _TrafficFlowState, timestamp: datetime) -> None:
        """Terminate a flow's synthetic sides at its ``end_hour``.

        Args:
            state: The flow's runtime state.
            timestamp: The simulation timestamp of the stop.
        """
        for resource_id in state.resource_ids:
            resource = self.world.get_resource(resource_id)
            if not isinstance(resource, DataTransferResource):
                continue
            if resource.state == ResourceState.TERMINATED:
                continue
            self.world.update_resource_state(resource_id, ResourceState.TERMINATED, timestamp)
            self._record_billing_change(resource, timestamp)
            self._notify_state_change(
                resource, ResourceState.ACTIVE, ResourceState.TERMINATED, timestamp
            )
        state.ended = True

    def _record_traffic_skip(self, flow: InterAZTransferConfig, hour: int, reason: str) -> None:
        """Record and log a flow that cannot produce billable transfer usage.

        Recorded in ``zero_match_events`` so the manifest and ``--strict`` see
        it, the same place a scripted event whose selector matched nothing is
        reported. No new diagnostics key is introduced.

        Args:
            flow: The skipped flow.
            hour: The hour the flow would have started.
            reason: Human-readable explanation.
        """
        selector = f"{flow.from_selector} -> {flow.to_selector}"
        self.zero_match_events.append(
            {
                "hour": hour,
                "action": _TRAFFIC_ACTION,
                "selector": selector,
                "reason": reason,
            }
        )
        logger.warning(
            "Inter-AZ traffic flow %r at hour %d was skipped: %s",
            flow.name or selector,
            hour,
            reason,
        )


__all__ = ["TrafficDirectorMixin", "ZONAL_TRAFFIC_RESOURCE_TYPES"]
