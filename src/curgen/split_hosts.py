"""Container hosts and the workloads on them, for split cost allocation.

:mod:`curgen.split_cost` is pure arithmetic over one host. This module resolves
which hosts a run has: EKS node groups and the EC2 instances an ECS cluster runs
on, with their capacity over time, from the interval ledger. CUR 2.0
(:mod:`curgen.observers.cur2`) and FOCUS (:mod:`curgen.focus_split`) both build
their hosts and workloads here, so a pod or task and its share of a host hour are
the same in both outputs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from curgen.billing_interval import BillingInterval, filter_customer_tags
from curgen.instance_specs import instance_spec
from curgen.pricing import nodes_per_instance_type
from curgen.split_cost import Host, Seed, Workload, ecs_task_workloads
from curgen.zones import resolve_availability_zone

if TYPE_CHECKING:
    from collections.abc import Sequence


def _ensure_utc(timestamp: datetime) -> datetime:
    """Return the timestamp as an aware UTC datetime; a naive one is already UTC."""
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


@dataclass(frozen=True)
class EksNodeGroupSpan:
    """An EKS node group's capacity over one closed billing interval.

    The tag list and Availability Zone are resolved once here, per interval,
    rather than once per billed hour: they can only change when the interval
    does, and a node group can span hundreds of hours.
    """

    start: datetime
    end: datetime
    account_id: str
    region: str
    cluster_name: str
    vcpu: float
    memory_gib: float
    node_count: int
    tags: tuple[tuple[str, str], ...]
    availability_zone: str | None


@dataclass(frozen=True)
class EcsHostSpan:
    """One EC2 instance's capacity, as an ECS cluster host, over one interval."""

    start: datetime
    end: datetime
    account_id: str
    region: str
    cluster_name: str
    vcpu: float
    memory_gib: float
    tags: tuple[tuple[str, str], ...]
    availability_zone: str | None


@dataclass(frozen=True)
class EcsServiceSpan:
    """An EC2-launch ECS service's task shape over one closed interval."""

    start: datetime
    end: datetime
    cluster_name: str
    service_name: str
    world_id: str  # unique per lifetime, so a re-created service starts new tasks
    running_count: int
    cpu: str
    memory: str


#: Any host span: the two span types share the ``start``/``end`` pair.
HostSpan = EksNodeGroupSpan | EcsHostSpan


@dataclass(frozen=True)
class SplitContext:
    """Everything the split cost pass needs, resolved once per run.

    Host *costs* are deliberately absent: each renderer reads them from its own
    rows, window by window, so a Reserved Instance or Savings Plan that covered a
    host hour is reflected in the split and no run-wide (host, hour) mapping has
    to be materialised.

    Attributes:
        sim_start: Start of the simulation window, the origin of ``hour_index``.
        eks_hosts: Node group ARN -> its capacity spans, in interval order.
        ecs_hosts: ``(account, region, cluster)`` -> instance ID -> capacity
            spans. Only instances whose customer tag ``ecs-cluster`` names a
            cluster that runs an EC2-launch service.
        ecs_cluster_of: Instance ID -> the cluster key it is a host of, so a
            rendered EC2 row can be recognised as an ECS host without scanning
            every cluster.
        ecs_services: ``(account, region, cluster)`` -> EC2-launch service spans.
    """

    sim_start: datetime
    eks_hosts: dict[str, tuple[EksNodeGroupSpan, ...]]
    ecs_hosts: dict[tuple[str, str, str], dict[str, tuple[EcsHostSpan, ...]]]
    ecs_cluster_of: dict[str, tuple[str, str, str]]
    ecs_services: dict[tuple[str, str, str], tuple[EcsServiceSpan, ...]]

    @property
    def has_hosts(self) -> bool:
        """Whether the run has any container host to split at all."""
        return bool(self.eks_hosts or self.ecs_hosts)


