"""Split cost allocation data for EKS and ECS container hosts.

AWS CUR 2.0 can break a container host's cost down to the pods or tasks that ran on
it. The extra columns are ``split_line_item_*`` (``parent_resource_id``,
``reserved_usage``, ``split_usage_ratio``, ``split_cost``, ``unused_cost`` and their
``net_`` / ``public_on_demand_`` variants) and the rows carry a per-dimension usage
type (``EKS-EC2-vCPU-Hours``, ``EKS-EC2-GB-Hours``, ``ECS-EC2-vCPU-Hours``,
``ECS-EC2-GB-Hours``).

The bundled pricing snapshot has no pod inventory and no per-node capacity, so this
module synthesizes a plausible workload set from the seed and the resource IDs and
then allocates the host's cost with AWS's published method. It is deliberately pure:
no I/O, no module-level randomness, no reliance on ``world.random`` — every "random"
choice is a hash of stable inputs, so the same arguments always produce the same
rows and nothing here can shift the simulation's random stream.

Model and simplifications
-------------------------

* **One host is one billed row.** An EKS node group bills as a single aggregated
  line item, so ``Host.resource_id`` is the node-group ARN, ``vcpu``/``memory_gib``
  are the totals of all its nodes, and every split row's ``parent_resource_id`` is
  that node-group ARN. An ECS host is an EC2 instance in the cluster's capacity
  provider, so it bills one row per instance and is the parent of the tasks on it.
* **vCPU and memory are weighted 9:1.** A host's cost is divided between the two
  dimensions by ``9·vcpu : memory_gib`` before being allocated, which is roughly how
  AWS's own split cost data weights the two.
* **Split usage is the larger of request and actual.** A pod that under-uses its
  request still occupies the request; a pod that bursts above it is charged for what
  it used. ``split_usage_ratio`` is capped so the ratios of one dimension never sum
  above 1, even on an overcommitted host where requests exceed capacity.
* **Actual usage is synthesized.** Per-hour factors between 0.2–1.4 (CPU) and
  0.5–1.2 (memory) of the request stand in for real telemetry.
* **Idle cost is spread back over the workloads.** AWS reports the host's unallocated
  cost as ``unused_cost``; here the per-dimension idle total is distributed across
  that dimension's rows in proportion to their ratios, so that
  ``Σ(split_cost + unused_cost) == host cost`` reconciles exactly and any downstream
  reader that groups by pod still sees the whole host bill.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Final, Literal

#: A seed: the scenario seed (an int) or a string phase such as ``"commitments"``.
Seed = int | str

#: Allocation dimension. ``vCPU`` for compute, ``GB`` for memory.
Dimension = Literal["vCPU", "GB"]

#: Container platform a host belongs to.
HostKind = Literal["eks", "ecs"]


@dataclass(frozen=True)
class Host:
    """A billed container host: an EKS node group or an ECS cluster instance."""

    resource_id: str
    account_id: str
    region: str
    kind: HostKind
    cluster_name: str
    vcpu: float
    memory_gib: float
    unblended_cost: float
    net_cost: float
    public_on_demand_cost: float
    node_count: int = 1


@dataclass(frozen=True)
class Workload:
    """One pod (EKS) or task replica (ECS) placed on a host."""

    resource_id: str
    workload_name: str
    namespace: str
    cpu_request: float
    memory_request: float
    cpu_actual: float
    memory_actual: float
    tags: dict[str, str]


@dataclass(frozen=True)
class SplitRow:
    """One ``split_line_item_*`` row: a workload's share of one dimension of one host."""

    resource_id: str
    parent_resource_id: str
    dimension: Dimension
    usage_type_suffix: str
    reserved_usage: float
    actual_usage: float
    split_usage: float
    split_usage_ratio: float
    split_cost: float
    unused_cost: float
    net_split_cost: float
    net_unused_cost: float
    public_on_demand_split_cost: float
    public_on_demand_unused_cost: float
    tags: dict[str, str]


