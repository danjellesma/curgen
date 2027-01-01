"""FluxDirector mixin: EBS snapshots.

A snapshot is its own billed resource. It bills for the data it stores, stays when its
source volume is deleted, and can move to the archive tier and back. AWS's rules are in
https://docs.aws.amazon.com/ebs/latest/userguide/snapshot-archive-pricing.html.

Two archive charges are billed once rather than every hour: retrieving data, and leaving
the archive before the minimum storage period ends. Each is held on the snapshot for one
hour and then cleared by :meth:`EBSSnapshotDirectorMixin.settle_snapshots`, so it renders
as one hourly row and appears in one hourly checkpoint.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from curgen.director.core import DirectorCoreMixin
from curgen.models import (
    EBSResource,
    EBSSnapshotResource,
    EBSSnapshotTier,
    EBSState,
    ResourceState,
)

logger = logging.getLogger(__name__)

#: The archive tier's minimum storage period.
MINIMUM_ARCHIVE_DAYS = 90

_ONE_HOUR = timedelta(hours=1)


class EBSSnapshotDirectorMixin(DirectorCoreMixin):
    """Create, archive, restore and delete EBS snapshots."""

    def create_snapshot(
        self,
        volume_id: str,
        stored_size_gb: float | None = None,
        changed_percent: float | None = None,
        full_size_gb: float | None = None,
        tags: dict[str, str] | None = None,
    ) -> str | None:
        """Take a snapshot of a volume, complete and billed at once.

        The first snapshot of a volume is full. It stores the whole volume unless
        ``stored_size_gb`` or ``full_size_gb`` says how much was written, and ignores
        ``changed_percent``. A later one stores what changed since the previous snapshot,
        so it needs ``stored_size_gb`` or ``changed_percent``.

        Args:
            volume_id: The volume to copy. It must be available or in use.
            stored_size_gb: GB the snapshot stores in the standard tier.
            changed_percent: The part of the volume's size that changed since the previous
                snapshot, in percent.
            full_size_gb: GB written to the volume, which an archived copy stores. By
                default it is what the previous snapshot had, or the stored size if larger.
            tags: Optional tags to apply to the snapshot.

        Returns:
            The resource ID (ARN) of the new snapshot, or ``None`` if the volume or the
            sizes do not allow one.
        """
        volume = self.world.get_resource(volume_id)
        if not isinstance(volume, EBSResource):
            logger.warning("create_snapshot: %s is not an EBS volume", volume_id)
            return None
        if volume.ebs_state not in (EBSState.AVAILABLE, EBSState.IN_USE):
            logger.warning(
                "create_snapshot: volume %s in state %s, expected AVAILABLE or IN_USE",
                volume_id,
                volume.ebs_state,
            )
            return None

        previous = self._previous_snapshot(volume_id)
        if previous is None:
            full = full_size_gb if full_size_gb is not None else stored_size_gb
            full = float(volume.size_gb) if full is None else full
            stored = full if stored_size_gb is None else stored_size_gb
        else:
            if stored_size_gb is not None:
                stored = stored_size_gb
            elif changed_percent is not None:
                stored = volume.size_gb * changed_percent / 100
            else:
                logger.warning(
                    "create_snapshot: volume %s already has a snapshot; the next one needs "
                    "stored_size_gb or changed_percent",
                    volume_id,
                )
                return None
            full = max(previous.full_size_gb, stored) if full_size_gb is None else full_size_gb
        if not stored <= full <= volume.size_gb:
            logger.warning(
                "create_snapshot: %s GB stored of %s GB in full does not fit volume %s (%d GB)",
                stored,
                full,
                volume_id,
                volume.size_gb,
            )
            return None

        return self._add_snapshot(
            volume_id,
            volume.account_id,
            volume.region,
            stored_size_gb=stored,
            full_size_gb=full,
            source_volume_name=volume.tags.get("Name"),
            tags=tags,
        )

    def create_orphaned_snapshot(
        self, size_gb: float, account_id: str, region: str, tags: dict[str, str] | None = None
    ) -> str:
        """Add a full snapshot whose source volume was deleted before the simulation.

        Args:
            size_gb: GB the snapshot stores.
            account_id: AWS account that owns the snapshot.
            region: AWS region of the snapshot.
            tags: Optional tags to apply to the snapshot.

        Returns:
            The resource ID (ARN) of the snapshot.
        """
        volume_id = f"vol-{self.world.random.randbytes(9).hex()[:17]}"
        snapshot_id = self._add_snapshot(
            volume_id, account_id, region, stored_size_gb=size_gb, full_size_gb=size_gb, tags=tags
        )
        self._mark_source_volume_deleted(volume_id)
        return snapshot_id

    def _add_snapshot(
        self,
        volume_id: str,
        account_id: str,
        region: str,
        *,
        stored_size_gb: float,
        full_size_gb: float,
        source_volume_name: str | None = None,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Add a standard-tier snapshot to the world and announce it."""
        snapshot_id = f"snap-{self.world.random.randbytes(9).hex()[:17]}"
        current_time = self._get_simulation_time()
        snapshot = EBSSnapshotResource(
            # AWS's snapshot ARN has no account ID:
            # https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazonec2.html
            id=f"arn:aws:ec2:{region}::snapshot/{snapshot_id}",
            account_id=account_id,
            region=region,
            state=ResourceState.ACTIVE,
            created_at=current_time,
            tags=tags or {},
            snapshot_id=snapshot_id,
            source_volume_id=volume_id,
            source_volume_name=source_volume_name,
            stored_size_gb=stored_size_gb,
            full_size_gb=full_size_gb,
        )
        self.world.add_resource(snapshot)
        # A snapshot is regional, so a zone the event names for other resources is not its own.
        snapshot.availability_zone = None
        self.total_resources_created += 1
        self._volume_snapshots.setdefault(volume_id, []).append(snapshot.id)
        self._notify_state_change(
            snapshot, ResourceState.PENDING, ResourceState.ACTIVE, current_time
        )
        return snapshot.id

    def archive_snapshot(self, resource_id: str) -> bool:
        """Move a standard-tier snapshot to the archive tier, which stores a full copy.

        Args:
            resource_id: The ID (ARN) of the snapshot.

        Returns:
            True if the snapshot was archived, False if it is not in the standard tier.
        """
        snapshot = self._snapshot_in_tier(resource_id, EBSSnapshotTier.STANDARD, "archive_snapshot")
        if snapshot is None:
            return False
        snapshot.storage_tier = EBSSnapshotTier.ARCHIVE
        snapshot.archived_at = self._get_simulation_time()
        self._announce_snapshot(snapshot)
        return True

    def restore_snapshot(self, resource_id: str, restore_days: int | None = None) -> bool:
        """Restore an archived snapshot to the standard tier, billing its retrieval once.

        A permanent restore leaves a full snapshot in the standard tier, and bills the rest
        of the minimum archive period. A temporary one bills in both tiers until it ends.

        Args:
            resource_id: The ID (ARN) of the snapshot.
            restore_days: How many days a temporary restore lasts. ``None`` restores it
                permanently.

        Returns:
            True if the snapshot was restored, False if it is not archived or a temporary
            restore is already active.
        """
        snapshot = self._snapshot_in_tier(resource_id, EBSSnapshotTier.ARCHIVE, "restore_snapshot")
        if snapshot is None:
            return False
        if snapshot.restored_until is not None:
            logger.warning("restore_snapshot: %s is already restored temporarily", resource_id)
            return False
        if restore_days is None:
            early_delete = self._leave_archive(snapshot)
            snapshot.storage_tier = EBSSnapshotTier.STANDARD
            snapshot.stored_size_gb = snapshot.full_size_gb
        else:
            early_delete = 0.0
            snapshot.restored_until = self._get_simulation_time() + timedelta(days=restore_days)
            self._temporary_restores[snapshot.id] = snapshot
        self._charge_once(snapshot, snapshot.full_size_gb, early_delete)
        self._announce_snapshot(snapshot)
        return True

    def delete_snapshot(self, resource_id: str) -> bool:
        """Delete a snapshot, billing the rest of an archived one's minimum period once.

        Args:
            resource_id: The ID (ARN) of the snapshot.

        Returns:
            True if the snapshot was deleted, False if it does not exist.
        """
        snapshot = self._live_snapshot(resource_id, "delete_snapshot")
        if snapshot is None:
            return False
        if snapshot.storage_tier == EBSSnapshotTier.ARCHIVE:
            self._charge_once(snapshot, 0.0, self._leave_archive(snapshot))
        self._volume_snapshots[snapshot.source_volume_id].remove(snapshot.id)
        current_time = self._get_simulation_time()
        self.world.update_resource_state(snapshot.id, ResourceState.TERMINATED, current_time)
        self._notify_state_change(
            snapshot, ResourceState.ACTIVE, ResourceState.TERMINATED, current_time
        )
        return True

    def settle_snapshots(self, current_time: datetime) -> None:
        """Clear one-time charges that have billed their hour, and end temporary restores.

        Runs at every hour tick before the hour's events and checkpoint.

        Args:
            current_time: The simulation time of the tick.
        """
        changed: dict[str, EBSSnapshotResource] = {}
        for resource_id, charges in list(self._snapshot_charges.items()):
            # A charge made between ticks first bills at the next one, so it stays for that hour.
            waiting = [charge for charge in charges if current_time - charge[0] < _ONE_HOUR]
            if len(waiting) == len(charges):
                continue
            snapshot = self.world.get_resource(resource_id)
            if not isinstance(snapshot, EBSSnapshotResource):
                raise TypeError(f"{resource_id} has snapshot charges but is not a snapshot")
            self._set_pending_charges(snapshot, waiting)
            changed[resource_id] = snapshot
        for resource_id, snapshot in list(self._temporary_restores.items()):
            if snapshot.restored_until is not None and snapshot.restored_until <= current_time:
                snapshot.restored_until = None
                del self._temporary_restores[resource_id]
                changed[resource_id] = snapshot
        for snapshot in changed.values():
            self._announce_snapshot(snapshot)

    def _mark_source_volume_deleted(self, volume_id: str) -> None:
        """Record on a deleted volume's snapshots that they have outlived it."""
        for resource_id in self._volume_snapshots.get(volume_id, ()):
            snapshot = self.world.get_resource(resource_id)
            if isinstance(snapshot, EBSSnapshotResource):
                snapshot.source_volume_deleted = True

    def _previous_snapshot(self, volume_id: str) -> EBSSnapshotResource | None:
        """Return the newest standard-tier snapshot a new one of the volume builds on."""
        for resource_id in reversed(self._volume_snapshots.get(volume_id, [])):
            snapshot = self.world.get_resource(resource_id)
            if (
                isinstance(snapshot, EBSSnapshotResource)
                and snapshot.storage_tier == EBSSnapshotTier.STANDARD
            ):
                return snapshot
        return None

    def _live_snapshot(self, resource_id: str, action: str) -> EBSSnapshotResource | None:
        """Return a snapshot that is not deleted, or log why ``action`` cannot apply."""
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, EBSSnapshotResource):
            logger.warning("%s: %s is not an EBS snapshot", action, resource_id)
            return None
        if resource.state != ResourceState.ACTIVE:
            logger.warning("%s: %s is %s, expected active", action, resource_id, resource.state)
            return None
        return resource

    def _snapshot_in_tier(
        self, resource_id: str, tier: EBSSnapshotTier, action: str
    ) -> EBSSnapshotResource | None:
        """Return a live snapshot stored in ``tier``, or log why ``action`` cannot apply."""
        snapshot = self._live_snapshot(resource_id, action)
        if snapshot is not None and snapshot.storage_tier != tier:
            logger.warning(
                "%s: %s is in the %s tier, expected %s",
                action,
                resource_id,
                snapshot.storage_tier,
                tier,
            )
            return None
        return snapshot

    def _leave_archive(self, snapshot: EBSSnapshotResource) -> float:
        """Take a snapshot out of the archive tier.

        Returns:
            The GB-hours left of its minimum storage period, to the nearest whole hour.
        """
        served = timedelta(0)
        if snapshot.archived_at is not None:
            served = self._get_simulation_time() - snapshot.archived_at
        unserved_hours = max(0, round((timedelta(days=MINIMUM_ARCHIVE_DAYS) - served) / _ONE_HOUR))
        snapshot.archived_at = None
        snapshot.restored_until = None
        self._temporary_restores.pop(snapshot.id, None)
        return snapshot.full_size_gb * unserved_hours

    def _charge_once(
        self, snapshot: EBSSnapshotResource, retrieval_gb: float, early_delete_gb_hours: float
    ) -> None:
        """Hold a one-time charge on a snapshot until it has billed one hour."""
        if not retrieval_gb and not early_delete_gb_hours:
            return
        charges = self._snapshot_charges.setdefault(snapshot.id, [])
        charges.append((self._get_simulation_time(), retrieval_gb, early_delete_gb_hours))
        self._set_pending_charges(snapshot, charges)

    def _set_pending_charges(
        self, snapshot: EBSSnapshotResource, charges: list[tuple[datetime, float, float]]
    ) -> None:
        """Make ``charges`` the one-time charges a snapshot bills now."""
        if charges:
            self._snapshot_charges[snapshot.id] = charges
        else:
            self._snapshot_charges.pop(snapshot.id, None)
        snapshot.pending_retrieval_gb = sum(charge[1] for charge in charges)
        snapshot.pending_early_delete_gb_hours = sum(charge[2] for charge in charges)

    def _announce_snapshot(self, snapshot: EBSSnapshotResource) -> None:
        """Record a change of what a snapshot bills that is not a change of its state."""
        self._notify_state_change(
            snapshot, snapshot.state, snapshot.state, self._get_simulation_time()
        )
