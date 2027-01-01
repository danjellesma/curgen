"""Billing interval representations and ledger for vectorized CUR 2.0 generation.

This module defines:
1. `extract_billing_key(resource: Resource) -> tuple[Any, ...]`: Extracts the full
   tuple of price-determining attributes per service.
2. `is_billable(resource: Resource | None = None, key: tuple[Any, ...] | None = None) -> bool`:
   Evaluates whether a resource / key is in a billable state per Section 4.
3. `BillingInterval`: Dataclass representing a closed billing interval.
4. `ActiveInterval`: Dataclass representing an active (open) billing interval.
5. `IntervalLedger` (alias `BillingIntervalLedger`): Ledger tracking billing intervals
   driven by resource state and configuration changes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, get_args

from curgen.lifetimes import lifetime_id, split_lifetime_id
from curgen.models import (
    APIGatewayResource,
    APIGatewayState,
    AthenaCapacityReservationResource,
    AthenaCapacityReservationState,
    AthenaWorkgroupResource,
    AthenaWorkgroupState,
    AuroraClusterResource,
    AuroraClusterState,
    AuroraInstanceResource,
    AuroraInstanceState,
    BedrockResource,
    BedrockState,
    CapacityReservationResource,
    CloudFrontDistributionResource,
    CloudFrontState,
    CloudWatchAlarmResource,
    CloudWatchDashboardResource,
    CloudWatchLogsResource,
    CloudWatchLogsState,
    CloudWatchMetricGroupResource,
    CloudWatchState,
    DataTransferResource,
    DynamoDBResource,
    DynamoDBTableClass,
    EBSResource,
    EBSSnapshotResource,
    EBSSnapshotTier,
    EBSState,
    EBSVolumeType,
    EC2Resource,
    ECSClusterResource,
    ECSClusterState,
    ECSServiceResource,
    ECSServiceState,
    ECSTaskResource,
    ECSTaskState,
    EKSClusterResource,
    EKSClusterState,
    EKSNodeGroupResource,
    EKSNodeGroupState,
    ElastiCacheResource,
    ElastiCacheState,
    ELBResource,
    GlueCatalogResource,
    GlueCatalogState,
    GlueCrawlerResource,
    GlueCrawlerState,
    GlueJobResource,
    GlueJobState,
    KMSKeyResource,
    KMSKeyState,
    LambdaResource,
    LambdaState,
    NATGatewayResource,
    NATGatewayState,
    OpenSearchResource,
    OpenSearchState,
    PublicIPv4AddressResource,
    RDSResource,
    RDSState,
    RedshiftResource,
    RedshiftState,
    Resource,
    ResourceState,
    S3BucketResource,
    S3BucketState,
    S3StorageClass,
    SageMakerResource,
    SageMakerState,
    SecretsManagerResource,
    SecretsManagerState,
    SNSTopicResource,
    SNSTopicState,
    SQSQueueResource,
    SQSQueueState,
    TransitGatewayAttachmentResource,
    TransitGatewayResource,
    VPCEndpointResource,
    VPCResourceState,
)
from curgen.s3_storage import usage_key_slots
from curgen.service_names import UNIDENTIFIED_RESOURCE_TYPES
from curgen.timestamps import as_utc

if TYPE_CHECKING:
    from curgen.tagging import TaggingProjector
    from curgen.usage_tiers import TierMix


def extract_billing_key(resource: Resource) -> tuple[Any, ...]:
    """Extract the price-determining billing key tuple for a resource.

    The key representation captures every price-determining input:
    - Universal prefix: (state, account_id, region, ...) or (state, sub_state, account_id, region, ...)
    - Plus per-service priced attributes.
    """
    if isinstance(resource, LambdaResource):
        # Checked first: Lambda is by far the most common resource and this
        # function runs once per demand-driven interval split.
        return (
            resource.state,
            resource.lambda_state,
            resource.account_id,
            resource.region,
            resource.memory_mb,
            resource.invocations_per_hour,
            resource.avg_duration_ms,
        )

    if isinstance(resource, DataTransferResource):
        return (
            resource.state,
            resource.account_id,
            resource.region,
            resource.gb_per_hour,
            resource.from_zone,
            resource.to_zone,
            resource.from_region_code,
            resource.to_region_code,
        )

    if isinstance(resource, EC2Resource):
        if resource.purchase_option == "spot":
            # Spot keys append the purchase option and the day's rate
            # multiplier, so a daily price change splits the interval exactly
            # like a demand re-pricing. On-demand keys keep their six slots.
            return (
                resource.state,
                resource.account_id,
                resource.region,
                resource.instance_type,
                resource.operating_system,
                resource.tenancy,
                "spot",
                str(resource.spot_price_multiplier),
            )
        ec2_key = (
            resource.state,
            resource.account_id,
            resource.region,
            resource.instance_type,
            resource.operating_system,
            resource.tenancy,
        )
        # The reservation an instance runs in does not change its price, but its rows
        # name it, so entering or leaving one splits the interval.
        if resource.capacity_reservation_arn is not None:
            return (*ec2_key, resource.capacity_reservation_arn)
        return ec2_key

    if isinstance(resource, CapacityReservationResource):
        return (
            resource.state,
            resource.account_id,
            resource.region,
            resource.instance_type,
            resource.operating_system,
            resource.tenancy,
            resource.instance_count,
            resource.used_count,
        )

    if isinstance(resource, EBSResource):
        return (
            resource.state,
            resource.account_id,
            resource.region,
            resource.volume_type,
            resource.size_gb,
            resource.iops,
            resource.throughput,
        )

    if isinstance(resource, EBSSnapshotResource):
        return (
            resource.state,
            resource.storage_tier,
            resource.account_id,
            resource.region,
            resource.standard_tier_gb,
            resource.archive_tier_gb,
            resource.pending_retrieval_gb,
            resource.pending_early_delete_gb_hours,
        )

    if isinstance(resource, S3BucketResource):
        storage_class_val = (
            resource.storage_class.value
            if hasattr(resource.storage_class, "value")
            else str(resource.storage_class)
        )
        s3_key: tuple[Any, ...] = (
            resource.state,
            resource.account_id,
            resource.region,
            storage_class_val,
            resource.storage_bytes,
        )
        return (*s3_key, *usage_key_slots(resource))

    if isinstance(resource, DynamoDBResource):
        billing_mode_val = (
            resource.billing_mode.value
            if hasattr(resource.billing_mode, "value")
            else str(resource.billing_mode)
        )
        dynamodb_key = (
            resource.state,
            resource.account_id,
            resource.region,
            billing_mode_val,
            resource.read_capacity_units,
            resource.write_capacity_units,
            resource.storage_gb,
        )
        # Standard-IA tables have their own rates and reserved capacity does not
        # cover them, so any class but Standard is part of the key. Standard
        # tables keep the seven-slot key.
        if resource.table_class is not DynamoDBTableClass.STANDARD:
            return (*dynamodb_key, resource.table_class.value)
        return dynamodb_key

    if isinstance(resource, RDSResource):
        return (
            resource.state,
            resource.rds_state,
            resource.account_id,
            resource.region,
            resource.engine,
            resource.db_instance_class,
            resource.allocated_storage,
            resource.storage_type,
            resource.iops,
            resource.multi_az,
            resource.engine_version,
            resource.extended_support,
            resource.extended_support_tier,
        )

    if isinstance(resource, AuroraClusterResource):
        return (
            resource.state,
            resource.aurora_state,
            resource.account_id,
            resource.region,
            resource.engine,
            resource.storage_type,
            resource.storage_gb,
            resource.monthly_io_requests,
            resource.backup_storage_gb,
        )

    if isinstance(resource, AuroraInstanceResource):
        return (
            resource.state,
            resource.aurora_state,
            resource.account_id,
            resource.region,
            resource.engine,
            resource.db_instance_class,
            resource.storage_type,
            resource.average_acu,
        )

    if isinstance(resource, EKSNodeGroupResource):
        return (
            resource.state,
            resource.nodegroup_state,
            resource.account_id,
            resource.region,
            tuple(resource.instance_types),
            resource.desired_size,
        )

    if isinstance(resource, EKSClusterResource):
        return (
            resource.state,
            resource.eks_state,
            resource.account_id,
            resource.region,
            resource.extended_support,
        )

    if isinstance(resource, ECSServiceResource):
        launch_type_val = (
            resource.launch_type.value
            if hasattr(resource.launch_type, "value")
            else str(resource.launch_type)
        )
        cpu = getattr(resource, "cpu", None)
        if cpu is None:
            cpu = resource.tags.get("_cpu", "256")
        memory = getattr(resource, "memory", None)
        if memory is None:
            memory = resource.tags.get("_memory", "512")
        return (
            resource.state,
            resource.ecs_service_state,
            resource.account_id,
            resource.region,
            launch_type_val,
            resource.running_count,
            cpu,
            memory,
        )

    if isinstance(resource, ECSTaskResource):
        launch_type_val = (
            resource.launch_type.value
            if hasattr(resource.launch_type, "value")
            else str(resource.launch_type)
        )
        return (
            resource.state,
            resource.ecs_task_state,
            resource.account_id,
            resource.region,
            launch_type_val,
            resource.cpu,
            resource.memory,
        )

    if isinstance(resource, ECSClusterResource):
        return (
            resource.state,
            resource.ecs_state,
            resource.account_id,
            resource.region,
        )

    if isinstance(resource, ElastiCacheResource):
        return (
            resource.state,
            resource.elasticache_state,
            resource.account_id,
            resource.region,
            resource.engine,
            resource.node_type,
            resource.num_cache_nodes,
        )

    if isinstance(resource, OpenSearchResource):
        return (
            resource.state,
            resource.opensearch_state,
            resource.account_id,
            resource.region,
            resource.instance_type,
            resource.instance_count,
            resource.ebs_volume_size,
            resource.ebs_volume_type,
            resource.dedicated_master_enabled,
            resource.dedicated_master_type,
            resource.dedicated_master_count,
        )

    if isinstance(resource, RedshiftResource):
        return (
            resource.state,
            resource.redshift_state,
            resource.account_id,
            resource.region,
            resource.node_type,
            resource.number_of_nodes,
        )

    if isinstance(resource, ELBResource):
        return (
            resource.state,
            resource.account_id,
            resource.region,
            resource.lb_type,
            resource.lcu_hours,
        )

    if isinstance(resource, SQSQueueResource):
        return (
            resource.state,
            resource.sqs_state,
            resource.account_id,
            resource.region,
            resource.fifo_queue,
            resource.monthly_requests,
        )

    if isinstance(resource, SNSTopicResource):
        return (
            resource.state,
            resource.sns_state,
            resource.account_id,
            resource.region,
            resource.fifo_topic,
            resource.monthly_notifications,
        )

    if isinstance(resource, NATGatewayResource):
        return (
            resource.state,
            resource.nat_state,
            resource.account_id,
            resource.region,
            resource.data_processed_gb,
        )

    if isinstance(resource, PublicIPv4AddressResource):
        return (
            resource.state,
            resource.vpc_state,
            resource.account_id,
            resource.region,
            resource.address_status,
        )

    if isinstance(resource, VPCEndpointResource):
        return (
            resource.state,
            resource.vpc_state,
            resource.account_id,
            resource.region,
            resource.availability_zone_count,
            resource.gb_per_hour,
        )

    if isinstance(resource, TransitGatewayResource):
        return (resource.state, resource.vpc_state, resource.account_id, resource.region)

    if isinstance(resource, TransitGatewayAttachmentResource):
        return (
            resource.state,
            resource.vpc_state,
            resource.account_id,
            resource.region,
            resource.gb_per_hour,
        )

    if isinstance(resource, CloudWatchLogsResource):
        return (
            resource.state,
            resource.logs_state,
            resource.account_id,
            resource.region,
            resource.stored_bytes,
            resource.ingested_bytes_per_month,
        )

    if isinstance(resource, CloudWatchMetricGroupResource):
        return (
            resource.state,
            resource.cloudwatch_state,
            resource.account_id,
            resource.region,
            resource.metric_count,
            resource.monthly_requests,
            resource.monthly_metrics_requested,
        )

    if isinstance(resource, CloudWatchAlarmResource):
        return (
            resource.state,
            resource.cloudwatch_state,
            resource.account_id,
            resource.region,
            resource.alarm_type,
            resource.metric_count,
        )

    if isinstance(resource, CloudWatchDashboardResource):
        return (
            resource.state,
            resource.cloudwatch_state,
            resource.account_id,
            resource.region,
            resource.metric_count,
        )

    if isinstance(resource, CloudFrontDistributionResource):
        return (
            resource.state,
            resource.cloudfront_state,
            resource.enabled,
            resource.account_id,
            resource.region,
            resource.monthly_requests,
            resource.data_transfer_gb,
        )

    if isinstance(resource, KMSKeyResource):
        kms_key = (
            resource.state,
            resource.kms_state,
            resource.account_id,
            resource.region,
            resource.key_spec,
            resource.monthly_requests,
        )
        # AWS managed keys bill no monthly fee, so only they carry a manager slot;
        # customer managed keys keep their existing six-slot key.
        if resource.key_manager == "AWS":
            return (*kms_key, "AWS")
        return kms_key

    if isinstance(resource, SecretsManagerResource):
        return (
            resource.state,
            resource.secrets_state,
            resource.account_id,
            resource.region,
            resource.monthly_api_calls,
        )

    if isinstance(resource, APIGatewayResource):
        return (
            resource.state,
            resource.api_state,
            resource.account_id,
            resource.region,
            resource.api_type,
            resource.monthly_requests,
        )

    if isinstance(resource, BedrockResource):
        return (
            resource.state,
            resource.bedrock_state,
            resource.account_id,
            resource.region,
            resource.provider,
            resource.model_id,
            resource.tier,
            resource.hourly_input_tokens,
            resource.hourly_output_tokens,
            resource.hourly_cache_read_tokens,
            resource.hourly_cache_write_tokens,
            # The caller sets no price, but a new one starts a new interval, so each
            # row names whoever was calling at the time.
            *(() if resource.iam_principal is None else (resource.iam_principal,)),
        )

    if isinstance(resource, SageMakerResource):
        return (
            resource.state,
            resource.sagemaker_state,
            resource.account_id,
            resource.region,
            resource.use,
            resource.instance_type,
            resource.instance_count,
        )

    if isinstance(resource, AthenaWorkgroupResource):
        return (
            resource.state,
            resource.workgroup_state,
            resource.account_id,
            resource.region,
            resource.monthly_tb_scanned,
        )

    if isinstance(resource, AthenaCapacityReservationResource):
        return (
            resource.state,
            resource.reservation_state,
            resource.account_id,
            resource.region,
            resource.dpus,
        )

    if isinstance(resource, GlueJobResource):
        return (
            resource.state,
            resource.job_state,
            resource.account_id,
            resource.region,
            resource.active_run_class,
            resource.billed_dpu_minutes,
        )

    if isinstance(resource, GlueCrawlerResource):
        return (
            resource.state,
            resource.crawler_state,
            resource.account_id,
            resource.region,
            resource.billed_dpu_minutes,
        )

    if isinstance(resource, GlueCatalogResource):
        return (
            resource.state,
            resource.catalog_state,
            resource.account_id,
            resource.region,
            resource.stored_objects,
            resource.monthly_requests,
        )

    # Fallback for unknown / generic resources
    return (resource.state, resource.account_id, resource.region)


_INTERNAL_TAG_PREFIX = "_"


def filter_customer_tags(tags: Mapping[str, str]) -> dict[str, str]:
    """Return tags excluding internal (underscore-prefixed) simulator plumbing.

    Underscore-prefixed keys (e.g. ``_cpu``, ``_memory``, ``_last_invocation_count``)
    are simulator sizing/tracking plumbing smuggled through ``resource.tags`` by
    several director code paths (ECS sizing, transient per-service update
    notifications). They are never customer allocation data: they must not
    reach the bill, and a change to one of them must not spuriously split a
    billing interval.

    Args:
        tags: The raw tag mapping to filter.

    Returns:
        A new dict containing only non-underscore-prefixed tags.
    """
    return {key: value for key, value in tags.items() if not key.startswith(_INTERNAL_TAG_PREFIX)}


def customer_tags_key(tags: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    """Build a hashable, deterministically-ordered customer-tags key.

    Used both as the ``tags`` field on :class:`BillingInterval` /
    :class:`ActiveInterval` and to decide whether a tag mutation should split
    the active interval. Sorted by key so the representation -- and therefore
    interval-splitting behavior -- is independent of tag insertion order.

    Args:
        tags: The raw tag mapping (may include internal keys).

    Returns:
        A tuple of ``(key, value)`` pairs, sorted by key, with internal
        (underscore-prefixed) keys excluded.
    """
    return tuple(sorted(filter_customer_tags(tags).items()))


# EBS volume type strings, used by is_billable()'s key-only dispatch to
# recognize an EBS-shaped key (whose key[1] is a plain account_id string,
# indistinguishable by shape alone from DynamoDB's equally 7-long key) so it
# can refuse to guess rather than silently answering True. Derived from the
# Literal in models.py rather than duplicated so the two can't drift apart.
_EBS_VOLUME_TYPES: frozenset[str] = frozenset(get_args(EBSVolumeType))
_ELB_LB_TYPES: frozenset[str] = frozenset({"application", "network", "gateway"})
_S3_STORAGE_CLASSES: frozenset[str] = frozenset(item.value for item in S3StorageClass)

#: SageMaker states that bill instance hours. Starting up, stopping and being stopped do not.
_SAGEMAKER_BILLABLE_STATES: frozenset[SageMakerState] = frozenset(
    {SageMakerState.IN_SERVICE, SageMakerState.UPDATING, SageMakerState.IN_PROGRESS}
)

#: RDS sub-states whose provisioned storage and IOPS (and any backup storage)
#: still bill. Instance hours and RDS Extended Support bill only in AVAILABLE,
#: so a stopped instance keeps paying for storage until it is deleted.
_RDS_BILLABLE_SUBSTATES: frozenset[str] = frozenset(
    state.value
    for state in (
        RDSState.AVAILABLE,
        RDSState.STOPPING,
        RDSState.STOPPED,
        RDSState.STARTING,
    )
)
_RDS_ALL_STATE_VALUES: frozenset[str] = frozenset(state.value for state in RDSState)
#: Base ``ResourceState`` values that mean the RDS instance is gone or not yet
#: alive, so even a billable ``rds_state`` must not bill. STOPPED/ACTIVE/PENDING
#: remain billable because a real stop/start cycle moves the base state through
#: them while provisioned storage continues to bill.
_RDS_NON_BILLABLE_BASE_STATES: frozenset[str] = frozenset(
    {
        ResourceState.TERMINATED.value.lower(),
        ResourceState.DELETING.value.lower(),
        ResourceState.CREATING.value.lower(),
        ResourceState.FAILED.value.lower(),
    }
)


def _rds_state_value(rds_state: RDSState | str) -> str:
    """Normalize an RDS state enum or its CUR string spelling to the lower value."""
    if isinstance(rds_state, RDSState):
        return rds_state.value
    return str(rds_state).lower()


def rds_instance_hours_billable(rds_state: RDSState | str) -> bool:
    """Return whether RDS instance hours (and Extended Support) bill in this sub-state.

    AWS stops billing the DB instance hour while an instance is stopping,
    stopped or starting, but keeps charging for provisioned storage and
    provisioned IOPS until deletion. Extended Support is a per-vCPU-hour
    surcharge that follows instance hours, so it is dropped by the same rule.

    Args:
        rds_state: An :class:`RDSState` or its string value (case-insensitive).

    Returns:
        ``True`` only for ``AVAILABLE``.
    """
    return _rds_state_value(rds_state) == RDSState.AVAILABLE.value


def _rds_billable(rds_state: RDSState | str, base_state: ResourceState | str) -> bool:
    """Return whether an RDS resource/key bills any component at all."""
    if _rds_state_value(rds_state) not in _RDS_BILLABLE_SUBSTATES:
        return False
    base_value = base_state.value if isinstance(base_state, ResourceState) else str(base_state)
    return base_value.lower() not in _RDS_NON_BILLABLE_BASE_STATES


def _is_rds_key(key: tuple[Any, ...]) -> bool:
    """Recognize an RDS billing key without misrouting other services' keys.

    Extracted keys always carry :class:`RDSState` at slot 1. A hand-built key
    may spell the state as a string; RDS keys are 13 slots long, which no
    other service's key is, so a length check disambiguates safely.

    Args:
        key: A billing key tuple.

    Returns:
        ``True`` if ``key`` is an RDS-shaped key.
    """
    if len(key) < 2:
        return False
    substate = key[1]
    if isinstance(substate, RDSState):
        return True
    return (
        len(key) == 13 and isinstance(substate, str) and substate.lower() in _RDS_ALL_STATE_VALUES
    )


#: Aurora cluster states in which the shared volume bills. A stopped cluster keeps paying
#: for storage and backup until it is deleted.
_AURORA_CLUSTER_BILLABLE_STATES: frozenset[AuroraClusterState] = frozenset(
    {
        AuroraClusterState.AVAILABLE,
        AuroraClusterState.STOPPING,
        AuroraClusterState.STOPPED,
        AuroraClusterState.STARTING,
    }
)


def _aurora_billable(
    aurora_state: AuroraClusterState | AuroraInstanceState, base_state: ResourceState | str
) -> bool:
    """Return whether an Aurora cluster or instance bills anything in these states."""
    base_value = base_state.value if isinstance(base_state, ResourceState) else str(base_state)
    if base_value.lower() in _RDS_NON_BILLABLE_BASE_STATES:
        return False
    if isinstance(aurora_state, AuroraClusterState):
        return aurora_state in _AURORA_CLUSTER_BILLABLE_STATES
    return aurora_state is AuroraInstanceState.AVAILABLE


def capacity_reservation_arn(interval: BillingInterval) -> str | None:
    """Return the capacity reservation an interval belongs to, or ``None``.

    That is the reservation an EC2 instance ran in, or the reservation itself.
    """
    if interval.resource_type == "capacity_reservation":
        return interval.resource_id
    if interval.resource_type == "ec2" and len(interval.key) == 7:
        return str(interval.key[6])
    return None


def is_billable(
    resource: Resource | None = None,
    key: tuple[Any, ...] | None = None,
) -> bool:
    """Determine whether a resource or interval key represents a billable state.

    Conditions:
    - Data transfer: ResourceState.ACTIVE and gb_per_hour > 0
    - EC2: ResourceState.RUNNING
    - EBS: ResourceState.RUNNING and ebs_state in (AVAILABLE, IN_USE)
    - S3: ResourceState.ACTIVE and s3_state == ACTIVE
    - DynamoDB: ResourceState.ACTIVE or UPDATING
    - RDS: rds_state in (AVAILABLE, STOPPING, STOPPED, STARTING) and base
      state not dead/deleting/creating (TERMINATED, DELETING, CREATING, FAILED).
      A stopped instance still bills provisioned storage and IOPS; instance
      hours and Extended Support bill only while rds_state == AVAILABLE
      (see :func:`rds_instance_hours_billable`)
    - Aurora cluster: aurora_state in (AVAILABLE, STOPPING, STOPPED, STARTING); I/O
      bills only while AVAILABLE
    - Aurora instance: aurora_state == AVAILABLE
    - EBS snapshot: it stores data, or a one-time archive charge is due, even once deleted
    - EKS NodeGroup: ResourceState.ACTIVE and nodegroup_state in (ACTIVE, UPDATING)
    - EKS Cluster: ResourceState.ACTIVE and eks_state == ACTIVE
    - ECS Service: ResourceState.ACTIVE and ecs_service_state == ACTIVE and running_count > 0
    - ECS Task: ResourceState.RUNNING and ecs_task_state == RUNNING
    - ECS Cluster: False (free control plane)
    - ElastiCache: ResourceState.ACTIVE and elasticache_state in (AVAILABLE, MODIFYING)
    - OpenSearch: ResourceState.ACTIVE and opensearch_state in (ACTIVE, PROCESSING)
    - Redshift: ResourceState.ACTIVE and redshift_state == AVAILABLE
    - Lambda: ResourceState.ACTIVE and lambda_state == ACTIVE
    - ELB: ResourceState.ACTIVE
    - SQS: ResourceState.ACTIVE and sqs_state == ACTIVE
    - SNS: ResourceState.ACTIVE and sns_state == ACTIVE
    - NAT Gateway: ResourceState.ACTIVE and nat_state == AVAILABLE
    - Amazon VPC: ResourceState.ACTIVE and vpc_state == AVAILABLE (a Transit Gateway never bills)
    - CloudWatch Logs: ResourceState.ACTIVE and logs_state == ACTIVE
    - CloudWatch metrics, alarms, dashboards: ResourceState.ACTIVE and cloudwatch_state == ACTIVE
    - CloudFront: ResourceState.ACTIVE and cloudfront_state == DEPLOYED and enabled == True
    - KMS: ResourceState.ACTIVE and kms_state == ENABLED
    - Secrets Manager: ResourceState.ACTIVE and secrets_state == ACTIVE
    - API Gateway: ResourceState.ACTIVE and api_state in (ACTIVE, UPDATING)
    - SageMaker: ResourceState.ACTIVE or UPDATING and sagemaker_state in (IN_SERVICE,
      UPDATING) for endpoints and notebook instances, or IN_PROGRESS for jobs
    - Athena workgroup: ResourceState.ACTIVE and workgroup_state == ACTIVE
    - Athena capacity reservation: ResourceState.ACTIVE and reservation_state == ACTIVE
    - Glue job or crawler: ResourceState.ACTIVE, its sub-state ACTIVE and a run in progress
    - Glue Data Catalog: ResourceState.ACTIVE and catalog_state == ACTIVE

    An in-place update keeps billing. AWS bills provisioned
    DynamoDB capacity, node-group instances, cache nodes, search domains and API
    stages throughout a modification. Treating the 2-60 s update window as free
    cost a whole billed hour in CUR per update (updates fire on the hour, and
    CUR bills an hour by the state at that tick) and a spurious dip in ground
    truth.

    The ``key=`` call form answers the same question from an
    ``extract_billing_key()`` tuple instead of a live resource, by
    recognizing each service's sub-state Enum at ``key[1]`` (see the
    dispatch below). Two services' billing keys do not carry the sub-state
    their billability rule needs -- EBS (``ebs_state``) and S3
    (``s3_state``) -- because it is not itself a price-determining
    attribute; for those, ``key=`` raises ``ValueError`` rather than
    guessing. Call ``is_billable(resource=...)`` for EBS/S3.
    """
    if resource is not None:
        if isinstance(resource, DataTransferResource):
            return resource.state in (ResourceState.ACTIVE, "active") and resource.gb_per_hour > 0

        if isinstance(resource, EC2Resource):
            return resource.state in (ResourceState.RUNNING, "running")

        if isinstance(resource, EBSResource):
            return resource.state in (
                ResourceState.RUNNING,
                "running",
            ) and resource.ebs_state in (
                EBSState.AVAILABLE,
                EBSState.IN_USE,
                "available",
                "in-use",
            )

        if isinstance(resource, EBSSnapshotResource):
            return any(extract_billing_key(resource)[4:])

        if isinstance(resource, S3BucketResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.s3_state in (S3BucketState.ACTIVE, "active")

        if isinstance(resource, DynamoDBResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
                ResourceState.UPDATING,
                "UPDATING",
            )

        if isinstance(resource, RDSResource):
            return _rds_billable(resource.rds_state, resource.state)

        if isinstance(resource, AuroraClusterResource | AuroraInstanceResource):
            return _aurora_billable(resource.aurora_state, resource.state)

        if isinstance(resource, EKSNodeGroupResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.nodegroup_state in (
                EKSNodeGroupState.ACTIVE,
                "ACTIVE",
                EKSNodeGroupState.UPDATING,
                "UPDATING",
            )

        if isinstance(resource, EKSClusterResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.eks_state in (EKSClusterState.ACTIVE, "ACTIVE")

        if isinstance(resource, ECSServiceResource):
            return (
                resource.state in (ResourceState.ACTIVE, "active")
                and resource.ecs_service_state in (ECSServiceState.ACTIVE, "ACTIVE")
                and resource.running_count > 0
            )

        if isinstance(resource, ECSTaskResource):
            return resource.state in (
                ResourceState.RUNNING,
                "running",
            ) and resource.ecs_task_state in (ECSTaskState.RUNNING, "RUNNING")

        if isinstance(resource, ECSClusterResource):
            return False

        if isinstance(resource, ElastiCacheResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.elasticache_state in (
                ElastiCacheState.AVAILABLE,
                "available",
                ElastiCacheState.MODIFYING,
                "modifying",
            )

        if isinstance(resource, OpenSearchResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.opensearch_state in (
                OpenSearchState.ACTIVE,
                "ACTIVE",
                OpenSearchState.PROCESSING,
                "PROCESSING",
            )

        if isinstance(resource, RedshiftResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.redshift_state in (
                RedshiftState.AVAILABLE,
                "available",
            )

        if isinstance(resource, LambdaResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.lambda_state in (LambdaState.ACTIVE, "Active")

        if isinstance(resource, ELBResource):
            return resource.state in (ResourceState.ACTIVE, "active")

        if isinstance(resource, SQSQueueResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.sqs_state in (SQSQueueState.ACTIVE, "active")

        if isinstance(resource, SNSTopicResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.sns_state in (SNSTopicState.ACTIVE, "active")

        if isinstance(resource, NATGatewayResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.nat_state in (NATGatewayState.AVAILABLE, "available")

        if isinstance(resource, TransitGatewayResource):
            return False

        if isinstance(
            resource,
            (PublicIPv4AddressResource, VPCEndpointResource, TransitGatewayAttachmentResource),
        ):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.vpc_state in (VPCResourceState.AVAILABLE, "available")

        if isinstance(resource, CloudWatchLogsResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.logs_state in (CloudWatchLogsState.ACTIVE, "active")

        if isinstance(
            resource,
            CloudWatchMetricGroupResource | CloudWatchAlarmResource | CloudWatchDashboardResource,
        ):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.cloudwatch_state in (CloudWatchState.ACTIVE, "active")

        if isinstance(resource, CloudFrontDistributionResource):
            return (
                resource.state in (ResourceState.ACTIVE, "active")
                and resource.cloudfront_state in (CloudFrontState.DEPLOYED, "Deployed")
                and bool(resource.enabled)
            )

        if isinstance(resource, KMSKeyResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.kms_state in (KMSKeyState.ENABLED, "Enabled")

        if isinstance(resource, SecretsManagerResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.secrets_state in (SecretsManagerState.ACTIVE, "active")

        if isinstance(resource, APIGatewayResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.api_state in (
                APIGatewayState.ACTIVE,
                "ACTIVE",
                APIGatewayState.UPDATING,
                "UPDATING",
            )

        if isinstance(resource, BedrockResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.bedrock_state in (
                BedrockState.ACTIVE,
                "active",
            )

        if isinstance(resource, SageMakerResource):
            return (
                resource.state in (ResourceState.ACTIVE, ResourceState.UPDATING)
                and resource.sagemaker_state in _SAGEMAKER_BILLABLE_STATES
            )

        if isinstance(resource, AthenaWorkgroupResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.workgroup_state in (AthenaWorkgroupState.ACTIVE, "active")

        if isinstance(resource, AthenaCapacityReservationResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.reservation_state in (AthenaCapacityReservationState.ACTIVE, "active")

        if isinstance(resource, GlueJobResource):
            return (
                resource.state in (ResourceState.ACTIVE, "active")
                and resource.job_state in (GlueJobState.ACTIVE, "active")
                and resource.billed_dpu_minutes > 0
            )

        if isinstance(resource, GlueCrawlerResource):
            return (
                resource.state in (ResourceState.ACTIVE, "active")
                and resource.crawler_state in (GlueCrawlerState.ACTIVE, "active")
                and resource.billed_dpu_minutes > 0
            )

        if isinstance(resource, GlueCatalogResource):
            return resource.state in (
                ResourceState.ACTIVE,
                "active",
            ) and resource.catalog_state in (GlueCatalogState.ACTIVE, "active")

        # Fallback
        return resource.state in (
            ResourceState.ACTIVE,
            "active",
            ResourceState.RUNNING,
            "running",
        )

    if key is not None and len(key) > 0:
        state = key[0]
        substate = key[1] if len(key) > 1 else None

        # RDS: (state, rds_state, account_id, region, engine, db_instance_class,
        #       allocated_storage, storage_type, iops, multi_az, engine_version,
        #       extended_support, extended_support_tier)
        # Dispatch RDS before the universal top-level state gate: a stopping or
        # starting instance leaves the base state ACTIVE, but a stopped or
        # starting one moves it to STOPPED/PENDING while provisioned storage
        # and IOPS keep billing.
        if _is_rds_key(key):
            return _rds_billable(key[1], state)

        # Aurora cluster: (state, aurora_state, account_id, region, engine, storage_type,
        #                  storage_gb, monthly_io_requests, backup_storage_gb)
        # Aurora instance: (state, aurora_state, account_id, region, engine,
        #                   db_instance_class, storage_type, average_acu)
        # Before the gate for the same reason as RDS.
        if isinstance(substate, AuroraClusterState | AuroraInstanceState):
            return _aurora_billable(substate, state)

        # EBS snapshot: (state, storage_tier, account_id, region, standard_gb, archive_gb,
        #                retrieval_gb, early_delete_gb_hours)
        # Dispatch before the state gate: deleting a snapshot early bills a charge in the
        # hour it is deleted. The key already holds no storage for a deleted snapshot.
        if isinstance(substate, EBSSnapshotTier):
            return any(key[4:])

        # UPDATING is only ever a top-level state for DynamoDB and SageMaker
        # endpoints (an in-place update, which keeps billing); services
        # with a sub-state are decided by it below.
        if state not in (
            ResourceState.RUNNING,
            "running",
            ResourceState.ACTIVE,
            "active",
            ResourceState.UPDATING,
            "UPDATING",
        ):
            return False

        # Every service whose resource-based billability check gates on a
        # sub-state beyond the universal top-level `state` carries that
        # sub-state as key[1], and each service has its own distinct Enum
        # class -- so isinstance() disambiguates unambiguously regardless of
        # tuple length or shared string *values* (e.g. EKSClusterState.ACTIVE
        # and ECSClusterState.ACTIVE are both "ACTIVE"; SQSQueueState,
        # SNSTopicState and CloudWatchLogsState all share
        # {"creating", "active", "deleting", "deleted"}). Do NOT go back to
        # `key[1] in [s.value for s in X] + list(X)` membership / length
        # matching -- that is exactly the bug class this dispatch replaced
        # (it silently misrouted EKS Cluster keys into the ECS Cluster
        # branch, and its CloudWatch Logs length check was simply wrong).

        # CloudFront: (state, cloudfront_state, enabled, account_id, region, monthly_requests, data_transfer_gb)
        if isinstance(substate, CloudFrontState):
            enabled = key[2] if len(key) > 2 else False
            return substate == CloudFrontState.DEPLOYED and bool(enabled)

        # ECS Service: (state, ecs_service_state, account_id, region, launch_type, running_count, cpu, memory)
        if isinstance(substate, ECSServiceState):
            running_count = key[5] if len(key) > 5 else 0
            return (
                substate == ECSServiceState.ACTIVE
                and isinstance(running_count, int)
                and running_count > 0
            )

        # OpenSearch: (state, opensearch_state, ...)
        if isinstance(substate, OpenSearchState):
            return substate in (OpenSearchState.ACTIVE, OpenSearchState.PROCESSING)

        # ECS Task: (state, ecs_task_state, account_id, region, launch_type, cpu, memory)
        if isinstance(substate, ECSTaskState):
            return substate == ECSTaskState.RUNNING

        # ECS Cluster: (state, ecs_state, account_id, region) -- checked before EKS
        # Cluster because both are 4-tuples whose sub-state value can be the
        # literal string "ACTIVE"; isinstance() on the Enum class (not the
        # value) is what tells them apart.
        if isinstance(substate, ECSClusterState):
            return False

        # EKS Cluster: (state, eks_state, account_id, region, extended_support)
        if isinstance(substate, EKSClusterState):
            return substate == EKSClusterState.ACTIVE

        # EKS NodeGroup: (state, nodegroup_state, account_id, region, tuple(instance_types), desired_size)
        if isinstance(substate, EKSNodeGroupState):
            return substate in (EKSNodeGroupState.ACTIVE, EKSNodeGroupState.UPDATING)

        # ElastiCache: (state, elasticache_state, account_id, region, engine, node_type, num_cache_nodes)
        if isinstance(substate, ElastiCacheState):
            return substate in (ElastiCacheState.AVAILABLE, ElastiCacheState.MODIFYING)

        # Redshift: (state, redshift_state, account_id, region, node_type, number_of_nodes)
        if isinstance(substate, RedshiftState):
            return substate == RedshiftState.AVAILABLE

        # Lambda: (state, lambda_state, account_id, region, memory_mb, invocations_per_hour, avg_duration_ms)
        if isinstance(substate, LambdaState):
            return substate == LambdaState.ACTIVE

        # NAT Gateway: (state, nat_state, account_id, region, data_processed_gb)
        if isinstance(substate, NATGatewayState):
            return substate == NATGatewayState.AVAILABLE

        # Amazon VPC: (state, vpc_state, account_id, region, <priced attributes>). A Transit
        # Gateway has no priced attribute, so its key stops at the region and never bills.
        if isinstance(substate, VPCResourceState):
            return substate == VPCResourceState.AVAILABLE and len(key) > 4

        # CloudWatch Logs: (state, logs_state, account_id, region, stored_bytes, ingested_bytes_per_month)
        if isinstance(substate, CloudWatchLogsState):
            return substate == CloudWatchLogsState.ACTIVE

        # CloudWatch metrics, alarms and dashboards: (state, cloudwatch_state, account_id, region, ...)
        if isinstance(substate, CloudWatchState):
            return substate == CloudWatchState.ACTIVE

        # Secrets Manager: (state, secrets_state, account_id, region, monthly_api_calls)
        if isinstance(substate, SecretsManagerState):
            return substate == SecretsManagerState.ACTIVE

        # KMS: (state, kms_state, account_id, region, key_spec, monthly_requests[, "AWS"])
        if isinstance(substate, KMSKeyState):
            return substate == KMSKeyState.ENABLED

        # API Gateway: (state, api_state, account_id, region, api_type, monthly_requests)
        if isinstance(substate, APIGatewayState):
            return substate in (APIGatewayState.ACTIVE, APIGatewayState.UPDATING)

        # Bedrock: (state, bedrock_state, account_id, region, provider, model_id, tier, ...)
        if isinstance(substate, BedrockState):
            return substate == BedrockState.ACTIVE

        # SageMaker: (state, sagemaker_state, account_id, region, use, instance_type, instance_count)
        if isinstance(substate, SageMakerState):
            return substate in _SAGEMAKER_BILLABLE_STATES

        # Athena workgroup: (state, workgroup_state, account_id, region, monthly_tb_scanned)
        if isinstance(substate, AthenaWorkgroupState):
            return substate == AthenaWorkgroupState.ACTIVE

        # Athena capacity reservation: (state, reservation_state, account_id, region, dpus)
        if isinstance(substate, AthenaCapacityReservationState):
            return substate == AthenaCapacityReservationState.ACTIVE

        # Glue job: (state, job_state, account_id, region, run_class, dpu_minutes)
        if isinstance(substate, GlueJobState):
            return substate == GlueJobState.ACTIVE and len(key) > 5 and int(key[5]) > 0

        # Glue crawler: (state, crawler_state, account_id, region, dpu_minutes)
        if isinstance(substate, GlueCrawlerState):
            return substate == GlueCrawlerState.ACTIVE and len(key) > 4 and int(key[4]) > 0

        # Glue Data Catalog: (state, catalog_state, account_id, region, objects, requests)
        if isinstance(substate, GlueCatalogState):
            return substate == GlueCatalogState.ACTIVE

        # SQS: (state, sqs_state, account_id, region, fifo_queue, monthly_requests)
        if isinstance(substate, SQSQueueState):
            return substate == SQSQueueState.ACTIVE

        # SNS: (state, sns_state, account_id, region, fifo_topic, monthly_notifications)
        if isinstance(substate, SNSTopicState):
            return substate == SNSTopicState.ACTIVE

        # No recognized sub-state Enum at key[1]: this key belongs to either
        # a service with no sub-state gate at all -- EC2 (len 6, since
        # operating_system and tenancy were added), ELB (len 5, since
        # lcu_hours was added), DynamoDB (len 7 or 8), or the
        # generic fallback (len 3), all already fully answered by the
        # top-level state check above -- or to EBS / S3, whose
        # resource-based billability additionally requires ebs_state /
        # s3_state. extract_billing_key() does NOT include those sub-states
        # in the EBS / S3 key tuples (see their price-determining attributes
        # in extract_billing_key()), so
        # a key-only caller has no way to answer the EBS/S3 question
        # correctly. Silently returning True here was the original bug
        # (EBSResource(state=RUNNING, ebs_state=DELETED, ...) reported
        # billable via the key while is_billable(resource=...) correctly
        # said False) -- refuse instead of guessing.
        #
        # EBS key: (state, account_id, region, volume_type, size_gb, iops, throughput)
        if len(key) == 7 and isinstance(key[3], str) and key[3] in _EBS_VOLUME_TYPES:
            raise ValueError(
                "is_billable(key=...) cannot determine EBS billability: the billing "
                "key does not carry ebs_state (only ebs_state in (AVAILABLE, IN_USE) "
                "is billable; CREATING/DELETING/DELETED are not). Call "
                "is_billable(resource=...) with the EBSResource instead."
            )

        # ELB key: (state, account_id, region, lb_type, lcu_hours) -- also a
        # 5-tuple whose key[3] is a string, same shape as the S3 key below.
        # Disambiguate on key[3]'s value (lb_type vs. storage_class) rather
        # than length/type alone. ELB has no sub-state gate, so once the
        # top-level state check above has passed, it is billable.
        if len(key) == 5 and isinstance(key[3], str) and key[3] in _ELB_LB_TYPES:
            return True

        # S3 key: (state, account_id, region, storage_class, storage_bytes
        # [, data_transfer_gb[, retrieval_gb, retrieval_speed, access_tiers,
        # monitored_objects]]). Storage class in key[3] separates it from an
        # EC2 key, which is also six slots long. It still has no s3_state.
        if (
            len(key) in (5, 6, 10)
            and isinstance(substate, str)
            and isinstance(key[3], str)
            and key[3] in _S3_STORAGE_CLASSES
        ):
            raise ValueError(
                "is_billable(key=...) cannot determine S3 billability: the billing "
                "key does not carry s3_state (only s3_state == ACTIVE is billable). "
                "Call is_billable(resource=...) with the S3BucketResource instead."
            )

        return True

    return False


@dataclass(frozen=True, slots=True)
class BillingInterval:
    """Represents a closed billing interval for a resource.

    Attributes:
        resource_id: The resource's AWS ID. Bills show :attr:`billed_resource_id`.
        resource_type: AWS service type of the resource (e.g. 'ec2', 's3').
        account_id: AWS account ID owning the resource.
        region: AWS region where the resource is located.
        start_time: Interval start timestamp.
        end_time: Interval end timestamp.
        key: Price-determining input tuple.
        is_billable: Whether the resource was in a billable state during this interval.
        tags: Sorted customer-tag ``(key, value)`` pairs in force during this
            interval (see :func:`customer_tags_key`). Carried alongside
            ``key`` rather than folded into it -- tags do not affect price,
            only which cost-allocation bucket a CUR/FOCUS row lands in.
        availability_zone: The resource's scenario-pinned zone, or ``None`` when the
            zone is derived from the resource ID. Resolve it with
            :func:`curgen.zones.resolve_availability_zone`.
        lifetime: Which resource with this ``resource_id`` billed, counting from 1. Above 1
            only when a deleted resource's name was reused (see :mod:`curgen.lifetimes`).
        tier_mixes: The volume tiers the interval is billed at, for each tiered pool it uses
            that is past its first tier. The ledger never sets it: a tier depends on every
            resource's usage, so :func:`curgen.usage_tiers.apply_usage_tiers` adds it once
            the ledger is closed.
    """

    resource_id: str
    resource_type: str
    account_id: str
    region: str
    start_time: datetime
    end_time: datetime
    key: tuple[Any, ...]
    is_billable: bool
    tags: tuple[tuple[str, str], ...] = ()
    availability_zone: str | None = None
    lifetime: int = 1
    tier_mixes: tuple[tuple[str, TierMix], ...] = ()

    @property
    def world_id(self) -> str:
        """Return the ``Resource.id`` of the resource that billed, unique per lifetime."""
        return lifetime_id(self.resource_id, self.lifetime)

    @property
    def billed_resource_id(self) -> str:
        """Return the resource ID the bill shows, empty when AWS charges without naming one."""
        return "" if self.resource_type in UNIDENTIFIED_RESOURCE_TYPES else self.resource_id

    @property
    def duration_hours(self) -> float:
        """Return the interval duration in hours."""
        return (self.end_time - self.start_time).total_seconds() / 3600.0


#: Slot of the optional calling principal in a Bedrock billing key.
_BEDROCK_PRINCIPAL_SLOT = 11


def iam_principal(interval: BillingInterval) -> str | None:
    """Return the ARN of the principal that called Bedrock during an interval.

    Args:
        interval: Any closed billing interval.

    Returns:
        The ARN, or ``None`` for another service or a scenario that names no caller.
    """
    if interval.resource_type != "bedrock" or len(interval.key) <= _BEDROCK_PRINCIPAL_SLOT:
        return None
    return str(interval.key[_BEDROCK_PRINCIPAL_SLOT])


@dataclass(frozen=True, slots=True)
class ActiveInterval:
    """Represents an active (open) billing interval currently in progress.

    ``resource_id`` is the simulation's own ``Resource.id``; closing the interval converts
    it to the AWS ID and lifetime a :class:`BillingInterval` carries.

    ``tag_snapshot`` holds the sorted full canonical ``resource.tags`` mapping at
    the time the interval was opened when a tagging projector is configured, so
    future splits at activation boundaries project from immutable canonical tags.
    It is ``None`` when no projector is configured.
    """

    resource_id: str
    resource_type: str
    account_id: str
    region: str
    start_time: datetime
    key: tuple[Any, ...]
    is_billable: bool
    tags: tuple[tuple[str, str], ...] = ()
    availability_zone: str | None = None
    tag_snapshot: tuple[tuple[str, str], ...] | None = None

    @property
    def end_time(self) -> None:
        """Return None since the interval is active and open-ended."""
        return None

    @property
    def duration_hours(self) -> float:
        """Active intervals have no closed duration."""
        return 0.0

    def close(self, end_time: datetime) -> BillingInterval:
        """Close this interval at end_time and return the closed BillingInterval."""
        aws_id, lifetime = split_lifetime_id(self.resource_id)
        return BillingInterval(
            aws_id,
            self.resource_type,
            self.account_id,
            self.region,
            self.start_time,
            end_time,
            self.key,
            self.is_billable,
            self.tags,
            self.availability_zone,
            lifetime,
        )


class IntervalLedger:
    """Tracks active and closed billing intervals across resources in a simulation."""

    def __init__(self, tag_projector: TaggingProjector | None = None) -> None:
        self._active_intervals: dict[str, ActiveInterval] = {}
        self._closed_intervals: list[BillingInterval] = []
        self._one_time: dict[datetime, dict[str, BillingInterval]] = {}
        self._tag_projector = tag_projector

    @property
    def closed_intervals(self) -> list[BillingInterval]:
        """Return a copy of all closed intervals recorded so far."""
        return list(self._closed_intervals)

    @property
    def active_intervals(self) -> dict[str, ActiveInterval]:
        """Return dictionary of currently active intervals keyed by resource_id."""
        return self._active_intervals

    def record_one_time(self, resource: Resource, hour: datetime, key: tuple[Any, ...]) -> None:
        """Bill ``key`` for one hour, beside whatever else the resource bills.

        For a charge that happens once, such as deleting stored data early. It is billed
        whether or not the resource still is, and never splits the resource's own interval.
        A second call for the same resource and hour replaces the first.

        Args:
            resource: The resource the charge belongs to.
            hour: The start of the hour that bills it.
            key: The billing key the charge is priced from.
        """
        aws_id, lifetime = split_lifetime_id(resource.id)
        self._one_time.setdefault(as_utc(hour), {})[resource.id] = BillingInterval(
            resource_id=aws_id,
            resource_type=resource.resource_type,
            account_id=resource.account_id,
            region=resource.region,
            start_time=hour,
            end_time=hour + timedelta(hours=1),
            key=key,
            is_billable=True,
            tags=self._tags_at(resource, hour),
            availability_zone=resource.availability_zone,
            lifetime=lifetime,
        )

    def one_time_intervals(self, hour: datetime) -> dict[str, BillingInterval]:
        """Return the one-time charges of the hour starting at ``hour``, by ``Resource.id``."""
        return self._one_time.get(as_utc(hour), {})

    def _tags_at(self, resource: Resource, timestamp: datetime) -> tuple[tuple[str, str], ...]:
        """Return the customer-tags key in force for ``resource`` at ``timestamp``.

        With no tagging projector this is the existing canonical-tags path. With a
        projector the tags shown in CUR/FOCUS are the projected view; the resource's
        canonical tags are never modified.

        Args:
            resource: Resource whose tags to snapshot.
            timestamp: Simulation timestamp used for activation gating.

        Returns:
            Sorted customer-tag pairs for the billing interval ledger.
        """
        if resource.resource_type in UNIDENTIFIED_RESOURCE_TYPES:
            return ()
        if self._tag_projector is None:
            return customer_tags_key(resource.tags)
        return customer_tags_key(self._tag_projector.project_tags(resource, timestamp))

    def _tag_snapshot_for(self, resource: Resource) -> tuple[tuple[str, str], ...] | None:
        """Snapshot canonical resource tags for future activation splits.

        Args:
            resource: Resource whose tags to snapshot.

        Returns:
            Sorted full tag pairs when a projector is configured, else ``None``.
        """
        if self._tag_projector is None or resource.resource_type in UNIDENTIFIED_RESOURCE_TYPES:
            return None
        return tuple(sorted(resource.tags.items()))

    def _close_active(self, active: ActiveInterval, end_time: datetime) -> list[BillingInterval]:
        """Close ``active`` at ``end_time``, splitting at activation boundaries.

        With no tagging projector, no activation gates, no tag snapshot, or no
        boundary strictly inside the span, this returns exactly
        ``[active.close(end_time)]``. Otherwise every boundary partitions the span
        into pieces with projected tags evaluated at each piece's start timestamp;
        adjacent pieces whose projected customer tags are unchanged are merged.

        Args:
            active: Open interval being closed.
            end_time: Timestamp the interval closes at.

        Returns:
            The closed pieces in ascending time order.
        """
        projector = self._tag_projector
        if projector is None or not projector.has_activation_days or active.tag_snapshot is None:
            return [active.close(end_time)]
        boundaries = projector.activation_boundaries_between(active.start_time, end_time)
        if not boundaries:
            return [active.close(end_time)]

        tag_map = dict(active.tag_snapshot)
        raw: list[tuple[datetime, tuple[tuple[str, str], ...]]] = [(active.start_time, active.tags)]
        for boundary in boundaries:
            tags = customer_tags_key(
                projector.project_tags_from_tags(active.resource_id, tag_map, boundary)
            )
            raw.append((boundary, tags))

        merged: list[tuple[datetime, tuple[tuple[str, str], ...]]] = [raw[0]]
        for start, tags in raw[1:]:
            if tags == merged[-1][1]:
                continue
            merged.append((start, tags))

        pieces: list[BillingInterval] = []
        aws_id, lifetime = split_lifetime_id(active.resource_id)
        for index, (start, tags) in enumerate(merged):
            piece_end = merged[index + 1][0] if index + 1 < len(merged) else end_time
            pieces.append(
                BillingInterval(
                    resource_id=aws_id,
                    resource_type=active.resource_type,
                    account_id=active.account_id,
                    region=active.region,
                    start_time=start,
                    end_time=piece_end,
                    key=active.key,
                    is_billable=active.is_billable,
                    tags=tags,
                    availability_zone=active.availability_zone,
                    lifetime=lifetime,
                )
            )
        return pieces

    def record_change(self, resource: Resource, timestamp: datetime) -> BillingInterval | None:
        """Record a resource state, configuration, or tag change at timestamp.

        If an active interval exists for the resource:
          - If current_key == active_interval.key AND current_tags ==
            active_interval.tags: no-op (return None).
          - Else: close the active interval at timestamp (end_time = timestamp),
            append to closed intervals list, open new active interval with
            start_time = timestamp, current_key and current_tags. Return the
            closed interval.
        Else:
          - Open new active interval with start_time = timestamp, current_key
            and current_tags. Return None.

        Tags are carried alongside the key rather than folded into it (see
        :func:`customer_tags_key`): they never affect ``is_billable`` or price,
        only which cost-allocation bucket a rendered CUR/FOCUS row reports.

        Args:
            resource: The AWS resource whose state or attributes were checked.
            timestamp: The simulation timestamp of the change.

        Returns:
            The closed BillingInterval if a key or tag change caused an
            interval to close, otherwise None.
        """
        current_key = extract_billing_key(resource)
        current_tags = self._tags_at(resource, timestamp)

        if resource.id in self._active_intervals:
            active = self._active_intervals[resource.id]
            if current_key == active.key and current_tags == active.tags:
                return None

            billable = is_billable(resource=resource, key=current_key)
            closed_pieces = self._close_active(active, timestamp)
            self._closed_intervals.extend(closed_pieces)
            self._active_intervals[resource.id] = ActiveInterval(
                resource_id=resource.id,
                resource_type=resource.resource_type,
                account_id=resource.account_id,
                region=resource.region,
                start_time=timestamp,
                key=current_key,
                is_billable=billable,
                tags=current_tags,
                availability_zone=resource.availability_zone,
                tag_snapshot=self._tag_snapshot_for(resource),
            )
            return closed_pieces[-1] if closed_pieces else None

        billable = is_billable(resource=resource, key=current_key)
        self._active_intervals[resource.id] = ActiveInterval(
            resource_id=resource.id,
            resource_type=resource.resource_type,
            account_id=resource.account_id,
            region=resource.region,
            start_time=timestamp,
            key=current_key,
            is_billable=billable,
            tags=current_tags,
            availability_zone=resource.availability_zone,
            tag_snapshot=self._tag_snapshot_for(resource),
        )
        return None

    def record_demand_change(
        self, resource: Resource, timestamp: datetime
    ) -> BillingInterval | None:
        """Split the active interval for a demand-driven re-pricing.

        The demand process changes only a resource's metered attributes: its
        customer tags and its billable state are unchanged, and its ledger
        interval already reflects both. This mirrors :meth:`record_change`'s
        active-interval path while reusing the active interval's tag tuple and
        billability, so it skips a tag sort and a billability dispatch for every
        demand-driven split. If no active interval exists yet it falls back to
        :meth:`record_change`.

        Args:
            resource: The AWS resource whose metered attributes were repriced.
            timestamp: The simulation timestamp of the demand change.

        Returns:
            The closed BillingInterval if the billing key changed, otherwise
            None.
        """
        active = self._active_intervals.get(resource.id)
        if active is None:
            return self.record_change(resource, timestamp)
        current_key = extract_billing_key(resource)
        if current_key == active.key:
            return None
        closed: BillingInterval | None
        if self._tag_projector is None:
            # The common untagged-split path closes one interval and keeps the
            # active tags, so it skips the activation-boundary helper and list.
            closed_interval = active.close(timestamp)
            self._closed_intervals.append(closed_interval)
            closed = closed_interval
            new_tags = active.tags
            new_snapshot = None
        else:
            closed_pieces = self._close_active(active, timestamp)
            self._closed_intervals.extend(closed_pieces)
            closed = closed_pieces[-1] if closed_pieces else None
            new_tags = self._tags_at(resource, timestamp)
            new_snapshot = self._tag_snapshot_for(resource)
        self._active_intervals[resource.id] = ActiveInterval(
            resource.id,
            resource.resource_type,
            resource.account_id,
            resource.region,
            timestamp,
            current_key,
            active.is_billable,
            new_tags,
            resource.availability_zone,
            new_snapshot,
        )
        return closed

    def refresh_tag_activation(
        self, resources: Mapping[str, Resource], timestamp: datetime
    ) -> list[BillingInterval]:
        """Split active intervals when a tagging policy activates a key.

        Activation is a projection of the clock, not a change to canonical resource
        tags, so no observer notification is emitted. Intervals whose projected tags
        differ at ``timestamp`` close at the latest activation boundary (or at
        ``timestamp`` if no earlier boundary applies) and reopen with the new tags.

        Args:
            resources: Current resources keyed by resource ID.
            timestamp: Simulation timestamp of the current hour tick.

        Returns:
            The intervals closed by activation splits.
        """
        projector = self._tag_projector
        if projector is None or not projector.has_activation_days:
            return []
        closed_list: list[BillingInterval] = []
        for resource_id in sorted(self._active_intervals):
            active = self._active_intervals[resource_id]
            resource = resources.get(resource_id)
            if resource is None:
                continue
            current_tags = self._tags_at(resource, timestamp)
            if current_tags == active.tags:
                continue
            boundary = projector.latest_activation_boundary(timestamp)
            split_time = (
                boundary if boundary is not None and boundary > active.start_time else timestamp
            )
            if split_time > active.start_time:
                closed_pieces = self._close_active(active, split_time)
                self._closed_intervals.extend(closed_pieces)
                closed_list.extend(closed_pieces)
            self._active_intervals[resource_id] = ActiveInterval(
                resource_id=active.resource_id,
                resource_type=active.resource_type,
                account_id=active.account_id,
                region=active.region,
                start_time=split_time,
                key=active.key,
                is_billable=active.is_billable,
                tags=current_tags,
                availability_zone=active.availability_zone,
                tag_snapshot=self._tag_snapshot_for(resource),
            )
        return closed_list

    def close_interval(self, resource_id: str, timestamp: datetime) -> BillingInterval | None:
        """Close the active interval for resource_id at timestamp.

        Args:
            resource_id: Identifier of the resource to close.
            timestamp: Closing timestamp.

        Returns:
            The closed BillingInterval, or None if no active interval existed.
        """
        if resource_id not in self._active_intervals:
            return None
        active = self._active_intervals.pop(resource_id)
        closed_pieces = self._close_active(active, timestamp)
        self._closed_intervals.extend(closed_pieces)
        return closed_pieces[-1] if closed_pieces else None

    def close_all(self, end_time: datetime) -> list[BillingInterval]:
        """Close all currently active intervals at end_time.

        One-time charges join the closed intervals here. One that would bill an hour outside
        the simulation is dropped, like any other usage that starts after its last hour.

        Args:
            end_time: Simulation end timestamp.

        Returns:
            List of BillingInterval objects closed by this operation.
        """
        closed_list: list[BillingInterval] = []
        for resource_id in sorted(self._active_intervals.keys()):
            active = self._active_intervals.pop(resource_id)
            closed_pieces = self._close_active(active, end_time)
            self._closed_intervals.extend(closed_pieces)
            closed_list.extend(closed_pieces)
        for hour in sorted(self._one_time):
            if hour < as_utc(end_time):
                one_time = self._one_time[hour]
                closed_list.extend(one_time[resource_id] for resource_id in sorted(one_time))
                self._closed_intervals.extend(
                    one_time[resource_id] for resource_id in sorted(one_time)
                )
        self._one_time.clear()
        return closed_list

    def get_intervals(self, resource_id: str | None = None) -> list[BillingInterval]:
        """Return closed intervals, optionally filtered by resource_id.

        Args:
            resource_id: Optional ``Resource.id`` filter, which selects one lifetime of a
                reused name.

        Returns:
            List of closed intervals matching the filter.
        """
        if resource_id is None:
            return list(self._closed_intervals)
        return [i for i in self._closed_intervals if i.world_id == resource_id]


# Alias for compatibility
BillingIntervalLedger = IntervalLedger
