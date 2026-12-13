"""Tests for synthesized EKS/ECS workloads and AWS-style split cost allocation.

Three things are worth pinning here:

1. **Determinism.** The same seed and identifiers must produce identical pods, tasks and
   rows, and a different seed must produce different ones. Nothing in the module may
   depend on ``PYTHONHASHSEED`` or on iteration order.
2. **Pod identity is stable across scaling.** A workload on a growing node group must
   keep the pod IDs it already had, so a downstream reader can match split rows across
   hours and capacity changes.
3. **The allocation reconciles.** Per host, the rows must sum back to the host's bill on
   all three cost bases, with ratios capped at 1 on an overcommitted host.
"""

from __future__ import annotations

import dataclasses
import re

import pytest

from curgen.split_cost import (
    Host,
    SplitRow,
    Workload,
    allocate,
    ecs_task_workloads,
    place_ecs_tasks,
    synthesize_eks_pods,
)

ACCOUNT = "123456789012"
REGION = "us-west-2"
CLUSTER = "prod"
NODE_GROUP = f"arn:aws:eks:{REGION}:{ACCOUNT}:nodegroup/{CLUSTER}/ng-general-1a2b3c"

POD_ARN = re.compile(
    r"^arn:aws:eks:us-west-2:123456789012:pod/prod/[a-z-]+/[a-z0-9-]+-[0-9a-f]{10}-[a-z0-9]{5}/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
ECS_TASK_ARN = re.compile(r"^arn:aws:ecs:us-west-2:123456789012:task/prod-cluster/[0-9a-f]{32}$")

APP_NAMES = {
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
}
DAEMONSET_NAMES = {"aws-node", "kube-proxy"}


def eks_host(
    vcpu: float = 48.0,
    memory_gib: float = 192.0,
    node_count: int = 3,
    *,
    resource_id: str = NODE_GROUP,
    unblended_cost: float = 32.0,
    net_cost: float = 28.0,
    public_on_demand_cost: float = 36.0,
) -> Host:
    return Host(
        resource_id=resource_id,
        account_id=ACCOUNT,
        region=REGION,
        kind="eks",
        cluster_name=CLUSTER,
        vcpu=vcpu,
        memory_gib=memory_gib,
        unblended_cost=unblended_cost,
        net_cost=net_cost,
        public_on_demand_cost=public_on_demand_cost,
        node_count=node_count,
    )


def ecs_host(
    resource_id: str, vcpu: float = 4.0, memory_gib: float = 16.0, node_count: int = 1
) -> Host:
    return Host(
        resource_id=resource_id,
        account_id=ACCOUNT,
        region=REGION,
        kind="ecs",
        cluster_name="prod-cluster",
        vcpu=vcpu,
        memory_gib=memory_gib,
        unblended_cost=8.0,
        net_cost=7.0,
        public_on_demand_cost=9.0,
        node_count=node_count,
    )


def workload(
    resource_id: str,
    *,
    cpu_request: float = 1.0,
    memory_request: float = 2.0,
    cpu_actual: float | None = None,
    memory_actual: float | None = None,
    workload_name: str = "api",
    namespace: str = "default",
) -> Workload:
    return Workload(
        resource_id=resource_id,
        workload_name=workload_name,
        namespace=namespace,
        cpu_request=cpu_request,
        memory_request=memory_request,
        cpu_actual=cpu_request if cpu_actual is None else cpu_actual,
        memory_actual=memory_request if memory_actual is None else memory_actual,
        tags={"aws:eks:workload-name": workload_name},
    )


def total_cpu(workloads: list[Workload]) -> float:
    return sum(item.cpu_request for item in workloads)


class TestEksPods:
    """The synthesized pod set on an EKS node group."""

    def test_catalogue_is_three_to_eight_apps(self) -> None:
        for seed in range(20):
            apps = {
                pod.workload_name
                for pod in synthesize_eks_pods(seed, eks_host(), 0)
                if pod.workload_name not in DAEMONSET_NAMES
                and not pod.workload_name.endswith("coredns")
            }
            assert 3 <= len(apps) <= 8
            assert apps <= APP_NAMES

    def test_cluster_daemonsets_and_coredns_are_present(self) -> None:
        pods = synthesize_eks_pods(7, eks_host(node_count=4), 0)
        by_name: dict[str, list[Workload]] = {}
        for pod in pods:
            by_name.setdefault(pod.workload_name, []).append(pod)
        for name in DAEMONSET_NAMES:
            assert len(by_name[name]) == 4
            assert {pod.tags["aws:eks:workload-type"] for pod in by_name[name]} == {"DaemonSet"}
            assert {pod.namespace for pod in by_name[name]} == {"kube-system"}
        coredns = [pod for pod in pods if pod.workload_name.endswith("coredns")]
        assert len(coredns) == 2
        assert coredns[0].tags["aws:eks:namespace"] == "kube-system"

    def test_pod_arn_and_tags(self) -> None:
        for pod in synthesize_eks_pods(11, eks_host(), 0):
            assert POD_ARN.match(pod.resource_id), pod.resource_id
            assert pod.tags["aws:eks:cluster-name"] == CLUSTER
            assert pod.tags["aws:eks:namespace"] == pod.namespace
            assert pod.tags["aws:eks:workload-name"] == pod.workload_name
            assert pod.tags["aws:eks:workload-type"] in {"Deployment", "DaemonSet"}

    def test_pod_ids_are_unique(self) -> None:
        pods = synthesize_eks_pods(3, eks_host(), 0)
        assert len({pod.resource_id for pod in pods}) == len(pods)

    @pytest.mark.parametrize("seed", [0, 1, 4, 17])
    def test_same_inputs_same_output(self, seed: int) -> None:
        host = eks_host()
        assert synthesize_eks_pods(seed, host, 5) == synthesize_eks_pods(seed, host, 5)

    def test_different_seed_different_pods(self) -> None:
        host = eks_host()
        first = {pod.resource_id for pod in synthesize_eks_pods(1, host, 0)}
        second = {pod.resource_id for pod in synthesize_eks_pods(2, host, 0)}
        assert first != second

    def test_hourly_usage_moves_but_requests_do_not(self) -> None:
        host = eks_host()
        hour_zero = synthesize_eks_pods(5, host, 0)
        hour_one = synthesize_eks_pods(5, host, 1)
        assert [pod.resource_id for pod in hour_zero] == [pod.resource_id for pod in hour_one]
        assert [pod.cpu_request for pod in hour_zero] == [pod.cpu_request for pod in hour_one]
        assert any(a.cpu_actual != b.cpu_actual for a, b in zip(hour_zero, hour_one, strict=True))
        assert any(
            a.memory_actual != b.memory_actual for a, b in zip(hour_zero, hour_one, strict=True)
        )

    @pytest.mark.parametrize("seed", range(8))
    def test_fill_fraction_stays_near_target(self, seed: int) -> None:
        host = eks_host()
        fill = total_cpu(synthesize_eks_pods(seed, host, 0)) / host.vcpu
        assert 0.5 <= fill <= 0.95

    def test_actual_usage_stays_in_factor_range(self) -> None:
        for pod in synthesize_eks_pods(9, eks_host(), 3):
            assert 0.2 * pod.cpu_request <= pod.cpu_actual <= 1.4 * pod.cpu_request
            assert 0.5 * pod.memory_request <= pod.memory_actual <= 1.2 * pod.memory_request

    @pytest.mark.parametrize("seed", range(8))
    def test_growing_the_node_group_keeps_existing_pods(self, seed: int) -> None:
        small = eks_host(vcpu=48.0, memory_gib=192.0, node_count=3)
        big = eks_host(vcpu=96.0, memory_gib=384.0, node_count=6)
        old = {pod.resource_id for pod in synthesize_eks_pods(seed, small, 0)}
        new = {pod.resource_id for pod in synthesize_eks_pods(seed, big, 0)}
        assert old < new

    def test_one_replica_per_workload_is_the_floor(self) -> None:
        # A host too small for the catalogue still runs one of everything.
        pods = synthesize_eks_pods(2, eks_host(vcpu=1.0, memory_gib=4.0, node_count=1), 0)
        app_pods = [pod for pod in pods if pod.workload_name in APP_NAMES]
        names = [pod.workload_name for pod in app_pods]
        assert len(names) == len(set(names))


class TestEcsTasks:
    """The synthesized task replicas of one ECS service."""

    def test_one_workload_per_replica(self) -> None:
        tasks = ecs_task_workloads(
            3,
            "prod-cluster",
            "payments",
            "arn:aws:ecs:us-west-2:123456789012:service/prod-cluster/payments",
            ACCOUNT,
            REGION,
            5,
            "512",
            1024,
            0,
        )
        assert len(tasks) == 5
        assert len({task.resource_id for task in tasks}) == 5

    def test_cpu_units_and_memory_mib_are_converted(self) -> None:
        tasks = ecs_task_workloads(
            3, "prod-cluster", "payments", "svc-id", ACCOUNT, REGION, 1, 256, "2048", 0
        )
        assert tasks[0].cpu_request == pytest.approx(0.25)
        assert tasks[0].memory_request == pytest.approx(2.0)

    def test_task_arn_and_tags(self) -> None:
        tasks = ecs_task_workloads(
            3, "prod-cluster", "payments", "svc-id", ACCOUNT, REGION, 2, 512, 1024, 0
        )
        for task in tasks:
            assert ECS_TASK_ARN.match(task.resource_id), task.resource_id
            assert task.tags == {
                "aws:ecs:clusterName": "prod-cluster",
                "aws:ecs:serviceName": "payments",
            }
            assert task.workload_name == "payments"
            assert task.namespace == "payments"

    def test_determinism(self) -> None:
        args = (4, "prod-cluster", "payments", "svc-id", ACCOUNT, REGION, 3, 512, 1024, 2)
        assert ecs_task_workloads(*args) == ecs_task_workloads(*args)
        other = (5, *args[1:])
        assert ecs_task_workloads(*other) != ecs_task_workloads(*args)

    def test_zero_desired_count_has_no_tasks(self) -> None:
        tasks = ecs_task_workloads(
            3, "prod-cluster", "payments", "svc-id", ACCOUNT, REGION, 0, 512, 1024, 0
        )
        assert tasks == []


class TestPlacement:
    """Deterministic bin packing of ECS tasks onto instances."""

    def test_every_host_is_a_key(self) -> None:
        hosts = [ecs_host("i-2"), ecs_host("i-1")]
        tasks = ecs_task_workloads(
            1, "prod-cluster", "payments", "svc", ACCOUNT, REGION, 2, 512, 1024, 0
        )
        placed = place_ecs_tasks(tasks, hosts)
        assert set(placed) == {"i-1", "i-2"}
        assert (
            sorted(task.resource_id for task in placed["i-1"])
            == sorted(task.resource_id for task in placed["i-2"])
            or placed["i-2"] == []
        )

    def test_no_hosts_places_nothing(self) -> None:
        tasks = ecs_task_workloads(1, "c", "s", "svc", ACCOUNT, REGION, 2, 512, 1024, 0)
        assert place_ecs_tasks(tasks, []) == {}

    def test_no_tasks_leaves_hosts_empty(self) -> None:
        placed = place_ecs_tasks([], [ecs_host("i-1")])
        assert placed == {"i-1": []}

    def test_first_fit_decreasing_by_cpu(self) -> None:
        hosts = [
            ecs_host("i-1", vcpu=2.0, memory_gib=64.0),
            ecs_host("i-2", vcpu=2.0, memory_gib=64.0),
        ]
        tasks = [
            workload("task-big", cpu_request=1.5, memory_request=1.0),
            workload("task-small", cpu_request=0.5, memory_request=1.0),
            workload("task-smallest", cpu_request=0.25, memory_request=1.0),
        ]
        placed = place_ecs_tasks(tasks, hosts)
        # 1.5 → i-1, then 0.5 fills i-1 exactly; 0.25 no longer fits there.
        assert [task.resource_id for task in placed["i-1"]] == ["task-big", "task-small"]
        assert [task.resource_id for task in placed["i-2"]] == ["task-smallest"]

    def test_overflow_lands_on_the_host_with_most_cpu_left(self) -> None:
        hosts = [
            ecs_host("i-1", vcpu=1.0, memory_gib=4.0),
            ecs_host("i-2", vcpu=8.0, memory_gib=32.0),
        ]
        tasks = [workload("task-a", cpu_request=1.0, memory_request=1.0)]
        placed = place_ecs_tasks(tasks, hosts)
        assert [task.resource_id for task in placed["i-1"]] == ["task-a"]
        # A task that fits nowhere still gets placed, on the roomiest host.
        huge = workload("task-huge", cpu_request=64.0, memory_request=64.0)
        placed = place_ecs_tasks([huge, *tasks], hosts)
        assert [task.resource_id for task in placed["i-1"]] == ["task-a"]
        assert [task.resource_id for task in placed["i-2"]] == ["task-huge"]

    def test_memory_can_block_placement(self) -> None:
        hosts = [
            ecs_host("i-1", vcpu=16.0, memory_gib=1.0),
            ecs_host("i-2", vcpu=16.0, memory_gib=8.0),
        ]
        tasks = [workload("task-mem", cpu_request=0.5, memory_request=2.0)]
        placed = place_ecs_tasks(tasks, hosts)
        assert placed["i-1"] == []
        assert [task.resource_id for task in placed["i-2"]] == ["task-mem"]

    def test_placement_is_order_independent(self) -> None:
        hosts = [ecs_host("i-2"), ecs_host("i-1")]
        tasks = [
            workload(f"task-{index}", cpu_request=0.25 * (index + 1), memory_request=0.5)
            for index in range(5)
        ]
        forward = place_ecs_tasks(tasks, hosts)
        backward = place_ecs_tasks(list(reversed(tasks)), list(reversed(hosts)))
        assert forward == backward

    def test_no_task_is_dropped(self) -> None:
        hosts = [ecs_host("i-1"), ecs_host("i-2")]
        tasks = ecs_task_workloads(
            2, "prod-cluster", "payments", "svc", ACCOUNT, REGION, 9, 512, 1024, 0
        )
        placed = place_ecs_tasks(tasks, hosts)
        placed_ids = [task.resource_id for task_group in placed.values() for task in task_group]
        assert sorted(placed_ids) == sorted(task.resource_id for task in tasks)


class TestAllocate:
    """AWS-style split cost allocation over one host."""

    def test_two_rows_per_workload_in_order(self) -> None:
        host = eks_host()
        pods = synthesize_eks_pods(6, host, 0)
        rows = allocate(host, pods)
        assert len(rows) == 2 * len(pods)
        expected = [
            (pod.resource_id, dimension)
            for pod in sorted(pods, key=lambda item: item.resource_id)
            for dimension in ("vCPU", "GB")
        ]
        assert [(row.resource_id, row.dimension) for row in rows] == expected

    def test_row_metadata(self) -> None:
        host = eks_host()
        pods = synthesize_eks_pods(6, host, 0)
        by_id = {pod.resource_id: pod for pod in pods}
        for row in allocate(host, pods):
            assert row.parent_resource_id == NODE_GROUP
            assert row.tags == by_id[row.resource_id].tags
            expected = "EKS-EC2-vCPU-Hours" if row.dimension == "vCPU" else "EKS-EC2-GB-Hours"
            assert row.usage_type_suffix == expected

    def test_ecs_usage_suffix(self) -> None:
        host = ecs_host("i-1")
        rows = allocate(host, [workload("task-a")])
        assert {row.usage_type_suffix for row in rows} == {
            "ECS-EC2-vCPU-Hours",
            "ECS-EC2-GB-Hours",
        }

    @pytest.mark.parametrize("seed", [0, 2, 5, 13])
    def test_rows_reconcile_to_the_host_bill(self, seed: int) -> None:
        host = eks_host()
        rows = allocate(host, synthesize_eks_pods(seed, host, 0))
        assert sum(row.split_cost + row.unused_cost for row in rows) == pytest.approx(
            host.unblended_cost, abs=1e-9
        )
        assert sum(row.net_split_cost + row.net_unused_cost for row in rows) == pytest.approx(
            host.net_cost, abs=1e-9
        )
        assert sum(
            row.public_on_demand_split_cost + row.public_on_demand_unused_cost for row in rows
        ) == pytest.approx(host.public_on_demand_cost, abs=1e-9)

    def test_split_cost_reconciles_separately(self) -> None:
        host = eks_host()
        rows = allocate(host, synthesize_eks_pods(8, host, 0))
        assert sum(row.split_cost for row in rows) + sum(
            row.unused_cost for row in rows
        ) == pytest.approx(host.unblended_cost, abs=1e-9)

    def test_empty_workloads_allocate_nothing(self) -> None:
        assert allocate(eks_host(), []) == []

    def test_zero_cost_host_allocates_zeros(self) -> None:
        host = eks_host(unblended_cost=0.0, net_cost=0.0, public_on_demand_cost=0.0)
        rows = allocate(host, [workload("pod-a"), workload("pod-b")])
        assert len(rows) == 4
        for row in rows:
            assert row.split_cost == 0.0
            assert row.unused_cost == 0.0
            assert row.net_split_cost == 0.0
            assert row.public_on_demand_split_cost == 0.0

    def test_split_usage_is_the_larger_of_request_and_actual(self) -> None:
        host = eks_host(vcpu=16.0, memory_gib=64.0)
        over = workload(
            "pod-over", cpu_request=1.0, cpu_actual=2.0, memory_request=2.0, memory_actual=3.0
        )
        under = workload(
            "pod-under", cpu_request=2.0, cpu_actual=1.0, memory_request=4.0, memory_actual=1.0
        )
        rows = {(row.resource_id, row.dimension): row for row in allocate(host, [over, under])}
        assert rows[("pod-over", "vCPU")].split_usage == pytest.approx(2.0)
        assert rows[("pod-over", "vCPU")].reserved_usage == pytest.approx(1.0)
        assert rows[("pod-over", "vCPU")].actual_usage == pytest.approx(2.0)
        assert rows[("pod-under", "vCPU")].split_usage == pytest.approx(2.0)
        assert rows[("pod-over", "GB")].split_usage == pytest.approx(3.0)
        assert rows[("pod-under", "GB")].split_usage == pytest.approx(4.0)

    def test_ratios_are_capped_when_overcommitted(self) -> None:
        host = eks_host(vcpu=4.0, memory_gib=16.0)
        tasks = [
            workload("pod-a", cpu_request=4.0, memory_request=8.0),
            workload("pod-b", cpu_request=4.0, memory_request=8.0),
        ]
        rows = allocate(host, tasks)
        for dimension in ("vCPU", "GB"):
            ratios = [row.split_usage_ratio for row in rows if row.dimension == dimension]
            assert sum(ratios) == pytest.approx(1.0)
            assert max(ratios) <= 1.0
            assert all(
                row.unused_cost == pytest.approx(0.0) for row in rows if row.dimension == dimension
            )
        assert sum(row.split_cost for row in rows) == pytest.approx(host.unblended_cost, abs=1e-9)

    def test_ratio_uses_request_capacity_when_it_is_the_binding_limit(self) -> None:
        host = eks_host(vcpu=10.0, memory_gib=100.0)
        rows = {
            (row.resource_id, row.dimension): row
            for row in allocate(
                host, [workload("pod-a", cpu_request=1.0), workload("pod-b", cpu_request=4.0)]
            )
        }
        assert rows[("pod-a", "vCPU")].split_usage_ratio == pytest.approx(0.1)
        assert rows[("pod-b", "vCPU")].split_usage_ratio == pytest.approx(0.4)

    def test_unused_cost_is_spread_in_ratio(self) -> None:
        host = eks_host(vcpu=10.0, memory_gib=100.0, unblended_cost=100.0)
        tasks = [workload("pod-a", cpu_request=1.0), workload("pod-b", cpu_request=4.0)]
        rows = {(row.resource_id, row.dimension): row for row in allocate(host, tasks)}
        vcpu_share = 9.0 * host.vcpu / (9.0 * host.vcpu + host.memory_gib)
        unused_cpu = host.unblended_cost * vcpu_share * 0.5
        assert rows[("pod-a", "vCPU")].unused_cost == pytest.approx(unused_cpu * 0.1 / 0.5)
        assert rows[("pod-b", "vCPU")].unused_cost == pytest.approx(unused_cpu * 0.4 / 0.5)
        assert rows[("pod-a", "vCPU")].unused_cost + rows[
            ("pod-b", "vCPU")
        ].unused_cost == pytest.approx(unused_cpu)

    def test_vcpu_weighting_gives_compute_the_larger_share(self) -> None:
        host = eks_host(vcpu=8.0, memory_gib=32.0, unblended_cost=90.0)
        # A workload at exactly the host's capacity on both dimensions keeps both ratios at
        # 1, so the comparison isolates the 9:1 dimension weighting.
        rows = {
            (row.resource_id, row.dimension): row
            for row in allocate(host, [workload("pod-a", cpu_request=8.0, memory_request=32.0)])
        }
        cpu = rows[("pod-a", "vCPU")].split_cost
        memory = rows[("pod-a", "GB")].split_cost
        assert cpu / memory == pytest.approx((9.0 * 8.0) / 32.0)

    def test_parent_is_the_host_not_the_workload(self) -> None:
        host = ecs_host("i-abc")
        rows = allocate(host, [workload("task-a"), workload("task-b")])
        assert {row.parent_resource_id for row in rows} == {"i-abc"}

    def test_rows_are_deterministic(self) -> None:
        host = eks_host()
        pods = synthesize_eks_pods(12, host, 0)
        assert allocate(host, pods) == allocate(host, list(reversed(pods)))

    def test_row_sequence_starts_with_vcpu_per_workload(self) -> None:
        rows = allocate(eks_host(), [workload("pod-b"), workload("pod-a")])
        assert [(row.resource_id, row.dimension) for row in rows] == [
            ("pod-a", "vCPU"),
            ("pod-a", "GB"),
            ("pod-b", "vCPU"),
            ("pod-b", "GB"),
        ]

    def test_split_row_is_immutable(self) -> None:
        rows = allocate(eks_host(), [workload("pod-a")])
        with pytest.raises(dataclasses.FrozenInstanceError):
            rows[0].split_cost = 1.0  # type: ignore[misc]

    def test_cost_per_dimension_sums_to_the_host_cost(self) -> None:
        host = eks_host()
        rows = allocate(host, synthesize_eks_pods(4, host, 0))
        rows_by_dimension: dict[str, list[SplitRow]] = {"vCPU": [], "GB": []}
        for row in rows:
            rows_by_dimension[row.dimension].append(row)
        cpu_total = sum(row.split_cost + row.unused_cost for row in rows_by_dimension["vCPU"])
        memory_total = sum(row.split_cost + row.unused_cost for row in rows_by_dimension["GB"])
        share = 9.0 * host.vcpu / (9.0 * host.vcpu + host.memory_gib)
        assert cpu_total == pytest.approx(host.unblended_cost * share, abs=1e-9)
        assert memory_total == pytest.approx(host.unblended_cost * (1.0 - share), abs=1e-9)
