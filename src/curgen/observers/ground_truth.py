"""Ground Truth Observer for CURGen simulation.

This observer generates the "answer key" data that contains known cost deltas
for validating cost-change-detection logic. It records both individual state
changes and hourly checkpoints with expected cost calculations.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import TextIO

from curgen.billing_interval import is_billable
from curgen.models import (
    APIGatewayResource,
    BedrockResource,
    CloudFrontDistributionResource,
    CloudWatchLogsResource,
    DynamoDBResource,
    EBSResource,
    EC2Resource,
    ECSServiceResource,
    ECSTaskResource,
    EKSClusterResource,
    EKSNodeGroupResource,
    ElastiCacheResource,
    ELBResource,
    KMSKeyResource,
    LambdaResource,
    NATGatewayResource,
    OpenSearchResource,
    RDSResource,
    RedshiftResource,
    Resource,
    ResourceState,
    S3BucketResource,
    SecretsManagerResource,
    SNSTopicResource,
    SQSQueueResource,
)
from curgen.observers.base import Observer
from curgen.pricing import PricingLoader, sum_line_items
from curgen.world import WorldState


class GroundTruthObserver(Observer):
    """Observer that records ground truth data for cost validation.

    The GroundTruthObserver is the "Answer Key" that tracks every state change
    with its associated cost delta, and generates hourly checkpoints summarizing
    the expected total cost of running resources.

    Attributes:
        output_dir: Directory where output files will be written.
        world_state: Reference to the shared WorldState container.
        pricing_loader: Pricing data loader for cost calculations.
        previous_hour_cost: Total cost from the previous hour checkpoint.
        changes_this_hour: Count of state changes since last hour boundary.
        current_file_date: Date of the currently open output file.
        current_file: Handle to the currently open JSONL file.
    """

    def __init__(
        self,
        output_dir: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
    ) -> None:
        """Initialize the GroundTruthObserver.

        Args:
            output_dir: Directory where output files will be written.
            world_state: Reference to the shared WorldState container.
            pricing_loader: Pricing data loader for cost calculations.
        """
        super().__init__(output_dir, world_state)
        self.pricing_loader = pricing_loader
        self.previous_hour_cost: float = 0.0
        self.changes_this_hour: int = 0
        self.current_file_date: str | None = None
        self.current_file: TextIO | None = None
        self._file_lock = threading.Lock()
        self._anomaly_definitions: Sequence[object] = []
        # resource_id -> the hourly cost this resource was last known to bill.
        # This is ground truth's own running model of the bill, kept
        # independently of the interval ledger CUR 2.0 renders from. See
        # `_billed_cost_delta` for why per-event deltas cannot be derived from
        # the state transition alone.
        self._billed_cost: dict[str, float] = {}

    def _get_output_path(self, timestamp: datetime) -> Path:
        """Get the output file path for a given timestamp.

        Args:
            timestamp: The timestamp to generate the path for.

        Returns:
            Path to the JSONL output file.
        """
        date_str = timestamp.strftime("%Y-%m-%d")
        ground_truth_dir = self.output_dir / "ground_truth"
        ground_truth_dir.mkdir(parents=True, exist_ok=True)
        return ground_truth_dir / f"ground_truth_{date_str}.jsonl"

    def _ensure_file_for_date(self, timestamp: datetime) -> None:
        """Ensure the output file is open for the given date.

        Opens a new file if the date has changed or no file is open.
        Thread-safe: writes are serialized by a lock.

        Args:
            timestamp: The timestamp determining which file to use.
        """
        date_str = timestamp.strftime("%Y-%m-%d")

        with self._file_lock:
            if self.current_file_date != date_str:
                # Close existing file if open
                if self.current_file is not None:
                    self.current_file.close()

                # Open new file for this date
                output_path = self._get_output_path(timestamp)
                self.current_file = output_path.open("a", encoding="utf-8")
                self.current_file_date = date_str

    def _write_record(self, record: dict[str, object]) -> None:
        """Write a record to the current output file.

        Thread-safe: writes are serialized by a lock.
        Records are buffered by Python's file buffering; the file is
        flushed automatically on close (via date rollover or finalize).

        Args:
            record: The record to write as a JSON line.
        """
        with self._file_lock:
            if self.current_file is not None:
                json.dump(record, self.current_file, default=str)
                self.current_file.write("\n")

    def _get_hourly_cost(self, resource: Resource) -> float:
        """Get the hourly cost for a resource.

        Args:
            resource: The resource to get the cost for.

        Returns:
            The hourly cost in USD. Returns 0.0 for unsupported resource types.
        """
        if isinstance(resource, EC2Resource):
            return sum_line_items(
                self.pricing_loader.price_ec2(
                    service="ec2",
                    region=resource.region,
                    instance_type=resource.instance_type,
                )
            )
        if isinstance(resource, ELBResource):
            return sum_line_items(
                self.pricing_loader.price_elb(
                    lb_type=resource.lb_type,
                    lcu_hours=resource.lcu_hours,
                    region=resource.region,
                )
            )
        if isinstance(resource, EBSResource):
            return sum_line_items(
                self.pricing_loader.price_ebs(
                    volume_type=resource.volume_type,
                    size_gb=resource.size_gb,
                    iops=resource.iops,
                    throughput=resource.throughput,
                    region=resource.region,
                )
            )
        if isinstance(resource, LambdaResource):
            return sum_line_items(
                self.pricing_loader.price_lambda(
                    memory_mb=resource.memory_mb,
                    region=resource.region,
                )
            )
        if isinstance(resource, DynamoDBResource):
            return sum_line_items(
                self.pricing_loader.price_dynamodb(
                    billing_mode=resource.billing_mode.value,
                    read_capacity_units=resource.read_capacity_units,
                    write_capacity_units=resource.write_capacity_units,
                    storage_gb=resource.storage_gb,
                    region=resource.region,
                )
            )
        if isinstance(resource, RDSResource):
            return sum_line_items(
                self.pricing_loader.price_rds(
                    engine=resource.engine,
                    db_instance_class=resource.db_instance_class,
                    allocated_storage=resource.allocated_storage,
                    storage_type=resource.storage_type,
                    iops=resource.iops,
                    multi_az=resource.multi_az,
                    region=resource.region,
                )
            )
        if isinstance(resource, EKSClusterResource):
            return sum_line_items(
                self.pricing_loader.price_eks_cluster(
                    region=resource.region,
                )
            )
        if isinstance(resource, EKSNodeGroupResource):
            return sum_line_items(
                self.pricing_loader.price_eks_nodegroup(
                    instance_types=resource.instance_types,
                    desired_size=resource.desired_size,
                    region=resource.region,
                )
            )
        if isinstance(resource, ECSServiceResource):
            cpu = resource.tags.get("_cpu", "256")
            memory = resource.tags.get("_memory", "512")
            return sum_line_items(
                self.pricing_loader.price_ecs_service(
                    cpu=cpu,
                    memory=memory,
                    desired_count=resource.running_count,
                    launch_type=resource.launch_type.value,
                    region=resource.region,
                )
            )
        if isinstance(resource, ECSTaskResource):
            return sum_line_items(
                self.pricing_loader.price_ecs_fargate(
                    cpu=resource.cpu,
                    memory=resource.memory,
                    region=resource.region,
                    spot=resource.launch_type.value == "FARGATE_SPOT",
                )
            )
        if isinstance(resource, ElastiCacheResource):
            return sum_line_items(
                self.pricing_loader.price_elasticache(
                    node_type=resource.node_type,
                    engine=resource.engine,
                    num_nodes=resource.num_cache_nodes,
                    region=resource.region,
                )
            )
        if isinstance(resource, OpenSearchResource):
            return sum_line_items(
                self.pricing_loader.price_opensearch(
                    instance_type=resource.instance_type,
                    instance_count=resource.instance_count,
                    ebs_volume_size=resource.ebs_volume_size,
                    region=resource.region,
                    ebs_volume_type=resource.ebs_volume_type,
                    dedicated_master_enabled=resource.dedicated_master_enabled,
                    dedicated_master_type=resource.dedicated_master_type,
                    dedicated_master_count=resource.dedicated_master_count,
                )
            )
        if isinstance(resource, RedshiftResource):
            return sum_line_items(
                self.pricing_loader.price_redshift(
                    node_type=resource.node_type,
                    number_of_nodes=resource.number_of_nodes,
                    region=resource.region,
                )
            )
        if isinstance(resource, SQSQueueResource):
            return sum_line_items(
                self.pricing_loader.price_sqs(
                    fifo_queue=resource.fifo_queue,
                    monthly_requests=resource.monthly_requests,
                    region=resource.region,
                )
            )
        if isinstance(resource, SNSTopicResource):
            return sum_line_items(
                self.pricing_loader.price_sns(
                    monthly_notifications=resource.monthly_notifications,
                    region=resource.region,
                    fifo_topic=resource.fifo_topic,
                )
            )
        if isinstance(resource, S3BucketResource):
            storage_gb = resource.storage_bytes / (1024**3)
            return sum_line_items(
                self.pricing_loader.price_s3(
                    storage_class=resource.storage_class.value,
                    storage_gb=storage_gb,
                    region=resource.region,
                )
            )
        if isinstance(resource, NATGatewayResource):
            return sum_line_items(
                self.pricing_loader.price_natgateway(
                    data_processed_gb=resource.data_processed_gb,
                    region=resource.region,
                )
            )
        if isinstance(resource, CloudWatchLogsResource):
            stored_gb = resource.stored_bytes / (1024**3)
            ingested_gb_per_month = resource.ingested_bytes_per_month / (1024**3)
            return sum_line_items(
                self.pricing_loader.price_cloudwatchlogs(
                    stored_gb=stored_gb,
                    ingested_gb_per_month=ingested_gb_per_month,
                    region=resource.region,
                )
            )
        if isinstance(resource, CloudFrontDistributionResource):
            return sum_line_items(
                self.pricing_loader.price_cloudfront(
                    monthly_requests=resource.monthly_requests,
                    data_transfer_gb=resource.data_transfer_gb,
                    region=resource.region,
                )
            )
        if isinstance(resource, SecretsManagerResource):
            return sum_line_items(
                self.pricing_loader.price_secretsmanager(
                    monthly_api_calls=resource.monthly_api_calls,
                    region=resource.region,
                )
            )
        if isinstance(resource, APIGatewayResource):
            return sum_line_items(
                self.pricing_loader.price_apigateway(
                    api_type=resource.api_type,
                    monthly_requests=resource.monthly_requests,
                    region=resource.region,
                )
            )
        if isinstance(resource, KMSKeyResource):
            return sum_line_items(
                self.pricing_loader.price_kms(
                    key_spec=resource.key_spec,
                    monthly_requests=resource.monthly_requests,
                    region=resource.region,
                )
            )
        if isinstance(resource, BedrockResource):
            return sum_line_items(
                self.pricing_loader.price_bedrock(
                    provider=resource.provider,
                    model=resource.model_id,
                    tier=resource.tier,
                    input_tokens_per_hour=resource.hourly_input_tokens,
                    output_tokens_per_hour=resource.hourly_output_tokens,
                    cache_read_tokens_per_hour=resource.hourly_cache_read_tokens,
                    cache_write_tokens_per_hour=resource.hourly_cache_write_tokens,
                    region=resource.region,
                )
            )
        return 0.0

    def _billed_cost_delta(self, resource: Resource) -> float:
        """Return this resource's change in billed hourly cost, and record it.

        The delta is ``cost_now - cost_before``, where ``cost_now`` is the
        resource's hourly cost if :func:`is_billable` accepts it and ``0.0``
        otherwise, and ``cost_before`` is what this observer last recorded for
        the resource. Recording the post-change value is what makes the next
        event's delta correct.

        Why this is not derived from ``(old_state, new_state)``: the previous
        implementation decided billability from the base ``ResourceState``
        alone. Every service's base billable state is ``RUNNING`` or
        ``ACTIVE``, so that set was never wrong about *which* base state bills
        -- it was blind to the *sub-state* dimension that 18 of 20 services
        also require. Three consequences, all real in shipped scenarios:

        - ``modify_volume`` changes the price but not billability, so the delta
          was a flat ``0.0`` where cost genuinely moved. ``ec2_ebs_lifecycle``
          annotates one such event "Expected cost increase".
        - ``scale_eks_nodegroup``, ``update_opensearch_domain`` and
          ``modify_elasticache_cluster`` pass a *synthetic* ``UPDATING`` new
          state the resource never actually took, producing a spurious
          ``-cost``, while the completing transition passed ``(ACTIVE,
          ACTIVE)`` and so produced no matching ``+cost``. A scale cycle
          permanently lost that cost.
        - Billability could flip with no base-state change at all.

        Cost-difference form also handles re-pricing correctly, which a
        billability-flip form cannot: a volume resized 250 -> 500 GiB bills the
        difference, not the new total.

        Args:
            resource: The resource that changed, already mutated. The director
                calls ``_notify_state_change`` after the world update, so
                ``is_billable(resource=resource)`` reflects the new state.

        Returns:
            The change in hourly billed cost: positive when cost starts or
            rises, negative when it stops or falls.
        """
        cost_now = self._get_hourly_cost(resource) if is_billable(resource=resource) else 0.0
        cost_before = self._billed_cost.get(resource.id, 0.0)
        self._billed_cost[resource.id] = cost_now
        return cost_now - cost_before

    def prime_baseline_costs(self) -> None:
        """Seed :attr:`_billed_cost` from the resources already in the world.

        Baseline resources are created under ``_suppress_notifications``, so
        they produce no ``on_state_change`` and the observer never sees them.
        Without seeding, the first event touching a baseline resource would
        read ``cost_before`` as ``0.0`` and report its entire hourly cost as a
        fresh delta -- a stop would net to zero instead of ``-cost``.

        The director calls this right after baseline initialization, alongside
        the equivalent priming of ``previous_hour_cost``.
        """
        for resource in self.world_state.get_all_resources():
            self._billed_cost[resource.id] = (
                self._get_hourly_cost(resource) if is_billable(resource=resource) else 0.0
            )

    def _calculate_total_expected_cost(self) -> float:
        """Calculate the total expected hourly cost for all billable resources.

        Billability is delegated to :func:`curgen.billing_interval.is_billable`,
        the same predicate the interval ledger uses to decide what CUR bills.
        A base-state check of ``RUNNING``/``ACTIVE`` is not sufficient: several
        services carry a sub-state that leaves the billable range while the
        base state stays put. A disabled CloudFront distribution is the clear
        case -- ``disable_cloudfront_distribution`` moves ``cloudfront_state``
        off ``DEPLOYED`` and clears ``enabled``, but never touches
        ``resource.state``, so a base-state check keeps billing it forever
        after CUR has correctly stopped.

        Sharing one predicate with the ledger is the point: ground truth is
        this project's answer key, and an answer key derived from a second,
        parallel notion of "billable" can drift from the bill it is supposed
        to verify.

        Returns:
            The sum of hourly costs for every resource ``is_billable()``
            accepts.
        """
        return sum(
            self._get_hourly_cost(resource)
            for resource in self.world_state.get_all_resources()
            if is_billable(resource=resource)
        )

    def on_state_change(
        self,
        resource: Resource,
        old_state: ResourceState,
        new_state: ResourceState,
        timestamp: datetime,
    ) -> None:
        """Handle a resource state change event.

        Records the state change with cost delta to the JSONL output.

        Args:
            resource: The resource that changed state.
            old_state: The previous state of the resource.
            new_state: The new state of the resource.
            timestamp: The simulation time when the change occurred.
        """
        self._ensure_file_for_date(timestamp)

        cost_delta = self._billed_cost_delta(resource)

        record: dict[str, object] = {
            "timestamp": timestamp.isoformat(),
            "event_type": "state_change",
            "resource_id": resource.id,
            "resource_type": resource.resource_type,
            "previous_state": old_state.value,
            "new_state": new_state.value,
            "cost_delta": cost_delta,
            "cause": "scripted_event",
        }

        # Add instance_type for EC2 resources
        if isinstance(resource, EC2Resource):
            record["instance_type"] = resource.instance_type

        # Add lb_type for ELB resources
        if isinstance(resource, ELBResource):
            record["lb_type"] = resource.lb_type
            record["scheme"] = resource.scheme

        # Add volume_type for EBS resources
        if isinstance(resource, EBSResource):
            record["volume_type"] = resource.volume_type
            record["size_gb"] = resource.size_gb

        # Add Lambda-specific fields
        if isinstance(resource, LambdaResource):
            record["function_name"] = resource.function_name
            record["runtime"] = resource.runtime
            record["memory_mb"] = resource.memory_mb

        # Add DynamoDB-specific fields
        if isinstance(resource, DynamoDBResource):
            record["table_name"] = resource.table_name
            record["billing_mode"] = resource.billing_mode.value
            record["read_capacity_units"] = resource.read_capacity_units
            record["write_capacity_units"] = resource.write_capacity_units

        # Add RDS-specific fields
        if isinstance(resource, RDSResource):
            record["db_instance_identifier"] = resource.db_instance_identifier
            record["db_instance_class"] = resource.db_instance_class
            record["engine"] = resource.engine
            record["multi_az"] = resource.multi_az

        self._write_record(record)
        self.changes_this_hour += 1

    def on_hour_boundary(
        self,
        hour: int,
        timestamp: datetime,
    ) -> None:
        """Handle an hour boundary event.

        Records an hourly checkpoint with aggregate cost metrics.

        Args:
            hour: The hour of day (0-23) that just completed.
            timestamp: The simulation time at the hour boundary.
        """
        self._ensure_file_for_date(timestamp)

        total_expected_cost = self._calculate_total_expected_cost()
        cost_delta_from_previous = total_expected_cost - self.previous_hour_cost
        active_resources = len(self.world_state.get_active_resources())

        record: dict[str, object] = {
            "timestamp": timestamp.isoformat(),
            "event_type": "hourly_checkpoint",
            "hour": hour,
            "active_resources": active_resources,
            "total_expected_cost": total_expected_cost,
            "cost_delta_from_previous_hour": cost_delta_from_previous,
            "changes_this_hour": self.changes_this_hour,
        }

        self._write_record(record)

        # Update tracking for next hour
        self.previous_hour_cost = total_expected_cost
        self.changes_this_hour = 0

    def on_tag_change(
        self,
        resource: Resource,
        old_tags: dict[str, str],
        new_tags: dict[str, str],
        timestamp: datetime,
    ) -> None:
        """Handle a resource tag change event.

        Records the tag change for cost attribution tracking purposes.

        Args:
            resource: The resource whose tags changed.
            old_tags: The previous tags of the resource.
            new_tags: The new tags of the resource.
            timestamp: The simulation time when the change occurred.
        """
        self._ensure_file_for_date(timestamp)

        # Calculate tag changes
        added_tags: dict[str, str] = {}
        modified_tags: dict[str, str] = {}
        removed_tags: list[str] = []

        for key, value in new_tags.items():
            if key not in old_tags:
                added_tags[key] = value
            elif old_tags[key] != value:
                modified_tags[key] = value

        for key in old_tags:
            if key not in new_tags:
                removed_tags.append(key)

        record: dict[str, object] = {
            "timestamp": timestamp.isoformat(),
            "event_type": "tag_change",
            "resource_id": resource.id,
            "resource_type": resource.resource_type,
            "added_tags": added_tags,
            "modified_tags": modified_tags,
            "removed_tags": removed_tags,
            "cost_delta": 0.0,  # Tag changes don't affect cost directly
            "cause": "scripted_event",
        }

        # Add instance_type for EC2 resources
        if isinstance(resource, EC2Resource):
            record["instance_type"] = resource.instance_type

        self._write_record(record)
        self.changes_this_hour += 1

    def set_anomaly_definitions(self, anomalies: Sequence[object]) -> None:
        """Set anomaly definitions for metadata output.

        Call this after loading a scenario that contains anomaly definitions.
        The metadata will be written to ground_truth/anomalies.json during
        finalize().

        Args:
            anomalies: List of AnomalyDefinition instances.
        """
        self._anomaly_definitions = anomalies

    def write_anomaly_metadata(self, anomalies: Sequence[object]) -> None:
        """Write anomaly definitions to ground_truth/anomalies.json.

        This metadata is used by the agent evaluation harness to
        score detection accuracy.

        Args:
            anomalies: List of AnomalyDefinition instances with name, day,
                hour, description, severity, and optional expected_detection.
        """
        anomalies_path = self.output_dir / "ground_truth" / "anomalies.json"
        anomalies_path.parent.mkdir(parents=True, exist_ok=True)

        metadata = []
        for anomaly in anomalies:
            entry: dict[str, object] = {
                "name": getattr(anomaly, "name", ""),
                "day": getattr(anomaly, "day", 0),
                "hour": getattr(anomaly, "hour", 0),
                "sim_hour": (getattr(anomaly, "day", 0) * 24) + getattr(anomaly, "hour", 0),
                "description": getattr(anomaly, "description", ""),
                "severity": getattr(anomaly, "severity", ""),
            }
            expected = getattr(anomaly, "expected_detection", None)
            if expected is not None:
                entry["expected_detection"] = {
                    "cost_delta_per_hour": expected.cost_delta_per_hour,
                    "explanation": expected.explanation,
                    "affected_service": expected.affected_service,
                    "affected_team": expected.affected_team,
                }
            metadata.append(entry)

        anomalies_path.write_text(json.dumps(metadata, indent=2))

    def finalize(self) -> None:
        """Finalize and flush all output data.

        Writes anomaly metadata if anomaly definitions were set, then
        closes the currently open output file.
        Thread-safe: writes are serialized by a lock.
        """
        if self._anomaly_definitions:
            self.write_anomaly_metadata(self._anomaly_definitions)

        with self._file_lock:
            if self.current_file is not None:
                self.current_file.close()
                self.current_file = None
                self.current_file_date = None