#: Deployment names a cluster might run, sorted so the catalogue order is stable.
_APP_NAMES: Final[tuple[str, ...]] = (
    "api",
    "auth",
    "billing",
    "cache",
    "checkout",
    "ingest",
    "metrics-agent",
    "reporting",
    "scheduler",
    "search",
    "web",
    "worker",
)

#: Namespaces an app workload is drawn from, sorted for the same reason.
_NAMESPACES: Final[tuple[str, ...]] = ("data", "default", "monitoring", "platform", "prod")

#: Per-replica CPU requests (vCPU) an app workload can have.
_CPU_REQUESTS: Final[tuple[float, ...]] = (0.1, 0.25, 0.5, 1.0, 2.0)

#: Two plausible memory requests (GiB) per CPU request, to keep the pair realistic.
_MEMORY_PER_CPU: Final[dict[float, tuple[float, float]]] = {
    0.1: (0.25, 0.5),
    0.25: (0.5, 1.0),
    0.5: (1.0, 2.0),
    1.0: (2.0, 4.0),
    2.0: (4.0, 8.0),
}

#: DaemonSets that run one replica per node, as ``(name, cpu request, memory request)``.
_DAEMONSETS: Final[tuple[tuple[str, float, float], ...]] = (
    ("aws-node", 0.25, 0.25),
    ("kube-proxy", 0.1, 0.125),
)

#: Just the DaemonSet names, for the ``kube-system`` namespace check.
_DAEMONSET_NAMES: Final[tuple[str, ...]] = tuple(name for name, _, _ in _DAEMONSETS)

#: kube-system Deployment replicated twice, as ``(name, cpu request, memory request)``.
_COREDNS: Final[tuple[str, float, float]] = ("coredns", 0.1, 0.25)
_COREDNS_REPLICAS: Final[int] = 2

#: Alphabet Kubernetes uses for generated name suffixes.
_NAME_ALPHABET: Final[str] = "bcdfghjklmnpqrstvwxz2456789"

#: Upper bound on replicas of a single app workload. Generous enough that a 384-vCPU
#: node group running only small services still reaches its fill target.
_MAX_REPLICAS_PER_WORKLOAD: Final[int] = 1000

#: Share of host vCPU a workload catalogue aims to request, low then high.
_FILL_LOW: Final[float] = 0.55
_FILL_SPAN: Final[float] = 0.35

#: CPU usage factor range as ``(low, span)``: actual = request × (low + span·u).
_CPU_FACTOR: Final[tuple[float, float]] = (0.2, 1.2)
_MEMORY_FACTOR: Final[tuple[float, float]] = (0.5, 0.7)

#: Weight of a vCPU hour against a GB hour when splitting a host's cost.
_VCPU_COST_WEIGHT: Final[float] = 9.0


def _digest(seed: Seed, *parts: str) -> bytes:
    """Hash ``seed`` and ``parts`` into 32 deterministic bytes, independent of hash seed."""
    return hashlib.sha256(":".join((str(seed), *parts)).encode("utf-8")).digest()


def _unit(seed: Seed, *parts: str) -> float:
    """Return a deterministic value in ``[0, 1)`` derived from ``seed`` and ``parts``."""
    return int.from_bytes(_digest(seed, *parts)[:8], "big") / 2**64


def _choice(seed: Seed, count: int, *parts: str) -> int:
    """Return a deterministic index in ``range(count)``."""
    return int.from_bytes(_digest(seed, *parts)[:8], "big") % count


def _letters(seed: Seed, length: int, *parts: str) -> str:
    """Return ``length`` characters of :data:`_NAME_ALPHABET` drawn from the hash."""
    raw = _digest(seed, *parts)
    return "".join(_NAME_ALPHABET[raw[i] % len(_NAME_ALPHABET)] for i in range(length))


def _uuid(seed: Seed, *parts: str) -> str:
    """Return a deterministic 8-4-4-4-12 UUID-shaped identifier."""
    raw = _digest(seed, *parts, "uuid").hex()
    return f"{raw[0:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:32]}"


