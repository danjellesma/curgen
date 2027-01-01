"""FluxDirector mixin: Aurora cluster and DB instance lifecycle methods.

An Aurora cluster is a storage volume plus one writer instance and up to fifteen
readers. The cluster pays for storage, I/O and backup; each instance pays for its own
compute. Most operations act on the whole cluster, so a cluster and its instances move
through their states together.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import simpy

from curgen.director.core import DirectorCoreMixin
from curgen.director.services.rds import RDS_AUTOMATIC_RESTART_SECONDS
from curgen.models import (
    AURORA_IO_OPTIMIZED,
    AURORA_MAX_READERS,
    AURORA_SERVERLESS_CLASS,
    AuroraClusterResource,
    AuroraClusterState,
    AuroraEngine,
    AuroraInstanceResource,
    AuroraInstanceState,
    AuroraStorageType,
    ResourceState,
)
from curgen.naming import friendly_name

if TYPE_CHECKING:
    from collections.abc import Generator
    from typing import Literal

logger = logging.getLogger(__name__)

#: Instance class used when a scenario names neither a class nor a capacity.
DEFAULT_AURORA_INSTANCE_CLASS = "db.r6g.large"

#: AWS allows one switch from Aurora Standard to Aurora I/O-Optimized in this period.
#: Switching back to Standard is allowed at any time.
IO_OPTIMIZED_SWITCH_INTERVAL = timedelta(days=30)

#: The generic resource state of each Aurora state, for clusters and instances alike.
_RESOURCE_STATES: dict[str, ResourceState] = {
    "creating": ResourceState.CREATING,
    "available": ResourceState.ACTIVE,
    "stopping": ResourceState.STOPPING,
    "stopped": ResourceState.STOPPED,
    "starting": ResourceState.PENDING,
    "deleting": ResourceState.DELETING,
    "deleted": ResourceState.TERMINATED,
}


def aurora_cluster_arn(db_cluster_identifier: str, account_id: str, region: str) -> str:
    """Return the ARN of an Aurora DB cluster."""
    return f"arn:aws:rds:{region}:{account_id}:cluster:{db_cluster_identifier}"


class AuroraDirectorMixin(DirectorCoreMixin):
    #: Current automatic-restart timer per stopped cluster; see
    #: :class:`curgen.director.services.rds.RDSDirectorMixin` for how tokens work.
    _aurora_restart_tokens: dict[str, object]

    def _aurora_restart_token_map(self) -> dict[str, object]:
        tokens: dict[str, object] | None = getattr(self, "_aurora_restart_tokens", None)
        if tokens is None:
            tokens = {}
            self._aurora_restart_tokens = tokens
        return tokens

    # ========== Helpers ==========

    def _generate_aurora_cluster_identifier(self) -> str:
        """Generate a cluster identifier for a cluster the scenario does not name."""
        return friendly_name(self.world.random.getrandbits(24), "database")

    def _aurora_cluster(self, resource_id: str, operation: str) -> AuroraClusterResource | None:
        """Return the cluster with this ID, logging why an operation cannot use it."""
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, AuroraClusterResource):
            logger.warning("%s: %s is not an Aurora cluster", operation, resource_id)
            return None
        return resource

    def _available_aurora_cluster(
        self, resource_id: str, operation: str
    ) -> AuroraClusterResource | None:
        """Return the cluster if it is available; AWS refuses changes in any other state."""
        cluster = self._aurora_cluster(resource_id, operation)
        if cluster is not None and cluster.aurora_state is not AuroraClusterState.AVAILABLE:
            logger.warning(
                "%s: cluster %s is %s, expected available",
                operation,
                resource_id,
                cluster.aurora_state.value,
            )
            return None
        return cluster

    def _aurora_instances(self, cluster: AuroraClusterResource) -> list[AuroraInstanceResource]:
        """Return the cluster's existing instances in creation order."""
        return [
            resource
            for resource in self.world.resources.values()
            if isinstance(resource, AuroraInstanceResource)
            and resource.cluster_id == cluster.id
            and resource.aurora_state is not AuroraInstanceState.DELETED
        ]

    def _set_aurora_state(
        self, resource: AuroraClusterResource | AuroraInstanceResource, state: str
    ) -> None:
        """Move a cluster or instance to a state and announce it."""
        now = self._get_simulation_time()
        old_state = resource.state
        new_state = _RESOURCE_STATES[state]
        if isinstance(resource, AuroraClusterResource):
            resource.aurora_state = AuroraClusterState(state)
        else:
            resource.aurora_state = AuroraInstanceState(state)
        self.world.update_resource_state(resource.id, new_state, now)
        self._notify_state_change(resource, old_state, new_state, now)

    def _begin_aurora_transition(
        self,
        resources: Sequence[AuroraClusterResource | AuroraInstanceResource],
        through: str,
        to: str,
        delay_seconds: int,
    ) -> None:
        """Move resources to ``through`` now and to ``to`` after the delay."""
        for resource in resources:
            self._set_aurora_state(resource, through)
        self.env.process(
            self._finish_aurora_transition([r.id for r in resources], through, to, delay_seconds)
        )

    def _finish_aurora_transition(
        self, resource_ids: Sequence[str], through: str, to: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process that completes a transition for resources still in it."""
        yield self.env.timeout(delay_seconds)
        for resource_id in resource_ids:
            resource = self.world.get_resource(resource_id)
            if not isinstance(resource, AuroraClusterResource | AuroraInstanceResource):
                continue
            if resource.aurora_state.value != through:
                # A delete overtook it, for example a reader deleted while being created.
                continue
            self._set_aurora_state(resource, to)
            if to == "stopped" and isinstance(resource, AuroraClusterResource):
                self._schedule_aurora_automatic_restart(resource.id)

    def _add_aurora_instance(
        self,
        cluster: AuroraClusterResource,
        role: Literal["writer", "reader"],
        db_instance_class: str,
        average_acu: float | None,
        tags: dict[str, str],
        now: datetime,
    ) -> AuroraInstanceResource:
        """Add one instance to a cluster, named as the RDS console names it."""
        number = 1 + sum(
            isinstance(resource, AuroraInstanceResource) and resource.cluster_id == cluster.id
            for resource in self.world.resources.values()
        )
        identifier = f"{cluster.db_cluster_identifier}-instance-{number}"
        arn = f"arn:aws:rds:{cluster.region}:{cluster.account_id}:db:{identifier}"
        instance = AuroraInstanceResource(
            id=arn,
            account_id=cluster.account_id,
            region=cluster.region,
            state=ResourceState.CREATING,
            created_at=now,
            tags=dict(tags),
            cluster_id=cluster.id,
            db_cluster_identifier=cluster.db_cluster_identifier,
            db_instance_identifier=identifier,
            db_instance_arn=arn,
            db_instance_class=db_instance_class,
            engine=cluster.engine,
            instance_role=role,
            storage_type=cluster.storage_type,
            average_acu=average_acu,
        )
        self.world.add_resource(instance)
        self.total_resources_created += 1
        return instance

    # ========== Clusters ==========

    def create_aurora_cluster(
        self,
        db_cluster_identifier: str,
        account_id: str,
        region: str,
        engine: AuroraEngine = "aurora-mysql",
        db_instance_class: str | None = None,
        average_acu: float | None = None,
        reader_count: int = 0,
        storage_type: AuroraStorageType = "aurora",
        storage_gb: int = 10,
        monthly_io_requests: int = 0,
        backup_storage_gb: int = 0,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create an Aurora cluster with its writer and any readers.

        Args:
            db_cluster_identifier: The cluster's name.
            account_id: AWS account ID.
            region: AWS region.
            engine: ``aurora-mysql`` or ``aurora-postgresql``.
            db_instance_class: Class of every instance. Defaults to ``db.serverless``
                when ``average_acu`` is given, else to ``db.r6g.large``.
            average_acu: Average capacity units of each Serverless v2 instance.
            reader_count: Number of readers beside the writer.
            storage_type: ``aurora`` (Standard) or ``aurora-iopt1`` (I/O-Optimized).
            storage_gb: Size of the cluster volume in GB.
            monthly_io_requests: I/O requests per month.
            backup_storage_gb: Backup storage in GB beyond the free allocation.
            tags: Tags put on the cluster and on each instance.

        Returns:
            The resource ID of the new cluster.
        """
        if db_instance_class is None:
            db_instance_class = (
                DEFAULT_AURORA_INSTANCE_CLASS if average_acu is None else AURORA_SERVERLESS_CLASS
            )
        now = self._get_simulation_time()
        arn = aurora_cluster_arn(db_cluster_identifier, account_id, region)
        cluster = AuroraClusterResource(
            id=arn,
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=now,
            tags=dict(tags or {}),
            db_cluster_identifier=db_cluster_identifier,
            db_cluster_arn=arn,
            engine=engine,
            storage_type=storage_type,
            storage_gb=storage_gb,
            monthly_io_requests=monthly_io_requests,
            backup_storage_gb=backup_storage_gb,
        )
        self.world.add_resource(cluster)
        self.total_resources_created += 1
        instances = [
            self._add_aurora_instance(
                cluster,
                "writer" if index == 0 else "reader",
                db_instance_class,
                average_acu,
                tags or {},
                now,
            )
            for index in range(1 + reader_count)
        ]
        self._begin_aurora_transition(
            [cluster, *instances], "creating", "available", self.world.random.randint(60, 180)
        )
        return cluster.id

    def delete_aurora_cluster(self, resource_id: str) -> bool:
        """Delete an Aurora cluster and all of its instances.

        A stopped cluster must be started first, as on AWS.

        Args:
            resource_id: The ID of the cluster.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        cluster = self._available_aurora_cluster(resource_id, "delete_aurora_cluster")
        if cluster is None:
            return False
        instances = [
            instance
            for instance in self._aurora_instances(cluster)
            if instance.aurora_state is not AuroraInstanceState.DELETING
        ]
        self._begin_aurora_transition(
            [*instances, cluster], "deleting", "deleted", self.world.random.randint(30, 90)
        )
        return True

    def stop_aurora_cluster(self, resource_id: str) -> bool:
        """Stop an Aurora cluster and all of its instances.

        Storage and backup keep billing; instances and I/O do not. AWS starts the cluster
        again after seven days.

        Args:
            resource_id: The ID of the cluster.

        Returns:
            True if the stop was initiated, False otherwise.
        """
        cluster = self._available_aurora_cluster(resource_id, "stop_aurora_cluster")
        if cluster is None:
            return False
        instances = self._aurora_instances(cluster)
        if any(i.aurora_state is not AuroraInstanceState.AVAILABLE for i in instances):
            logger.warning(
                "stop_aurora_cluster: cluster %s has an instance that is not available",
                resource_id,
            )
            return False
        self._begin_aurora_transition(
            [cluster, *instances], "stopping", "stopped", self.world.random.randint(30, 90)
        )
        return True

    def start_aurora_cluster(self, resource_id: str) -> bool:
        """Start a stopped Aurora cluster and all of its instances.

        Args:
            resource_id: The ID of the cluster.

        Returns:
            True if the start was initiated, False otherwise.
        """
        cluster = self._aurora_cluster(resource_id, "start_aurora_cluster")
        if cluster is None:
            return False
        if cluster.aurora_state is not AuroraClusterState.STOPPED:
            logger.warning(
                "start_aurora_cluster: cluster %s is %s, expected stopped",
                resource_id,
                cluster.aurora_state.value,
            )
            return False
        self._aurora_restart_token_map().pop(resource_id, None)
        self._begin_aurora_transition(
            [cluster, *self._aurora_instances(cluster)],
            "starting",
            "available",
            self.world.random.randint(60, 180),
        )
        return True

    def _schedule_aurora_automatic_restart(self, resource_id: str) -> None:
        """Start the seven-day timer of a cluster that just stopped."""
        token = object()
        self._aurora_restart_token_map()[resource_id] = token
        self.env.process(self._restart_aurora_cluster_automatically(resource_id, token))

    def _restart_aurora_cluster_automatically(
        self, resource_id: str, token: object
    ) -> Generator[simpy.Event]:
        """SimPy process that starts a cluster left stopped for seven days."""
        yield self.env.timeout(RDS_AUTOMATIC_RESTART_SECONDS)
        if self._aurora_restart_token_map().get(resource_id) is not token:
            logger.debug("Automatic restart of %s is stale", resource_id)
            return
        with self._change_cause("automatic_restart"):
            self.start_aurora_cluster(resource_id)

    def update_aurora_cluster(
        self,
        resource_id: str,
        storage_type: AuroraStorageType | None = None,
        storage_gb: int | None = None,
        monthly_io_requests: int | None = None,
        backup_storage_gb: int | None = None,
    ) -> bool:
        """Change an Aurora cluster's storage configuration or usage.

        Switching between Aurora Standard and Aurora I/O-Optimized re-prices the cluster
        and every instance from that moment. Nothing is changed if any part is refused.

        Args:
            resource_id: The ID of the cluster.
            storage_type: ``aurora`` or ``aurora-iopt1``.
            storage_gb: New size of the cluster volume in GB.
            monthly_io_requests: New I/O requests per month.
            backup_storage_gb: New billed backup storage in GB.

        Returns:
            True if the update was applied, False otherwise.
        """
        cluster = self._available_aurora_cluster(resource_id, "update_aurora_cluster")
        if cluster is None:
            return False
        usage = {
            name: value
            for name, value in (
                ("storage_gb", storage_gb),
                ("monthly_io_requests", monthly_io_requests),
                ("backup_storage_gb", backup_storage_gb),
            )
            if value is not None
        }
        switch = storage_type is not None and storage_type != cluster.storage_type
        if not usage and not switch:
            logger.warning("update_aurora_cluster: nothing to change on %s", resource_id)
            return False
        now = self._get_simulation_time()
        if switch and storage_type == AURORA_IO_OPTIMIZED:
            last = cluster.io_optimized_since
            if last is not None and now - last < IO_OPTIMIZED_SWITCH_INTERVAL:
                logger.warning(
                    "update_aurora_cluster: %s switched to I/O-Optimized less than 30 days ago",
                    resource_id,
                )
                return False
            cluster.io_optimized_since = now

        for name, value in usage.items():
            setattr(cluster, name, value)
        changed: list[AuroraClusterResource | AuroraInstanceResource] = [cluster]
        if switch:
            assert storage_type is not None
            cluster.storage_type = storage_type
            for instance in self._aurora_instances(cluster):
                instance.storage_type = storage_type
                if instance.aurora_state is AuroraInstanceState.AVAILABLE:
                    changed.append(instance)
        for resource in changed:
            self._notify_state_change(resource, resource.state, resource.state, now)
        return True

    # ========== Instances ==========

    def add_aurora_readers(
        self,
        resource_id: str,
        reader_count: int = 1,
        db_instance_class: str | None = None,
        average_acu: float | None = None,
        tags: dict[str, str] | None = None,
    ) -> bool:
        """Add readers to an Aurora cluster.

        Args:
            resource_id: The ID of the cluster.
            reader_count: How many readers to add.
            db_instance_class: Their class. Defaults to ``db.serverless`` when
                ``average_acu`` is given, else to the writer's class and capacity.
            average_acu: Average capacity units of each Serverless v2 reader.
            tags: Tags for the new readers.

        Returns:
            True if the readers are being created, False otherwise.
        """
        cluster = self._available_aurora_cluster(resource_id, "add_aurora_readers")
        if cluster is None:
            return False
        instances = self._aurora_instances(cluster)
        readers = sum(instance.instance_role == "reader" for instance in instances)
        if reader_count < 1 or readers + reader_count > AURORA_MAX_READERS:
            logger.warning(
                "add_aurora_readers: cannot add %d readers to %s, which has %d of at most %d",
                reader_count,
                resource_id,
                readers,
                AURORA_MAX_READERS,
            )
            return False
        if db_instance_class is None:
            if average_acu is not None:
                db_instance_class = AURORA_SERVERLESS_CLASS
            else:
                writer = next(i for i in instances if i.instance_role == "writer")
                db_instance_class, average_acu = writer.db_instance_class, writer.average_acu
        now = self._get_simulation_time()
        added = [
            self._add_aurora_instance(
                cluster, "reader", db_instance_class, average_acu, tags or {}, now
            )
            for _ in range(reader_count)
        ]
        self._begin_aurora_transition(
            added, "creating", "available", self.world.random.randint(60, 180)
        )
        return True

    def remove_aurora_readers(self, resource_id: str, reader_count: int = 1) -> bool:
        """Delete an Aurora cluster's newest readers. The writer always stays.

        Args:
            resource_id: The ID of the cluster.
            reader_count: How many readers to delete. Nothing is deleted when the cluster
                has fewer.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        cluster = self._available_aurora_cluster(resource_id, "remove_aurora_readers")
        if cluster is None:
            return False
        readers = [
            instance
            for instance in self._aurora_instances(cluster)
            if instance.instance_role == "reader"
            and instance.aurora_state is AuroraInstanceState.AVAILABLE
        ]
        if not 1 <= reader_count <= len(readers):
            logger.warning(
                "remove_aurora_readers: cannot remove %d of the %d available readers of %s",
                reader_count,
                len(readers),
                resource_id,
            )
            return False
        self._begin_aurora_transition(
            readers[-reader_count:], "deleting", "deleted", self.world.random.randint(30, 90)
        )
        return True

    def update_aurora_instance(self, resource_id: str, average_acu: float | None = None) -> bool:
        """Change the average capacity an Aurora Serverless v2 instance uses.

        Args:
            resource_id: The ID of the instance.
            average_acu: New average Aurora capacity units.

        Returns:
            True if the update was applied, False otherwise.
        """
        instance = self.world.get_resource(resource_id)
        if (
            not isinstance(instance, AuroraInstanceResource)
            or instance.aurora_state is not AuroraInstanceState.AVAILABLE
            or instance.average_acu is None
            or average_acu is None
        ):
            logger.warning(
                "update_aurora_instance: %s is not an available Serverless v2 instance, "
                "or no average_acu was given",
                resource_id,
            )
            return False
        instance.average_acu = average_acu
        self._notify_state_change(
            instance, instance.state, instance.state, self._get_simulation_time()
        )
        return True