def hour_index_of(sim_start: datetime, hour: datetime) -> int:
    """Return ``hour``'s offset in whole hours from the simulation start."""
    return int((hour - sim_start) // timedelta(hours=1))


def _eks_cluster_from_nodegroup_arn(resource_id: str) -> str:
    """Return the cluster name embedded in a node group ARN.

    A node group ARN is
    ``arn:aws:eks:{region}:{account}:nodegroup/{cluster}/{group}/{uuid}``.
    """
    parts = resource_id.split("/")
    return parts[1] if len(parts) > 1 else ""


def _ecs_names_from_service_arn(resource_id: str) -> tuple[str, str]:
    """Return ``(cluster, service)`` names from an ECS service ARN."""
    parts = resource_id.split("/")
    if len(parts) >= 3:
        return parts[-2], parts[-1]
    return "", parts[-1] if parts else ""


def node_group_capacity(instance_types: Sequence[str], desired_size: int) -> tuple[float, float]:
    """Total vCPU and memory of a node group, over pricing's node distribution.

    Capacity follows :func:`curgen.pricing.nodes_per_instance_type`, the split the
    bill uses, or the synthesized pods would not fit the nodes actually paid for.

    Args:
        instance_types: The node group's instance types.
        desired_size: The node group's desired node count.

    Returns:
        ``(vcpu, memory_gib)`` summed over all nodes.
    """
    vcpu = 0.0
    memory_gib = 0.0
    node_counts = nodes_per_instance_type(len(instance_types), desired_size)
    for instance_type, nodes in zip(instance_types, node_counts, strict=True):
        spec = instance_spec(instance_type)
        vcpu += spec.vcpu * nodes
        memory_gib += spec.memory_gib * nodes
    return vcpu, memory_gib


def span_at(spans: Sequence[HostSpan], hour: datetime) -> HostSpan | None:
    """Return the span covering ``hour``, or ``None``."""
    for span in spans:
        if span.start <= hour < span.end:
            return span
    return None


def build_split_context(intervals: Sequence[BillingInterval], sim_start: datetime) -> SplitContext:
    """Resolve every container host in the run, from the interval ledger alone.

    Node groups and ECS services come from their closed intervals, and ECS
    hosts from EC2 intervals whose customer tag ``ecs-cluster`` names a
    cluster that runs an EC2-launch service in the same account and region.
    Each span resolves its tag list and Availability Zone once, so the
    per-window work is a lookup rather than a re-resolution.

    Host costs are not gathered here: each renderer splits the charges it
    actually emits for a host hour, which is what makes the split reflect the
    amortized cost a commitment actually covered.

    Args:
        intervals: The billable intervals, in ``interval_idx`` order.
        sim_start: Start of the simulation window (UTC), the ``hour_index`` origin.

    Returns:
        The per-run split cost context.
    """
    eks_hosts: dict[str, list[EksNodeGroupSpan]] = {}
    ecs_services: dict[tuple[str, str, str], list[EcsServiceSpan]] = {}
    cluster_keys: set[tuple[str, str, str]] = set()
    for interval in intervals:
        service = interval.resource_type
        if service in ("eks_nodegroup", "nodegroup"):
            instance_types = (
                list(interval.key[4])
                if len(interval.key) > 4 and isinstance(interval.key[4], (list, tuple))
                else ["t3.medium"]
            )
            desired_size = int(interval.key[5]) if len(interval.key) > 5 else 2
            vcpu, memory_gib = node_group_capacity(instance_types, desired_size)
            eks_hosts.setdefault(interval.resource_id, []).append(
                EksNodeGroupSpan(
                    start=_ensure_utc(interval.start_time),
                    end=_ensure_utc(interval.end_time),
                    account_id=interval.account_id,
                    region=interval.region,
                    cluster_name=_eks_cluster_from_nodegroup_arn(interval.resource_id),
                    vcpu=vcpu,
                    memory_gib=memory_gib,
                    node_count=max(desired_size, 0),
                    tags=tuple(sorted(filter_customer_tags(dict(interval.tags)).items())),
                    availability_zone=resolve_availability_zone(
                        interval.resource_id, interval.region, interval.availability_zone
                    ),
                )
            )
        elif service == "ecs_service":
            # Fargate tasks are not split: AWS allocates only EC2-hosted
            # container capacity, and a Fargate task's cost is already its
            # own line item.
            launch_type = str(interval.key[4]) if len(interval.key) > 4 else "FARGATE"
            if launch_type != "EC2":
                continue
            cluster_name, service_name = _ecs_names_from_service_arn(interval.resource_id)
            cluster_key = (interval.account_id, interval.region, cluster_name)
            cluster_keys.add(cluster_key)
            ecs_services.setdefault(cluster_key, []).append(
                EcsServiceSpan(
                    start=_ensure_utc(interval.start_time),
                    end=_ensure_utc(interval.end_time),
                    cluster_name=cluster_name,
                    service_name=service_name,
                    world_id=interval.world_id,
                    running_count=int(interval.key[5]) if len(interval.key) > 5 else 1,
                    cpu=str(interval.key[6]) if len(interval.key) > 6 else "256",
                    memory=str(interval.key[7]) if len(interval.key) > 7 else "512",
                )
            )
    ecs_hosts: dict[tuple[str, str, str], dict[str, list[EcsHostSpan]]] = {}
    ecs_cluster_of: dict[str, tuple[str, str, str]] = {}
    for interval in intervals:
        if interval.resource_type != "ec2":
            continue
        tagged_cluster = dict(interval.tags).get("ecs-cluster")
        if not tagged_cluster:
            continue
        cluster_key = (interval.account_id, interval.region, tagged_cluster)
        if cluster_key not in cluster_keys:
            continue
        spec = instance_spec(str(interval.key[3]) if len(interval.key) > 3 else "")
        ecs_hosts.setdefault(cluster_key, {}).setdefault(interval.resource_id, []).append(
            EcsHostSpan(
                start=_ensure_utc(interval.start_time),
                end=_ensure_utc(interval.end_time),
                account_id=interval.account_id,
                region=interval.region,
                cluster_name=tagged_cluster,
                vcpu=spec.vcpu,
                memory_gib=spec.memory_gib,
                tags=tuple(sorted(filter_customer_tags(dict(interval.tags)).items())),
                availability_zone=resolve_availability_zone(
                    interval.resource_id, interval.region, interval.availability_zone
                ),
            )
        )
        ecs_cluster_of.setdefault(interval.resource_id, cluster_key)
    return SplitContext(
        sim_start=sim_start,
        eks_hosts={name: tuple(spans) for name, spans in eks_hosts.items()},
        ecs_hosts={
            key: {name: tuple(spans) for name, spans in hosts.items()}
            for key, hosts in ecs_hosts.items()
        },
        ecs_cluster_of=ecs_cluster_of,
        ecs_services={key: tuple(spans) for key, spans in ecs_services.items()},
    )


def container_host(
    resource_id: str,
    span: HostSpan,
    *,
    effective_cost: float,
    net_cost: float,
    public_on_demand_cost: float,
) -> Host:
    """Build the allocator's view of one host over one span.

    Args:
        resource_id: The node group ARN or instance ID.
        span: The host's capacity in force.
        effective_cost: Amortized cost to split.
        net_cost: The same, net of any discount.
        public_on_demand_cost: Public on-demand cost to split.

    Returns:
        The host :func:`curgen.split_cost.allocate` takes.
    """
    is_eks = isinstance(span, EksNodeGroupSpan)
    return Host(
        resource_id=resource_id,
        account_id=span.account_id,
        region=span.region,
        kind="eks" if is_eks else "ecs",
        cluster_name=span.cluster_name,
        vcpu=span.vcpu,
        memory_gib=span.memory_gib,
        unblended_cost=effective_cost,
        net_cost=net_cost,
        public_on_demand_cost=public_on_demand_cost,
        node_count=span.node_count if isinstance(span, EksNodeGroupSpan) else 1,
    )


def ecs_cluster_tasks(
    context: SplitContext, seed: Seed, cluster_key: tuple[str, str, str], hour: datetime
) -> list[Workload]:
    """Return every EC2-launch task one ECS cluster ran in one hour.

    Args:
        context: The per-run split cost state.
        seed: The scenario seed.
        cluster_key: ``(account, region, cluster)``.
        hour: The hour start.

    Returns:
        The cluster's tasks, in service-interval then replica order.
    """
    hour_index = hour_index_of(context.sim_start, hour)
    tasks: list[Workload] = []
    for service in context.ecs_services.get(cluster_key, ()):
        if not service.start <= hour < service.end:
            continue
        tasks.extend(
            ecs_task_workloads(
                seed,
                service.cluster_name,
                service.service_name,
                service.world_id,
                cluster_key[0],
                cluster_key[1],
                service.running_count,
                service.cpu,
                service.memory,
                hour_index,
            )
        )
    return tasks