def _actual_usage(
    seed: Seed, resource_id: str, hour_index: int, dimension: str, request: float
) -> float:
    """Return the synthesized per-hour usage of ``request`` for one workload dimension."""
    low, span = _CPU_FACTOR if dimension == "cpu" else _MEMORY_FACTOR
    return request * (low + span * _unit(seed, resource_id, str(hour_index), dimension))


def _pod_arn(seed: Seed, host: Host, workload: str, replica: int) -> str:
    """Build a pod ARN shaped like the ones EKS writes to split cost data."""
    suffix = f"{_digest(seed, host.resource_id, workload, str(replica), 'name').hex()[:10]}-"
    suffix += _letters(seed, 5, host.resource_id, workload, str(replica), "word")
    namespace = _namespace(seed, host.resource_id, workload)
    uuid = _uuid(seed, host.resource_id, workload, str(replica))
    return (
        f"arn:aws:eks:{host.region}:{host.account_id}:pod/"
        f"{host.cluster_name}/{namespace}/{workload}-{suffix}/{uuid}"
    )


def _namespace(seed: Seed, host_id: str, workload: str) -> str:
    """Return the namespace for one workload; ``kube-system`` for cluster DaemonSets."""
    if workload in _DAEMONSET_NAMES or workload == _COREDNS[0]:
        return "kube-system"
    return _NAMESPACES[_choice(seed, len(_NAMESPACES), host_id, workload, "namespace")]


@dataclass(frozen=True)
class _App:
    """One entry of a host's app workload catalogue."""

    name: str
    namespace: str
    cpu_request: float
    memory_request: float


def _app_catalogue(seed: Seed, host_id: str) -> list[_App]:
    """Return the 3–8 app workloads this host runs, in name order."""
    count = 3 + _choice(seed, 6, host_id, "app-count")
    remaining = list(_APP_NAMES)
    picked: list[str] = []
    for index in range(count):
        position = _choice(seed, len(remaining), host_id, "app-pick", str(index))
        picked.append(remaining.pop(position))
    apps: list[_App] = []
    for name in sorted(picked):
        cpu = _CPU_REQUESTS[_choice(seed, len(_CPU_REQUESTS), host_id, name, "cpu")]
        options = _MEMORY_PER_CPU[cpu]
        memory = options[_choice(seed, len(options), host_id, name, "memory")]
        apps.append(
            _App(
                name=name,
                namespace=_NAMESPACES[_choice(seed, len(_NAMESPACES), host_id, name, "namespace")],
                cpu_request=cpu,
                memory_request=memory,
            )
        )
    return apps


def _replica_counts(seed: Seed, host_id: str, apps: list[_App], target_cpu: float) -> list[int]:
    """Scale app replicas so total CPU requests approach ``target_cpu``.

    Each workload has a fixed scale weight drawn from its name, so the app's replica
    counts are ``weight × scale`` floored, never below 1. ``scale`` is the largest value
    whose total CPU still fits the target, found by bisection, which leaves the realized
    fill within one replica of the target. Every count only grows with ``scale`` and the
    largest feasible ``scale`` only grows with the target, so a host that gains nodes
    only gains replicas: the replicas it already had keep their indices, and their pod
    IDs do not move.
    """
    if not apps:
        return []
    requests = [app.cpu_request for app in apps]
    if target_cpu <= sum(requests):
        return [1] * len(apps)
    weights = [1.0 + _unit(seed, host_id, app.name, "scale") for app in apps]

    def counts_at(scale: float) -> list[int]:
        return [min(max(1, int(scale * weight)), _MAX_REPLICAS_PER_WORKLOAD) for weight in weights]

    def total_at(scale: float) -> float:
        counts = counts_at(scale)
        return sum(count * request for count, request in zip(counts, requests, strict=True))

    low = 0.0
    high = 2.0 * (target_cpu / min(requests) + 1.0)
    if total_at(high) <= target_cpu:
        return counts_at(high)
    for _ in range(100):
        mid = (low + high) / 2.0
        if total_at(mid) <= target_cpu:
            low = mid
        else:
            high = mid
    return counts_at(low)


def _eks_workload(
    seed: Seed,
    host: Host,
    name: str,
    namespace: str,
    cpu_request: float,
    memory_request: float,
    replica: int,
    hour_index: int,
    kind: str,
) -> Workload:
    """Build one EKS pod workload with its synthesized per-hour usage."""
    pod_arn = _pod_arn(seed, host, name, replica)
    return Workload(
        resource_id=pod_arn,
        workload_name=name,
        namespace=namespace,
        cpu_request=cpu_request,
        memory_request=memory_request,
        cpu_actual=_actual_usage(seed, pod_arn, hour_index, "cpu", cpu_request),
        memory_actual=_actual_usage(seed, pod_arn, hour_index, "memory", memory_request),
        tags={
            "aws:eks:cluster-name": host.cluster_name,
            "aws:eks:namespace": namespace,
            "aws:eks:workload-name": name,
            "aws:eks:workload-type": kind,
        },
    )


def synthesize_eks_pods(seed: Seed, host: Host, hour_index: int) -> list[Workload]:
    """Invent the pods that ran on an EKS node group in one hour.

    The catalogue — which apps, their per-replica requests, the replica counts — is a
    pure function of ``seed`` and ``host.resource_id``; only the actual usage moves
    with ``hour_index``. Pod ARNs are keyed on ``(host, workload, replica index)``, so
    growing ``host.node_count`` and its totals adds replicas without disturbing the
    identity of the pods already there.

    Args:
        seed: Scenario seed or seed phase string.
        host: The node group, with ``vcpu``/``memory_gib`` as the totals across all
            ``node_count`` nodes.
        hour_index: Hours since the start of the simulation window.

    Returns:
        Every pod on the node group, DaemonSets included, in a deterministic order.
    """
    apps = _app_catalogue(seed, host.resource_id)
    nodes = max(host.node_count, 0)
    daemonset_cpu = sum(cpu for _, cpu, _ in _DAEMONSETS) * nodes
    fill = _FILL_LOW + _FILL_SPAN * _unit(seed, host.resource_id, "fill")
    target = max(fill * host.vcpu - daemonset_cpu - _COREDNS[1] * _COREDNS_REPLICAS, 0.0)
    counts = _replica_counts(seed, host.resource_id, apps, target)

    workloads: list[Workload] = []
    for app, replicas in zip(apps, counts, strict=True):
        for replica in range(replicas):
            workloads.append(
                _eks_workload(
                    seed,
                    host,
                    app.name,
                    app.namespace,
                    app.cpu_request,
                    app.memory_request,
                    replica,
                    hour_index,
                    "Deployment",
                )
            )
    for name, cpu, memory in _DAEMONSETS:
        for replica in range(nodes):
            workloads.append(
                _eks_workload(
                    seed,
                    host,
                    name,
                    "kube-system",
                    cpu,
                    memory,
                    replica,
                    hour_index,
                    "DaemonSet",
                )
            )
    name, cpu, memory = _COREDNS
    for replica in range(_COREDNS_REPLICAS):
        workloads.append(
            _eks_workload(
                seed,
                host,
                name,
                "kube-system",
                cpu,
                memory,
                replica,
                hour_index,
                "Deployment",
            )
        )
    return workloads


def ecs_task_workloads(
    seed: Seed,
    cluster_name: str,
    service_name: str,
    service_resource_id: str,
    account_id: str,
    region: str,
    desired_count: int,
    cpu_units: str | int,
    memory_mib: str | int,
    hour_index: int,
) -> list[Workload]:
    """Invent the task replicas of one ECS service in one hour.

    ``cpu_units`` are ECS CPU units (1024 = 1 vCPU) and ``memory_mib`` is soft/hard
    memory in MiB; both are divided down to vCPU and GiB. Task ARNs are keyed on
    ``(service, replica index)``, so scaling a service preserves its existing tasks.

    Args:
        seed: Scenario seed or seed phase string.
        cluster_name: ECS cluster name, used in the ARN and the tags.
        service_name: ECS service name; also the workload's namespace.
        service_resource_id: The service's own ``Resource.id``, part of every task hash.
        account_id: AWS account ID.
        region: AWS region code.
        desired_count: Replica count; one workload per replica.
        cpu_units: Task CPU in ECS units (``"512"`` or ``512``).
        memory_mib: Task memory in MiB (``"1024"`` or ``1024``).
        hour_index: Hours since the start of the simulation window.

    Returns:
        One workload per task replica, in replica order.
    """
    vcpu = float(int(cpu_units)) / 1024.0
    memory_gib = float(int(memory_mib)) / 1024.0
    workloads: list[Workload] = []
    for replica in range(max(desired_count, 0)):
        digest = _digest(seed, service_resource_id, "task", str(replica)).hex()[:32]
        task_arn = f"arn:aws:ecs:{region}:{account_id}:task/{cluster_name}/{digest}"
        workloads.append(
            Workload(
                resource_id=task_arn,
                workload_name=service_name,
                namespace=service_name,
                cpu_request=vcpu,
                memory_request=memory_gib,
                cpu_actual=_actual_usage(seed, task_arn, hour_index, "cpu", vcpu),
                memory_actual=_actual_usage(seed, task_arn, hour_index, "memory", memory_gib),
                tags={
                    "aws:ecs:clusterName": cluster_name,
                    "aws:ecs:serviceName": service_name,
                },
            )
        )
    return workloads


def place_ecs_tasks(tasks: list[Workload], hosts: list[Host]) -> dict[str, list[Workload]]:
    """Pack ECS tasks onto instances, first-fit-decreasing on CPU then memory.

    Hosts are tried in ``resource_id`` order and tasks largest-first, which is the
    order a bin-packing scheduler tends to converge on. A task that fits nowhere is
    placed on the host with the most CPU left, so no task is silently dropped and the
    cluster looks overcommitted rather than lossy.

    Args:
        tasks: Task replicas to place.
        hosts: Candidate instances.

    Returns:
        ``host.resource_id`` → the tasks on it. Every host appears, possibly with an
        empty list. No hosts at all returns ``{}``.
    """
    if not hosts:
        return {}
    ordered_hosts = sorted(hosts, key=lambda host: host.resource_id)
    free_cpu = {host.resource_id: host.vcpu for host in ordered_hosts}
    free_memory = {host.resource_id: host.memory_gib for host in ordered_hosts}
    placed: dict[str, list[Workload]] = {host.resource_id: [] for host in ordered_hosts}

    for task in sorted(
        tasks, key=lambda item: (-item.cpu_request, -item.memory_request, item.resource_id)
    ):
        target = next(
            (
                host
                for host in ordered_hosts
                if free_cpu[host.resource_id] >= task.cpu_request
                and free_memory[host.resource_id] >= task.memory_request
            ),
            None,
        )
        if target is None:
            target = min(
                ordered_hosts,
                key=lambda host: (-free_cpu[host.resource_id], host.resource_id),
            )
        placed[target.resource_id].append(task)
        free_cpu[target.resource_id] -= task.cpu_request
        free_memory[target.resource_id] -= task.memory_request
    return placed


def _dimension_weights(vcpu: float, memory_gib: float) -> tuple[float, float]:
    """Return the ``(vCPU, memory)`` share of a host's cost, weighted 9:1 per unit."""
    cpu = _VCPU_COST_WEIGHT * vcpu
    memory = memory_gib
    total = cpu + memory
    if total <= 0:
        return 0.0, 0.0
    return cpu / total, memory / total


def _allocate_dimension(
    capacity: float,
    share: float,
    costs: tuple[tuple[str, float], ...],
    requests: list[float],
    actuals: list[float],
) -> list[dict[str, float]]:
    """Allocate one dimension of a host's cost over its workloads.

    Returns one mapping of the ``split_line_item_*`` figures per workload, in the same
    order as ``requests``.
    """
    splits = [max(request, actual) for request, actual in zip(requests, actuals, strict=True)]
    total_split = sum(splits)
    denominator = max(capacity, total_split)
    ratios = [split / denominator if denominator > 0 else 0.0 for split in splits]
    ratio_sum = sum(ratios)

    split_by_cost = {name: share * cost for name, cost in costs}
    unused_by_cost = {name: value * (1.0 - ratio_sum) for name, value in split_by_cost.items()}

    rows: list[dict[str, float]] = []
    for index, (split, ratio) in enumerate(zip(splits, ratios, strict=True)):
        row = {
            "reserved_usage": requests[index],
            "actual_usage": actuals[index],
            "split_usage": split,
            "split_usage_ratio": ratio,
        }
        for prefix, name in (
            ("", "cost"),
            ("net_", "net"),
            ("public_on_demand_", "public_on_demand"),
        ):
            allocated = split_by_cost[name] * ratio
            idle = unused_by_cost[name] * (ratio / ratio_sum) if ratio_sum > 0 else 0.0
            row[f"{prefix}split_cost"] = allocated
            row[f"{prefix}unused_cost"] = idle
        rows.append(row)
    return rows


def _split_row(
    workload: Workload,
    host: Host,
    dimension: Dimension,
    usage_type_suffix: str,
    values: dict[str, float],
) -> SplitRow:
    """Assemble one :class:`SplitRow` from the computed figures for one dimension."""
    return SplitRow(
        resource_id=workload.resource_id,
        parent_resource_id=host.resource_id,
        dimension=dimension,
        usage_type_suffix=usage_type_suffix,
        reserved_usage=values["reserved_usage"],
        actual_usage=values["actual_usage"],
        split_usage=values["split_usage"],
        split_usage_ratio=values["split_usage_ratio"],
        split_cost=values["split_cost"],
        unused_cost=values["unused_cost"],
        net_split_cost=values["net_split_cost"],
        net_unused_cost=values["net_unused_cost"],
        public_on_demand_split_cost=values["public_on_demand_split_cost"],
        public_on_demand_unused_cost=values["public_on_demand_unused_cost"],
        tags=workload.tags,
    )


def allocate(host: Host, workloads: list[Workload]) -> list[SplitRow]:
    """Split one host's cost across its workloads, AWS-style, per dimension.

    For each of the vCPU and GB dimensions the host's cost (unblended, net and public
    on demand, each split by the 9:1 dimension weighting) is apportioned by
    ``split_usage / max(capacity, Σ split_usage)``, and the unallocated remainder is
    reported as ``unused_cost`` spread back over the same rows in proportion to their
    ratios. This keeps ``Σ(split_cost + unused_cost) == host.unblended_cost`` (and the
    ``net_`` and ``public_on_demand_`` pairs) exact for any host with capacity.

    Args:
        host: The billed host; its ``resource_id`` becomes every row's
            ``parent_resource_id``.
        workloads: The pods or tasks on the host.

    Returns:
        Two rows per workload — vCPU then GB — ordered by ``resource_id`` then
        dimension. No workloads returns ``[]``.
    """
    if not workloads:
        return []
    ordered = sorted(workloads, key=lambda workload: workload.resource_id)
    cpu_share, memory_share = _dimension_weights(host.vcpu, host.memory_gib)
    costs = (
        ("cost", host.unblended_cost),
        ("net", host.net_cost),
        ("public_on_demand", host.public_on_demand_cost),
    )
    vcpu_rows = _allocate_dimension(
        host.vcpu,
        cpu_share,
        costs,
        [workload.cpu_request for workload in ordered],
        [workload.cpu_actual for workload in ordered],
    )
    memory_rows = _allocate_dimension(
        host.memory_gib,
        memory_share,
        costs,
        [workload.memory_request for workload in ordered],
        [workload.memory_actual for workload in ordered],
    )
    prefix = host.kind.upper()
    rows: list[SplitRow] = []
    for workload, vcpu_values, memory_values in zip(ordered, vcpu_rows, memory_rows, strict=True):
        rows.append(_split_row(workload, host, "vCPU", f"{prefix}-EC2-vCPU-Hours", vcpu_values))
        rows.append(_split_row(workload, host, "GB", f"{prefix}-EC2-GB-Hours", memory_values))
    return rows
