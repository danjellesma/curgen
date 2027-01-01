"""Resource models for CURGen simulation.

This module defines the core resource models used throughout the CURGen
simulation engine. All models use Pydantic v2 for validation and serialization.
"""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from curgen.lifetimes import split_lifetime_id
from curgen.usage_types import inter_region_transfer_type


class ResourceState(StrEnum):
    """Valid states for AWS resources following the EC2 state machine.

    Resource lifecycle modeling:
        Pending -> Running -> Stopping -> Stopped -> Terminated

    ELB states: PROVISIONING -> ACTIVE -> FAILED (or deleted)

    DynamoDB states: CREATING -> ACTIVE -> UPDATING -> DELETING

    EKS/ECS states: CREATING -> ACTIVE -> UPDATING -> DELETING
    """

    PENDING = "pending"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    TERMINATED = "terminated"
    # ELB-specific states
    PROVISIONING = "provisioning"
    ACTIVE = "active"
    FAILED = "failed"
    # DynamoDB-specific states
    CREATING = "CREATING"
    UPDATING = "UPDATING"
    DELETING = "DELETING"


class DynamoDBBillingMode(StrEnum):
    """Billing modes for DynamoDB tables."""

    PROVISIONED = "PROVISIONED"
    PAY_PER_REQUEST = "PAY_PER_REQUEST"


class DynamoDBTableClass(StrEnum):
    """Table classes for DynamoDB tables."""

    STANDARD = "STANDARD"
    STANDARD_IA = "STANDARD_IA"


class EBSState(StrEnum):
    """Valid states for EBS volumes following the AWS EBS state machine.

    Reference: https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ebs-volume-states.html
    """

    CREATING = "creating"
    AVAILABLE = "available"
    IN_USE = "in-use"
    DELETING = "deleting"
    DELETED = "deleted"


# Valid EBS volume types
EBSVolumeType = Literal["gp3", "gp2", "io1", "io2", "st1", "sc1"]


class Resource(BaseModel):
    """Base class for all AWS resources in the simulation.

    Attributes:
        id: Unique identifier within the simulation (e.g., i-0123456789abcdef0). It is the
            AWS ID, except on a resource that reuses the ID of a deleted one (see
            :mod:`curgen.lifetimes`). Key state by it, but write :attr:`aws_id` to output.
        resource_type: The AWS service type (e.g., 'ec2', 's3', 'rds').
        account_id: AWS account ID that owns this resource.
        region: AWS region where the resource exists.
        state: Current lifecycle state of the resource.
        created_at: Timestamp when the resource was created.
        tags: Dictionary of resource tags for cost attribution.
        availability_zone: Scenario-pinned Availability Zone, or ``None`` to derive the
            zone from the resource ID (see :mod:`curgen.zones`).
    """

    id: str = Field(..., description="Unique resource identifier")
    resource_type: str = Field(..., description="AWS service type (e.g., 'ec2')")
    account_id: str = Field(..., description="AWS account ID")
    region: str = Field(..., description="AWS region (e.g., 'us-east-1')")
    state: ResourceState = Field(..., description="Current resource state")
    created_at: datetime = Field(..., description="Resource creation timestamp")
    tags: dict[str, str] = Field(default_factory=dict, description="Resource tags")
    availability_zone: str | None = Field(
        default=None, description="Scenario-pinned Availability Zone (None derives it)"
    )

    @property
    def aws_id(self) -> str:
        """Return the ID AWS reports, shared by every lifetime of a reused name."""
        return split_lifetime_id(self.id)[0]

    @property
    def lifetime(self) -> int:
        """Return which resource with this AWS ID this is, counting from 1."""
        return split_lifetime_id(self.id)[1]


class DataTransferResource(Resource):
    """One side of a modelled data transfer flow between zones or regions.

    AWS bills regional data transfer from both ends of a connection: the
    sender pays ``DataTransfer-Regional-Bytes`` in its own Availability Zone
    and the receiver pays the same metered rate in its own zone. A flow
    therefore creates two of these synthetic resources -- one per side -- and
    each bills in the zone its ``availability_zone`` pins.

    When the two region codes differ the flow is inter-region: the side whose
    ``region`` is ``from_region_code`` pays the outbound rate and the other
    side's usage is free.

    Attributes:
        from_zone: Availability Zone the transfer originates from.
        to_zone: Availability Zone the transfer terminates in.
        from_region_code: Region code of ``from_zone``.
        to_region_code: Region code of ``to_zone``.
        gb_per_hour: One-way GB this side of the connection bills each hour.
        flow: Optional scenario flow name, for traceability.
    """

    resource_type: str = Field(
        default="data_transfer", description="Always 'data_transfer' for modelled traffic"
    )
    from_zone: str = Field(..., description="Source Availability Zone")
    to_zone: str = Field(..., description="Destination Availability Zone")
    from_region_code: str = Field(..., description="Source region code")
    to_region_code: str = Field(..., description="Destination region code")
    gb_per_hour: float = Field(..., ge=0, description="GB per hour billed by this side")
    flow: str | None = Field(default=None, description="Scenario flow name")

    @property
    def transfer_type(self) -> str | None:
        """AWS's ``transferType`` for this side, or ``None`` within one region."""
        if self.from_region_code == self.to_region_code:
            return None
        return inter_region_transfer_type(outbound=self.region == self.from_region_code)


class StateTransition(BaseModel):
    """Represents a single state transition for a resource.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: ResourceState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class EC2Resource(Resource):
    """EC2 Instance resource with instance-specific attributes.

    Extends the base Resource class with EC2-specific fields including
    instance type and state transition history for accurate cost calculation.

    Attributes:
        instance_type: EC2 instance type (e.g., 't3.micro', 'm5.large').
        operating_system: EC2 operating system (``Linux``, ``Windows``, ``RHEL``,
            ``SUSE``). AWS prices and reserves each platform separately.
        tenancy: EC2 tenancy (``Shared``, ``Dedicated``, ``Host``). Dedicated
            and Host tenancy are not eligible for RI size flexibility.
        launch_time: Timestamp when the instance was launched.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(default="ec2", description="Always 'ec2' for EC2 instances")
    instance_type: str = Field(..., description="EC2 instance type (e.g., 't3.micro')")
    operating_system: str = Field(
        default="Linux",
        description="EC2 operating system (Linux, Windows, RHEL, SUSE)",
    )
    tenancy: str = Field(
        default="Shared",
        description="EC2 tenancy (Shared, Dedicated, Host)",
    )
    purchase_option: str = Field(
        default="on_demand",
        description="EC2 purchase option (on_demand or spot)",
    )
    spot_price_multiplier: Decimal | None = Field(
        default=None,
        description=(
            "Spot rate multiplier applied to the on-demand rate, fixed for one UTC day. "
            "None for on-demand instances."
        ),
    )
    capacity_reservation_arn: str | None = Field(
        default=None,
        description="ARN of the On-Demand Capacity Reservation the instance runs in",
    )
    spot_price_day: str | None = Field(
        default=None,
        description="UTC date (YYYY-MM-DD) spot_price_multiplier was computed for",
    )
    interrupted: bool = Field(
        default=False,
        description="True once a Spot instance was terminated by an interruption event",
    )
    launch_time: datetime = Field(..., description="Instance launch timestamp")
    state_transitions: list[StateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


class CapacityReservationResource(Resource):
    """An EC2 On-Demand Capacity Reservation.

    It holds ``instance_count`` instances of one type and platform in one Availability
    Zone from creation to cancellation. AWS bills each reserved instance-hour once: as
    ``BoxUsage`` on the instance that fills it, or as ``UnusedBox`` on the reservation
    at the same On-Demand rate.

    Only open reservations with Shared tenancy are modelled: a matching running
    On-Demand instance of the same account fills one without asking for it.

    Attributes:
        capacity_reservation_id: The reservation's ID (``cr-`` and 17 hex digits).
        instance_type: The instance type reserved.
        operating_system: The platform reserved.
        tenancy: Always ``Shared``.
        instance_count: How many instances the reservation holds.
        used_count: How many of them running instances fill now.
    """

    resource_type: str = Field(
        default="capacity_reservation",
        description="Always 'capacity_reservation' for EC2 capacity reservations",
    )
    capacity_reservation_id: str = Field(..., description="Capacity reservation ID")
    instance_type: str = Field(..., description="Reserved EC2 instance type")
    operating_system: str = Field(default="Linux", description="Reserved platform")
    tenancy: str = Field(default="Shared", description="Reserved tenancy (always Shared)")
    instance_count: int = Field(..., ge=1, description="Instances the reservation holds")
    used_count: int = Field(default=0, ge=0, description="Reserved instances in use")


class DynamoDBStateTransition(BaseModel):
    """Represents a single state transition for a DynamoDB table.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: ResourceState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class DynamoDBResource(Resource):
    """DynamoDB Table resource with table-specific attributes.

    Extends the base Resource class with DynamoDB-specific fields including
    billing mode, capacity units, and state transition history.

    Attributes:
        table_name: The name of the DynamoDB table.
        table_arn: The ARN of the DynamoDB table.
        billing_mode: PROVISIONED or PAY_PER_REQUEST.
        read_capacity_units: Provisioned RCU (for PROVISIONED mode).
        write_capacity_units: Provisioned WCU (for PROVISIONED mode).
        table_class: STANDARD or STANDARD_IA.
        storage_gb: Estimated storage in GB for cost calculation.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="dynamodb", description="Always 'dynamodb' for DynamoDB tables"
    )
    table_name: str = Field(..., description="DynamoDB table name")
    table_arn: str = Field(..., description="DynamoDB table ARN")
    billing_mode: DynamoDBBillingMode = Field(
        default=DynamoDBBillingMode.PROVISIONED,
        description="Billing mode (PROVISIONED or PAY_PER_REQUEST)",
    )
    read_capacity_units: int = Field(default=5, ge=1, description="Provisioned read capacity units")
    write_capacity_units: int = Field(
        default=5, ge=1, description="Provisioned write capacity units"
    )
    table_class: DynamoDBTableClass = Field(
        default=DynamoDBTableClass.STANDARD,
        description="Table class (STANDARD or STANDARD_IA)",
    )
    storage_gb: float = Field(default=1.0, ge=0, description="Estimated storage in GB")
    state_transitions: list[DynamoDBStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


class EBSStateTransition(BaseModel):
    """Represents a single state transition for an EBS volume.

    Attributes:
        state: The EBS state transitioned to.
        timestamp: When the transition occurred.
    """

    state: EBSState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class EBSResource(Resource):
    """EBS Volume resource with volume-specific attributes.

    Extends the base Resource class with EBS-specific fields including
    volume type, size, IOPS, throughput, and attachment state.

    Attributes:
        volume_type: EBS volume type (gp3, gp2, io1, io2, st1, sc1).
        size_gb: Volume size in gigabytes.
        iops: Provisioned IOPS (optional, for gp3/io1/io2).
        throughput: Provisioned throughput in MB/s (optional, for gp3).
        attached_instance_id: ID of the attached EC2 instance (optional).
        ebs_state: Current EBS lifecycle state.
        state_transitions: Ordered list of EBS state transitions for audit trail.
    """

    resource_type: str = Field(default="ebs", description="Always 'ebs' for EBS volumes")
    volume_type: EBSVolumeType = Field(..., description="EBS volume type (e.g., 'gp3')")
    size_gb: int = Field(..., ge=1, le=16384, description="Volume size in GB")
    iops: int | None = Field(default=None, ge=100, description="Provisioned IOPS")
    throughput: int | None = Field(default=None, ge=125, description="Throughput in MB/s")
    attached_instance_id: str | None = Field(
        default=None, description="ID of attached EC2 instance"
    )
    ebs_state: EBSState = Field(..., description="Current EBS volume state")
    state_transitions: list[EBSStateTransition] = Field(
        default_factory=list,
        description="History of EBS state transitions",
    )

    @property
    def volume_id(self) -> str:
        """Return the volume ID (alias for resource id)."""
        return self.id


class EBSSnapshotTier(StrEnum):
    """Storage tiers of an EBS snapshot."""

    STANDARD = "standard"
    ARCHIVE = "archive"


class EBSSnapshotResource(Resource):
    """An EBS snapshot, billed for the data it stores.

    In the standard tier a snapshot stores only the blocks that changed since the
    previous snapshot of the same volume. In the archive tier it is always full, so it
    stores every block written to the volume.

    A snapshot belongs to a region, not an Availability Zone, and does not depend on its
    source volume: deleting the volume leaves it in place and billed.

    Attributes:
        snapshot_id: The snapshot's ID (``snap-`` and 17 hex digits).
        source_volume_id: ID of the volume it was taken from.
        source_volume_name: The volume's ``Name`` tag when the snapshot was taken.
        source_volume_deleted: True once the source volume is deleted.
        storage_tier: The tier it is stored in.
        stored_size_gb: GB it stores in the standard tier.
        full_size_gb: GB a full copy stores, which is what the archive tier bills.
        archived_at: When it entered the archive tier, while it is there.
        restored_until: When a temporary restore ends, while one is active.
        pending_retrieval_gb: GB retrieved from the archive and billed once, in this hour.
        pending_early_delete_gb_hours: GB-hours left of the minimum archive period and
            billed once, in this hour.
    """

    resource_type: str = Field(
        default="ebs_snapshot", description="Always 'ebs_snapshot' for EBS snapshots"
    )
    snapshot_id: str = Field(..., description="EBS snapshot ID")
    source_volume_id: str = Field(..., description="ID of the source volume")
    source_volume_name: str | None = Field(
        default=None, description="Name tag of the source volume when the snapshot was taken"
    )
    source_volume_deleted: bool = Field(
        default=False, description="Whether the source volume has been deleted"
    )
    storage_tier: EBSSnapshotTier = Field(
        default=EBSSnapshotTier.STANDARD, description="Snapshot storage tier"
    )
    stored_size_gb: float = Field(..., ge=0, description="GB stored in the standard tier")
    full_size_gb: float = Field(..., ge=0, description="GB stored by a full copy")
    archived_at: datetime | None = Field(
        default=None, description="When the snapshot entered the archive tier"
    )
    restored_until: datetime | None = Field(
        default=None, description="When the current temporary restore ends"
    )
    pending_retrieval_gb: float = Field(
        default=0.0, ge=0, description="GB retrieved from the archive, billed once"
    )
    pending_early_delete_gb_hours: float = Field(
        default=0.0, ge=0, description="Unserved GB-hours of the archive minimum, billed once"
    )

    @property
    def standard_tier_gb(self) -> float:
        """GB billed in the standard tier now."""
        if self.state != ResourceState.ACTIVE:
            return 0.0
        if self.storage_tier == EBSSnapshotTier.STANDARD:
            return self.stored_size_gb
        return self.full_size_gb if self.restored_until is not None else 0.0

    @property
    def archive_tier_gb(self) -> float:
        """GB billed in the archive tier now."""
        if self.state != ResourceState.ACTIVE or self.storage_tier != EBSSnapshotTier.ARCHIVE:
            return 0.0
        return self.full_size_gb


class LambdaState(StrEnum):
    """Valid states for AWS Lambda functions.

    Reference: AWS Lambda function states
    https://docs.aws.amazon.com/lambda/latest/dg/functions-states.html
    """

    PENDING = "Pending"
    ACTIVE = "Active"
    INACTIVE = "Inactive"
    FAILED = "Failed"


class LambdaStateTransition(BaseModel):
    """Represents a single state transition for a Lambda function.

    Attributes:
        state: The Lambda state transitioned to.
        timestamp: When the transition occurred.
    """

    state: LambdaState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class LambdaResource(Resource):
    """AWS Lambda function resource with function-specific attributes.

    Extends the base Resource class with Lambda-specific fields including
    runtime, memory configuration, and invocation tracking for cost calculation.

    Attributes:
        function_name: Name of the Lambda function.
        function_arn: Full ARN of the Lambda function.
        runtime: Runtime environment (e.g., 'python3.12', 'nodejs20.x').
        memory_mb: Memory allocation in MB (128-10240).
        timeout_seconds: Function timeout in seconds (1-900).
        handler: Handler function path (e.g., 'index.handler').
        invocation_count: Total number of invocations recorded across the simulation.
        invocations_per_hour: Current hourly invocation rate used for billing.
        avg_duration_ms: Average execution duration per invocation in milliseconds.
        lambda_state: Current Lambda-specific state (Active, Inactive, etc.).
        lambda_state_transitions: Ordered list of Lambda state transitions.
    """

    resource_type: str = Field(default="lambda", description="Always 'lambda' for Lambda functions")
    function_name: str = Field(..., description="Lambda function name")
    function_arn: str = Field(..., description="Full ARN of the Lambda function")
    runtime: str = Field(..., description="Runtime environment (e.g., 'python3.12')")
    memory_mb: int = Field(..., ge=128, le=10240, description="Memory allocation in MB")
    timeout_seconds: int = Field(default=3, ge=1, le=900, description="Function timeout in seconds")
    handler: str = Field(default="index.handler", description="Handler function path")
    invocation_count: int = Field(default=0, ge=0, description="Total invocation count")
    invocations_per_hour: int = Field(
        default=1000, ge=0, description="Current hourly invocation rate for billing"
    )
    avg_duration_ms: int = Field(
        default=100, ge=1, description="Average invocation duration in milliseconds"
    )
    lambda_state: LambdaState = Field(
        default=LambdaState.PENDING,
        description="Lambda-specific state",
    )
    lambda_state_transitions: list[LambdaStateTransition] = Field(
        default_factory=list,
        description="History of Lambda state transitions",
    )


class ELBStateTransition(BaseModel):
    """Represents a single state transition for an ELB resource.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: ResourceState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class ELBResource(Resource):
    """Elastic Load Balancer resource with ELB-specific attributes.

    Extends the base Resource class with ELB-specific fields including
    load balancer type, scheme, and state transition history.

    Attributes:
        load_balancer_arn: The ARN of the load balancer.
        load_balancer_name: The name of the load balancer.
        lb_type: Type of load balancer (application, network, gateway).
        scheme: Load balancer scheme (internet-facing, internal).
        lcu_hours: Load Balancer Capacity Units consumed per hour.
        dns_name: The DNS name of the load balancer.
        target_groups: List of associated target group ARNs.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(default="elb", description="Always 'elb' for load balancers")
    load_balancer_arn: str = Field(..., description="ARN of the load balancer")
    load_balancer_name: str = Field(..., description="Name of the load balancer")
    lb_type: str = Field(
        ...,
        description="Type of load balancer: application, network, or gateway",
    )
    scheme: str = Field(
        ...,
        description="Scheme: internet-facing or internal",
    )
    lcu_hours: float = Field(
        default=0.0,
        ge=0,
        description="Load Balancer Capacity Units consumed per hour, for usage-based billing",
    )
    dns_name: str = Field(..., description="DNS name of the load balancer")
    target_groups: list[str] = Field(
        default_factory=list,
        description="List of target group ARNs",
    )
    state_transitions: list[ELBStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== EKS Models ==========


class EKSClusterState(StrEnum):
    """Valid states for EKS clusters.

    Reference: AWS EKS cluster states
    https://docs.aws.amazon.com/eks/latest/APIReference/API_Cluster.html
    """

    CREATING = "CREATING"
    ACTIVE = "ACTIVE"
    DELETING = "DELETING"
    FAILED = "FAILED"
    UPDATING = "UPDATING"


class EKSNodeGroupState(StrEnum):
    """Valid states for EKS node groups.

    Reference: AWS EKS node group states
    https://docs.aws.amazon.com/eks/latest/APIReference/API_Nodegroup.html
    """

    CREATING = "CREATING"
    ACTIVE = "ACTIVE"
    UPDATING = "UPDATING"
    DELETING = "DELETING"
    CREATE_FAILED = "CREATE_FAILED"
    DELETE_FAILED = "DELETE_FAILED"
    DEGRADED = "DEGRADED"


class EKSClusterStateTransition(BaseModel):
    """Represents a single state transition for an EKS cluster.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: EKSClusterState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class EKSNodeGroupStateTransition(BaseModel):
    """Represents a single state transition for an EKS node group.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: EKSNodeGroupState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class EKSClusterResource(Resource):
    """EKS Cluster resource with cluster-specific attributes.

    Extends the base Resource class with EKS-specific fields including
    Kubernetes version, endpoint, and state transition history.

    Attributes:
        cluster_name: Name of the EKS cluster.
        cluster_arn: ARN of the EKS cluster.
        kubernetes_version: Kubernetes version (e.g., '1.28', '1.29').
        endpoint: The Kubernetes API server endpoint URL.
        role_arn: IAM role ARN for the cluster.
        vpc_config: VPC configuration for the cluster.
        eks_state: Current EKS cluster state.
        extended_support: Whether the cluster bills the extended-support surcharge.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="eks_cluster", description="Always 'eks_cluster' for EKS clusters"
    )
    cluster_name: str = Field(..., description="EKS cluster name")
    cluster_arn: str = Field(..., description="ARN of the EKS cluster")
    kubernetes_version: str = Field(default="1.29", description="Kubernetes version")
    endpoint: str = Field(..., description="Kubernetes API server endpoint URL")
    role_arn: str = Field(..., description="IAM role ARN for the cluster")
    vpc_config: dict[str, list[str]] = Field(
        default_factory=lambda: {"subnetIds": list[str](), "securityGroupIds": list[str]()},
        description="VPC configuration",
    )
    eks_state: EKSClusterState = Field(
        default=EKSClusterState.CREATING,
        description="EKS cluster state",
    )
    extended_support: bool = Field(
        default=False,
        description=(
            "Whether the cluster is billed the extended-support surcharge "
            "(AmazonEKS-Hours:extendedSupport) on top of the standard cluster hour"
        ),
    )
    state_transitions: list[EKSClusterStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


class EKSNodeGroupResource(Resource):
    """EKS Node Group resource with node group-specific attributes.

    Extends the base Resource class with EKS node group-specific fields
    including instance types, scaling configuration, and AMI type.

    Attributes:
        nodegroup_name: Name of the node group.
        nodegroup_arn: ARN of the node group.
        cluster_name: Name of the parent EKS cluster.
        instance_types: List of EC2 instance types for nodes.
        desired_size: Desired number of nodes.
        min_size: Minimum number of nodes.
        max_size: Maximum number of nodes.
        ami_type: AMI type (AL2_x86_64, AL2_ARM_64, etc.).
        disk_size: Node disk size in GB.
        node_role_arn: IAM role ARN for the nodes.
        nodegroup_state: Current node group state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="eks_nodegroup", description="Always 'eks_nodegroup' for EKS node groups"
    )
    nodegroup_name: str = Field(..., description="Node group name")
    nodegroup_arn: str = Field(..., description="ARN of the node group")
    cluster_name: str = Field(..., description="Parent EKS cluster name")
    instance_types: list[str] = Field(
        default_factory=lambda: ["t3.medium"], description="EC2 instance types"
    )
    desired_size: int = Field(default=2, ge=0, description="Desired number of nodes")
    min_size: int = Field(default=1, ge=0, description="Minimum number of nodes")
    max_size: int = Field(default=3, ge=1, description="Maximum number of nodes")
    ami_type: str = Field(default="AL2_x86_64", description="AMI type")
    disk_size: int = Field(default=20, ge=1, description="Node disk size in GB")
    node_role_arn: str = Field(..., description="IAM role ARN for the nodes")
    nodegroup_state: EKSNodeGroupState = Field(
        default=EKSNodeGroupState.CREATING,
        description="Node group state",
    )
    state_transitions: list[EKSNodeGroupStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== ECS Models ==========


class ECSClusterState(StrEnum):
    """Valid states for ECS clusters."""

    ACTIVE = "ACTIVE"
    PROVISIONING = "PROVISIONING"
    DEPROVISIONING = "DEPROVISIONING"
    FAILED = "FAILED"
    INACTIVE = "INACTIVE"


class ECSServiceState(StrEnum):
    """Valid states for ECS services."""

    ACTIVE = "ACTIVE"
    DRAINING = "DRAINING"
    INACTIVE = "INACTIVE"


class ECSTaskState(StrEnum):
    """Valid states for ECS tasks."""

    PROVISIONING = "PROVISIONING"
    PENDING = "PENDING"
    ACTIVATING = "ACTIVATING"
    RUNNING = "RUNNING"
    DEACTIVATING = "DEACTIVATING"
    STOPPING = "STOPPING"
    DEPROVISIONING = "DEPROVISIONING"
    STOPPED = "STOPPED"


class ECSLaunchType(StrEnum):
    """Launch types for ECS services and tasks."""

    EC2 = "EC2"
    FARGATE = "FARGATE"
    FARGATE_SPOT = "FARGATE_SPOT"
    EXTERNAL = "EXTERNAL"


class ECSClusterStateTransition(BaseModel):
    """Represents a single state transition for an ECS cluster.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: ECSClusterState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class ECSServiceStateTransition(BaseModel):
    """Represents a single state transition for an ECS service.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: ECSServiceState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class ECSTaskStateTransition(BaseModel):
    """Represents a single state transition for an ECS task.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: ECSTaskState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


# ========== OpenSearch Models ==========


class OpenSearchState(StrEnum):
    """Valid states for OpenSearch domains.

    Reference: AWS OpenSearch Service domain states
    https://docs.aws.amazon.com/opensearch-service/latest/developerguide/managedomains.html
    """

    CREATING = "CREATING"
    ACTIVE = "ACTIVE"
    PROCESSING = "PROCESSING"
    DELETING = "DELETING"
    DELETED = "DELETED"


class OpenSearchStateTransition(BaseModel):
    """Represents a single state transition for an OpenSearch domain.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: OpenSearchState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class ECSClusterResource(Resource):
    """ECS Cluster resource with cluster-specific attributes.

    Extends the base Resource class with ECS-specific fields including
    cluster ARN, capacity providers, and state transition history.

    Attributes:
        cluster_name: Name of the ECS cluster.
        cluster_arn: ARN of the ECS cluster.
        capacity_providers: List of capacity providers.
        default_capacity_provider_strategy: Default capacity provider strategy.
        ecs_state: Current ECS cluster state.
        registered_container_instances_count: Number of registered container instances.
        running_tasks_count: Number of running tasks.
        pending_tasks_count: Number of pending tasks.
        active_services_count: Number of active services.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="ecs_cluster", description="Always 'ecs_cluster' for ECS clusters"
    )
    cluster_name: str = Field(..., description="ECS cluster name")
    cluster_arn: str = Field(..., description="ARN of the ECS cluster")
    capacity_providers: list[str] = Field(
        default_factory=lambda: ["FARGATE", "FARGATE_SPOT"],
        description="Capacity providers",
    )
    default_capacity_provider_strategy: list[dict[str, str | int]] = Field(
        default_factory=list,
        description="Default capacity provider strategy",
    )
    ecs_state: ECSClusterState = Field(
        default=ECSClusterState.PROVISIONING,
        description="ECS cluster state",
    )
    registered_container_instances_count: int = Field(
        default=0, ge=0, description="Registered container instances"
    )
    running_tasks_count: int = Field(default=0, ge=0, description="Running tasks count")
    pending_tasks_count: int = Field(default=0, ge=0, description="Pending tasks count")
    active_services_count: int = Field(default=0, ge=0, description="Active services count")
    state_transitions: list[ECSClusterStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


class ECSServiceResource(Resource):
    """ECS Service resource with service-specific attributes.

    Extends the base Resource class with ECS service-specific fields
    including task definition, desired count, and load balancer configuration.

    Attributes:
        service_name: Name of the ECS service.
        service_arn: ARN of the ECS service.
        cluster_arn: ARN of the parent ECS cluster.
        task_definition: Task definition ARN or family:revision.
        desired_count: Desired number of tasks.
        running_count: Current number of running tasks.
        pending_count: Current number of pending tasks.
        launch_type: Launch type (EC2, FARGATE, EXTERNAL).
        platform_version: Platform version for Fargate tasks.
        load_balancers: Load balancer configurations.
        ecs_service_state: Current service state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="ecs_service", description="Always 'ecs_service' for ECS services"
    )
    service_name: str = Field(..., description="ECS service name")
    service_arn: str = Field(..., description="ARN of the ECS service")
    cluster_arn: str = Field(..., description="ARN of the parent ECS cluster")
    task_definition: str = Field(..., description="Task definition ARN or family:revision")
    desired_count: int = Field(default=1, ge=0, description="Desired number of tasks")
    running_count: int = Field(default=0, ge=0, description="Running tasks count")
    pending_count: int = Field(default=0, ge=0, description="Pending tasks count")
    launch_type: ECSLaunchType = Field(default=ECSLaunchType.FARGATE, description="Launch type")
    platform_version: str = Field(default="LATEST", description="Fargate platform version")
    load_balancers: list[dict[str, str | int]] = Field(
        default_factory=list,
        description="Load balancer configurations",
    )
    ecs_service_state: ECSServiceState = Field(
        default=ECSServiceState.ACTIVE,
        description="ECS service state",
    )
    state_transitions: list[ECSServiceStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


class ECSTaskResource(Resource):
    """ECS Task resource with task-specific attributes.

    Extends the base Resource class with ECS task-specific fields
    including task definition, container information, and connectivity.

    Attributes:
        task_arn: ARN of the ECS task.
        task_definition_arn: ARN of the task definition.
        cluster_arn: ARN of the parent ECS cluster.
        launch_type: Launch type (EC2, FARGATE, EXTERNAL).
        platform_version: Platform version for Fargate tasks.
        cpu: Task CPU units (e.g., '256', '512', '1024').
        memory: Task memory in MB (e.g., '512', '1024', '2048').
        containers: List of container configurations.
        connectivity: Network connectivity (CONNECTED, DISCONNECTED).
        ecs_task_state: Current task state.
        started_at: When the task started.
        stopped_at: When the task stopped (if stopped).
        stop_code: Stop code if task was stopped.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(default="ecs_task", description="Always 'ecs_task' for ECS tasks")
    task_arn: str = Field(..., description="ARN of the ECS task")
    task_definition_arn: str = Field(..., description="Task definition ARN")
    cluster_arn: str = Field(..., description="ARN of the parent ECS cluster")
    launch_type: ECSLaunchType = Field(default=ECSLaunchType.FARGATE, description="Launch type")
    platform_version: str = Field(default="LATEST", description="Fargate platform version")
    cpu: str = Field(default="256", description="Task CPU units")
    memory: str = Field(default="512", description="Task memory in MB")
    containers: list[dict[str, str | int]] = Field(
        default_factory=list,
        description="Container configurations",
    )
    connectivity: str = Field(default="CONNECTED", description="Network connectivity")
    ecs_task_state: ECSTaskState = Field(
        default=ECSTaskState.PROVISIONING,
        description="ECS task state",
    )
    started_at: datetime | None = Field(default=None, description="Task start time")
    stopped_at: datetime | None = Field(default=None, description="Task stop time")
    stop_code: str | None = Field(default=None, description="Stop code if stopped")
    state_transitions: list[ECSTaskStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


class OpenSearchResource(Resource):
    """OpenSearch domain resource with domain-specific attributes.

    Extends the base Resource class with OpenSearch-specific fields including
    engine version, instance configuration, storage settings, and security options.

    Attributes:
        domain_name: Name of the OpenSearch domain.
        domain_arn: ARN of the OpenSearch domain.
        engine_version: OpenSearch engine version (e.g., 'OpenSearch_2.11').
        instance_type: Instance type for data nodes (e.g., 'm5.large.search').
        instance_count: Number of data node instances.
        dedicated_master_enabled: Whether dedicated master nodes are enabled.
        dedicated_master_type: Instance type for dedicated master nodes.
        dedicated_master_count: Number of dedicated master nodes.
        ebs_enabled: Whether EBS storage is enabled.
        ebs_volume_type: EBS volume type (gp3, gp2, etc.).
        ebs_volume_size: EBS volume size in GB per node.
        vpc_options: VPC configuration for the domain.
        encryption_at_rest: Whether encryption at rest is enabled.
        node_to_node_encryption: Whether node-to-node encryption is enabled.
        opensearch_state: Current OpenSearch domain state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="opensearch", description="Always 'opensearch' for OpenSearch domains"
    )
    domain_name: str = Field(..., description="OpenSearch domain name")
    domain_arn: str = Field(..., description="ARN of the OpenSearch domain")
    engine_version: str = Field(default="OpenSearch_2.11", description="OpenSearch engine version")
    instance_type: str = Field(
        default="m5.large.search", description="Instance type for data nodes"
    )
    instance_count: int = Field(default=2, ge=1, description="Number of data node instances")
    dedicated_master_enabled: bool = Field(
        default=False, description="Whether dedicated master nodes are enabled"
    )
    dedicated_master_type: str | None = Field(
        default=None, description="Instance type for dedicated master nodes"
    )
    dedicated_master_count: int = Field(
        default=0, ge=0, description="Number of dedicated master nodes"
    )
    ebs_enabled: bool = Field(default=True, description="Whether EBS storage is enabled")
    ebs_volume_type: str = Field(default="gp3", description="EBS volume type")
    ebs_volume_size: int = Field(default=100, ge=10, description="EBS volume size in GB per node")
    vpc_options: dict[str, list[str]] = Field(
        default_factory=dict,
        description="VPC configuration",
    )
    encryption_at_rest: bool = Field(
        default=True, description="Whether encryption at rest is enabled"
    )
    node_to_node_encryption: bool = Field(
        default=True, description="Whether node-to-node encryption is enabled"
    )
    opensearch_state: OpenSearchState = Field(
        default=OpenSearchState.CREATING,
        description="OpenSearch domain state",
    )
    state_transitions: list[OpenSearchStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== ElastiCache Models ==========


class ElastiCacheState(StrEnum):
    """Valid states for ElastiCache clusters.

    Reference: AWS ElastiCache cluster states
    https://docs.aws.amazon.com/AmazonElastiCache/latest/red-ug/Clusters.html
    """

    CREATING = "creating"
    AVAILABLE = "available"
    MODIFYING = "modifying"
    DELETING = "deleting"
    DELETED = "deleted"


class ElastiCacheStateTransition(BaseModel):
    """Represents a single state transition for an ElastiCache cluster.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: ElastiCacheState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class ElastiCacheResource(Resource):
    """ElastiCache Cluster resource with cluster-specific attributes.

    Extends the base Resource class with ElastiCache-specific fields
    including engine type, node configuration, and state transition history.

    Attributes:
        cluster_id: Unique identifier for the cache cluster.
        cluster_arn: ARN of the ElastiCache cluster.
        engine: Cache engine type (redis, memcached).
        node_type: Instance type for cache nodes (e.g., cache.t3.micro).
        num_cache_nodes: Number of cache nodes in the cluster.
        engine_version: Engine version (e.g., '7.0' for Redis).
        cache_parameter_group: Name of the parameter group.
        cache_subnet_group: Name of the subnet group.
        security_groups: List of security group IDs.
        elasticache_state: Current ElastiCache cluster state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="elasticache", description="Always 'elasticache' for ElastiCache clusters"
    )
    cluster_id: str = Field(..., description="ElastiCache cluster ID")
    cluster_arn: str = Field(..., description="ARN of the ElastiCache cluster")
    engine: str = Field(..., description="Cache engine type (redis, memcached)")
    node_type: str = Field(..., description="Instance type for cache nodes")
    num_cache_nodes: int = Field(default=1, ge=1, description="Number of cache nodes")
    engine_version: str = Field(default="7.0", description="Engine version")
    cache_parameter_group: str = Field(default="default.redis7", description="Parameter group name")
    cache_subnet_group: str | None = Field(default=None, description="Subnet group name")
    security_groups: list[str] = Field(default_factory=list, description="Security group IDs")
    elasticache_state: ElastiCacheState = Field(
        default=ElastiCacheState.CREATING,
        description="ElastiCache cluster state",
    )
    state_transitions: list[ElastiCacheStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== Redshift Models ==========


class RedshiftState(StrEnum):
    """Valid states for Redshift clusters.

    Reference: AWS Redshift cluster states
    https://docs.aws.amazon.com/redshift/latest/mgmt/working-with-clusters.html
    """

    CREATING = "creating"
    AVAILABLE = "available"
    MODIFYING = "modifying"
    PAUSING = "pausing"
    PAUSED = "paused"
    RESUMING = "resuming"
    DELETING = "deleting"
    DELETED = "deleted"


class RedshiftStateTransition(BaseModel):
    """Represents a single state transition for a Redshift cluster.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: RedshiftState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class RedshiftResource(Resource):
    """Redshift Cluster resource with cluster-specific attributes.

    Extends the base Resource class with Redshift-specific fields including
    node type, cluster size, and state transition history for accurate cost calculation.

    Attributes:
        cluster_identifier: Unique identifier for the Redshift cluster.
        cluster_arn: ARN of the Redshift cluster.
        node_type: Redshift node type (e.g., 'dc2.large', 'ra3.xlplus').
        number_of_nodes: Number of nodes in the cluster.
        db_name: Name of the default database.
        master_username: Master user name.
        vpc_security_groups: List of VPC security group IDs.
        cluster_subnet_group: Subnet group name.
        cluster_parameter_group: Parameter group name.
        publicly_accessible: Whether the cluster is publicly accessible.
        encrypted: Whether the cluster is encrypted.
        redshift_state: Current Redshift cluster state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="redshift", description="Always 'redshift' for Redshift clusters"
    )
    cluster_identifier: str = Field(..., description="Redshift cluster identifier")
    cluster_arn: str = Field(..., description="ARN of the Redshift cluster")
    node_type: str = Field(..., description="Redshift node type (e.g., 'dc2.large')")
    number_of_nodes: int = Field(default=1, ge=1, description="Number of nodes in the cluster")
    db_name: str = Field(default="dev", description="Default database name")
    master_username: str = Field(default="admin", description="Master user name")
    vpc_security_groups: list[str] = Field(
        default_factory=list,
        description="VPC security group IDs",
    )
    cluster_subnet_group: str = Field(default="default", description="Subnet group name")
    cluster_parameter_group: str = Field(
        default="default.redshift-1.0", description="Parameter group name"
    )
    publicly_accessible: bool = Field(default=False, description="Whether publicly accessible")
    encrypted: bool = Field(default=True, description="Whether encrypted")
    redshift_state: RedshiftState = Field(
        default=RedshiftState.CREATING,
        description="Redshift cluster state",
    )
    state_transitions: list[RedshiftStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== RDS Models ==========


class RDSState(StrEnum):
    """Valid states for RDS instances.

    Reference: AWS RDS instance states
    https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/accessing-monitoring.html
    """

    CREATING = "creating"
    AVAILABLE = "available"
    BACKING_UP = "backing-up"
    MODIFYING = "modifying"
    MAINTENANCE = "maintenance"
    REBOOTING = "rebooting"
    STOPPING = "stopping"
    STOPPED = "stopped"
    STARTING = "starting"
    DELETING = "deleting"
    DELETED = "deleted"
    FAILED = "failed"


class RDSStateTransition(BaseModel):
    """Represents a single state transition for an RDS instance.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: RDSState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


# Valid RDS storage types
RDSStorageType = Literal["gp2", "gp3", "io1", "io2"]

# Valid RDS engine types
RDSEngineType = Literal["mysql", "postgres", "mariadb", "oracle-ee", "sqlserver-ee"]


class RDSResource(Resource):
    """RDS Database Instance resource with instance-specific attributes.

    Extends the base Resource class with RDS-specific fields including
    database engine, instance class, storage configuration, and state
    transition history for accurate cost calculation.

    Attributes:
        db_instance_identifier: Unique identifier for the RDS instance.
        db_instance_arn: ARN of the RDS instance.
        db_instance_class: Instance class for the database (e.g., 'db.m5.large').
        engine: Database engine type (mysql, postgres, mariadb, oracle-ee, sqlserver-ee).
        engine_version: Version of the database engine.
        allocated_storage: Storage size in GB.
        storage_type: Storage type (gp2, gp3, io1, io2).
        iops: Provisioned IOPS (for io1/io2 or gp3 with custom IOPS).
        multi_az: Whether Multi-AZ deployment is enabled.
        publicly_accessible: Whether the instance is publicly accessible.
        storage_encrypted: Whether storage encryption is enabled.
        extended_support: Whether the instance bills RDS Extended Support.
        extended_support_tier: Pricing year of the extended-support surcharge
            (yr1_yr2 or yr3).
        rds_state: Current RDS instance state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(default="rds", description="Always 'rds' for RDS instances")
    db_instance_identifier: str = Field(..., description="RDS instance identifier")
    db_instance_arn: str = Field(..., description="ARN of the RDS instance")
    db_instance_class: str = Field(..., description="Instance class (e.g., 'db.m5.large')")
    engine: str = Field(..., description="Database engine type")
    engine_version: str = Field(default="8.0", description="Database engine version")
    allocated_storage: int = Field(default=20, ge=20, description="Storage size in GB")
    storage_type: str = Field(default="gp2", description="Storage type (gp2, gp3, io1, io2)")
    iops: int | None = Field(default=None, description="Provisioned IOPS")
    multi_az: bool = Field(default=False, description="Whether Multi-AZ is enabled")
    publicly_accessible: bool = Field(default=False, description="Whether publicly accessible")
    storage_encrypted: bool = Field(default=True, description="Whether storage is encrypted")
    extended_support: bool = Field(
        default=False,
        description=(
            "Whether the instance is billed RDS Extended Support, a per-vCPU-hour "
            "surcharge for a major engine version past its end-of-standard-support date"
        ),
    )
    extended_support_tier: Literal["yr1_yr2", "yr3"] = Field(
        default="yr1_yr2",
        description=(
            "Extended Support pricing year: 'yr1_yr2' for Year 1 and Year 2, 'yr3' for Year 3"
        ),
    )
    rds_state: RDSState = Field(
        default=RDSState.CREATING,
        description="RDS instance state",
    )
    state_transitions: list[RDSStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )

    @model_validator(mode="after")
    def validate_extended_support_engine(self) -> Self:
        """Reject extended support on engines AWS does not offer it for.

        Only MySQL and PostgreSQL major versions ever reach end of standard
        support in CURGen's engine set, so an extended-support flag on any
        other engine can only be a scenario mistake.
        """
        if self.extended_support and self.engine not in ("mysql", "postgres"):
            raise ValueError(
                "RDS Extended Support is only available for the mysql and postgres "
                f"engines, not {self.engine!r}"
            )
        return self


# ========== Aurora Models ==========

#: The DB engines an Aurora cluster can run.
AURORA_ENGINES: tuple[str, ...] = ("aurora-mysql", "aurora-postgresql")

#: The DB instance class AWS gives an Aurora Serverless v2 instance.
AURORA_SERVERLESS_CLASS = "db.serverless"

#: The ``StorageType`` values of the RDS API: Aurora Standard and Aurora I/O-Optimized.
AURORA_STANDARD = "aurora"
AURORA_IO_OPTIMIZED = "aurora-iopt1"

#: The most readers AWS allows in one Aurora cluster.
AURORA_MAX_READERS = 15

AuroraEngine = Literal["aurora-mysql", "aurora-postgresql"]
AuroraStorageType = Literal["aurora", "aurora-iopt1"]


class AuroraClusterState(StrEnum):
    """Valid states for Aurora DB clusters.

    Reference: Viewing DB cluster status
    https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/accessing-monitoring.html
    """

    CREATING = "creating"
    AVAILABLE = "available"
    STOPPING = "stopping"
    STOPPED = "stopped"
    STARTING = "starting"
    DELETING = "deleting"
    DELETED = "deleted"


class AuroraInstanceState(StrEnum):
    """Valid states for the DB instances of an Aurora cluster.

    A separate class from :class:`AuroraClusterState` because billing keys are told
    apart by the class of their sub-state.
    """

    CREATING = "creating"
    AVAILABLE = "available"
    STOPPING = "stopping"
    STOPPED = "stopped"
    STARTING = "starting"
    DELETING = "deleting"
    DELETED = "deleted"


class AuroraClusterResource(Resource):
    """An Aurora DB cluster: the storage volume its DB instances share.

    Storage, I/O and backup bill to the cluster; compute bills to its
    :class:`AuroraInstanceResource` instances.

    Attributes:
        db_cluster_identifier: The cluster's name.
        db_cluster_arn: The cluster's ARN.
        engine: ``aurora-mysql`` or ``aurora-postgresql``.
        storage_type: ``aurora`` (Standard) or ``aurora-iopt1`` (I/O-Optimized).
        storage_gb: Size of the cluster volume in GB.
        monthly_io_requests: Read and write I/O requests per month. Billed on
            Standard only.
        backup_storage_gb: Backup storage in GB beyond the free allocation.
        io_optimized_since: When the cluster last switched to I/O-Optimized.
        aurora_state: Current cluster state.
    """

    resource_type: str = Field(default="aurora_cluster", description="Always 'aurora_cluster'")
    db_cluster_identifier: str = Field(..., description="Aurora cluster identifier")
    db_cluster_arn: str = Field(..., description="ARN of the Aurora cluster")
    engine: AuroraEngine = Field(..., description="Aurora database engine")
    storage_type: AuroraStorageType = Field(
        default="aurora", description="aurora (Standard) or aurora-iopt1 (I/O-Optimized)"
    )
    storage_gb: int = Field(default=10, ge=0, description="Cluster volume size in GB")
    monthly_io_requests: int = Field(default=0, ge=0, description="I/O requests per month")
    backup_storage_gb: int = Field(
        default=0, ge=0, description="Backup storage in GB beyond the free allocation"
    )
    io_optimized_since: datetime | None = Field(
        default=None, description="When the cluster last switched to I/O-Optimized"
    )
    aurora_state: AuroraClusterState = Field(
        default=AuroraClusterState.CREATING, description="Aurora cluster state"
    )


class AuroraInstanceResource(Resource):
    """A DB instance in an Aurora cluster: its writer or one of its readers.

    Attributes:
        cluster_id: The cluster's ID in the world state.
        db_cluster_identifier: The cluster's name.
        db_instance_identifier: The instance's name.
        db_instance_arn: The instance's ARN.
        db_instance_class: A DB instance class, or ``db.serverless``.
        engine: The cluster's engine.
        instance_role: ``writer`` or ``reader``.
        storage_type: The cluster's storage configuration, which sets the
            instance's rate.
        average_acu: Aurora capacity units used on average. Set for
            ``db.serverless`` and no other class.
        aurora_state: Current instance state.
    """

    resource_type: str = Field(default="aurora_instance", description="Always 'aurora_instance'")
    cluster_id: str = Field(..., description="World-state ID of the Aurora cluster")
    db_cluster_identifier: str = Field(..., description="Aurora cluster identifier")
    db_instance_identifier: str = Field(..., description="DB instance identifier")
    db_instance_arn: str = Field(..., description="ARN of the DB instance")
    db_instance_class: str = Field(..., description="DB instance class, or db.serverless")
    engine: AuroraEngine = Field(..., description="Aurora database engine")
    instance_role: Literal["writer", "reader"] = Field(..., description="writer or reader")
    storage_type: AuroraStorageType = Field(
        default="aurora", description="Storage configuration of the cluster"
    )
    average_acu: float | None = Field(
        default=None, ge=0, le=256, description="Average Aurora capacity units (Serverless v2)"
    )
    aurora_state: AuroraInstanceState = Field(
        default=AuroraInstanceState.CREATING, description="DB instance state"
    )

    @model_validator(mode="after")
    def validate_serverless_capacity(self) -> Self:
        """Require a capacity for Serverless v2 and reject one anywhere else."""
        if (self.db_instance_class == AURORA_SERVERLESS_CLASS) != (self.average_acu is not None):
            raise ValueError(
                f"average_acu must be set for {AURORA_SERVERLESS_CLASS} and for no other DB "
                f"instance class, got {self.db_instance_class!r} with {self.average_acu!r}"
            )
        return self


# ========== S3 Models ==========


class S3BucketState(StrEnum):
    """Valid states for S3 buckets.

    Reference: AWS S3 bucket states
    https://docs.aws.amazon.com/AmazonS3/latest/userguide/BucketRestrictions.html
    """

    CREATING = "creating"
    ACTIVE = "active"
    DELETING = "deleting"
    DELETED = "deleted"


class S3StorageClass(StrEnum):
    """Storage classes for S3 objects."""

    STANDARD = "STANDARD"
    STANDARD_IA = "STANDARD_IA"
    ONEZONE_IA = "ONEZONE_IA"
    GLACIER = "GLACIER"
    GLACIER_IR = "GLACIER_IR"
    DEEP_ARCHIVE = "DEEP_ARCHIVE"
    INTELLIGENT_TIERING = "INTELLIGENT_TIERING"


class S3StateTransition(BaseModel):
    """Represents a single state transition for an S3 bucket.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: S3BucketState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class S3BucketResource(Resource):
    """S3 Bucket resource with bucket-specific attributes.

    Extends the base Resource class with S3-specific fields including
    storage class, versioning, encryption, and storage metrics.

    Attributes:
        bucket_name: Unique name of the S3 bucket.
        bucket_arn: ARN of the S3 bucket.
        storage_class: Default storage class for objects.
        versioning_enabled: Whether versioning is enabled.
        encryption_enabled: Whether server-side encryption is enabled.
        storage_bytes: Total storage in bytes.
        object_count: Number of objects in the bucket.
        data_transfer_gb: Estimated monthly data transfer out to the internet in GB.
        retrieval_gb: Estimated GB read from a cold storage class per month.
        retrieval_speed: How ``GLACIER`` data is retrieved: ``standard`` or ``bulk``.
        access_tiers: Share of an ``INTELLIGENT_TIERING`` bucket's data in each access
            tier. Empty when all of it is in Frequent Access.
        s3_state: Current S3 bucket state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(default="s3", description="Always 's3' for S3 buckets")
    bucket_name: str = Field(..., description="S3 bucket name")
    bucket_arn: str = Field(..., description="ARN of the S3 bucket")
    storage_class: S3StorageClass = Field(
        default=S3StorageClass.STANDARD,
        description="Default storage class",
    )
    versioning_enabled: bool = Field(default=False, description="Whether versioning is enabled")
    encryption_enabled: bool = Field(
        default=True, description="Whether server-side encryption is enabled"
    )
    storage_bytes: int = Field(default=0, ge=0, description="Total storage in bytes")
    object_count: int = Field(default=0, ge=0, description="Number of objects in the bucket")
    data_transfer_gb: float = Field(
        default=0.0,
        ge=0,
        description="Estimated monthly data transfer out to the internet in GB",
    )
    retrieval_gb: float = Field(
        default=0.0, ge=0, description="Estimated GB read from a cold storage class per month"
    )
    retrieval_speed: str = Field(
        default="standard", description="GLACIER retrieval speed: standard or bulk"
    )
    access_tiers: tuple[tuple[str, float], ...] = Field(
        default=(), description="Share of the data in each Intelligent-Tiering access tier"
    )
    s3_state: S3BucketState = Field(
        default=S3BucketState.CREATING,
        description="S3 bucket state",
    )
    state_transitions: list[S3StateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== SQS Models ==========


class SQSQueueState(StrEnum):
    """Valid states for SQS queues.

    Reference: AWS SQS queue states
    https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-queue-message-identifiers.html
    """

    CREATING = "creating"
    ACTIVE = "active"
    DELETING = "deleting"
    DELETED = "deleted"


class SQSStateTransition(BaseModel):
    """Represents a single state transition for an SQS queue.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: SQSQueueState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class SQSQueueResource(Resource):
    """SQS Queue resource with queue-specific attributes.

    Extends the base Resource class with SQS-specific fields including
    queue configuration, FIFO settings, and state transition history.

    Attributes:
        queue_name: Name of the SQS queue.
        queue_arn: ARN of the SQS queue.
        queue_url: URL of the SQS queue.
        fifo_queue: Whether this is a FIFO queue.
        content_based_deduplication: Whether content-based deduplication is enabled.
        visibility_timeout_seconds: Default visibility timeout in seconds.
        message_retention_seconds: Message retention period in seconds.
        delay_seconds: Default delay for messages in seconds.
        monthly_requests: Estimated monthly API requests for cost calculation.
        sqs_state: Current SQS queue state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(default="sqs", description="Always 'sqs' for SQS queues")
    queue_name: str = Field(..., description="SQS queue name")
    queue_arn: str = Field(..., description="ARN of the SQS queue")
    queue_url: str = Field(..., description="URL of the SQS queue")
    fifo_queue: bool = Field(default=False, description="Whether this is a FIFO queue")
    content_based_deduplication: bool = Field(
        default=False, description="Whether content-based deduplication is enabled"
    )
    visibility_timeout_seconds: int = Field(
        default=30, ge=0, le=43200, description="Default visibility timeout in seconds"
    )
    message_retention_seconds: int = Field(
        default=345600, ge=60, le=1209600, description="Message retention period in seconds"
    )
    delay_seconds: int = Field(
        default=0, ge=0, le=900, description="Default delay for messages in seconds"
    )
    monthly_requests: int = Field(
        default=1000000, ge=0, description="Estimated monthly API requests"
    )
    sqs_state: SQSQueueState = Field(
        default=SQSQueueState.CREATING,
        description="SQS queue state",
    )
    state_transitions: list[SQSStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== SNS Models ==========


class SNSTopicState(StrEnum):
    """Valid states for SNS topics.

    Reference: AWS SNS topic states
    https://docs.aws.amazon.com/sns/latest/dg/sns-topic-attributes.html
    """

    CREATING = "creating"
    ACTIVE = "active"
    DELETING = "deleting"
    DELETED = "deleted"


class SNSStateTransition(BaseModel):
    """Represents a single state transition for an SNS topic.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: SNSTopicState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class SNSTopicResource(Resource):
    """SNS Topic resource with topic-specific attributes.

    Extends the base Resource class with SNS-specific fields including
    topic name, ARN, FIFO settings, and notification tracking.

    Attributes:
        topic_name: Name of the SNS topic.
        topic_arn: ARN of the SNS topic.
        display_name: Display name for SMS subscriptions.
        fifo_topic: Whether this is a FIFO topic.
        content_based_deduplication: Whether content-based deduplication is enabled.
        kms_master_key_id: KMS key ID for server-side encryption.
        monthly_notifications: Estimated monthly notifications for cost calculation.
        sns_state: Current SNS topic state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(default="sns", description="Always 'sns' for SNS topics")
    topic_name: str = Field(..., description="SNS topic name")
    topic_arn: str = Field(..., description="ARN of the SNS topic")
    display_name: str = Field(default="", description="Display name for SMS subscriptions")
    fifo_topic: bool = Field(default=False, description="Whether this is a FIFO topic")
    content_based_deduplication: bool = Field(
        default=False, description="Whether content-based deduplication is enabled"
    )
    kms_master_key_id: str | None = Field(
        default=None, description="KMS key ID for server-side encryption"
    )
    monthly_notifications: int = Field(
        default=100000, ge=0, description="Estimated monthly notifications for cost calculation"
    )
    sns_state: SNSTopicState = Field(
        default=SNSTopicState.CREATING,
        description="SNS topic state",
    )
    state_transitions: list[SNSStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== NAT Gateway Models ==========


class NATGatewayState(StrEnum):
    """Valid states for NAT Gateways.

    Reference: AWS NAT Gateway states
    https://docs.aws.amazon.com/vpc/latest/userguide/vpc-nat-gateway.html
    """

    PENDING = "pending"
    AVAILABLE = "available"
    DELETING = "deleting"
    DELETED = "deleted"
    FAILED = "failed"


class NATGatewayStateTransition(BaseModel):
    """Represents a single state transition for a NAT Gateway.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: NATGatewayState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


# Connectivity type for NAT Gateway
NATGatewayConnectivityType = Literal["public", "private"]


# ========== Amazon VPC Models ==========


class VPCResourceState(StrEnum):
    """Lifecycle states shared by the resources Amazon VPC bills.

    Interface endpoints, Transit Gateways and their attachments all report these:
    https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_TransitGatewayVpcAttachment.html
    An Elastic IP address has no published state, so its allocation uses the same ones.
    """

    PENDING = "pending"
    AVAILABLE = "available"
    DELETING = "deleting"
    DELETED = "deleted"


class VPCStateTransition(BaseModel):
    """One state transition of an Amazon VPC resource.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: VPCResourceState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


#: Whether a public IPv4 address is attached to something; AWS meters the two separately.
PublicIPv4Status = Literal["in_use", "idle"]


class PublicIPv4AddressResource(Resource):
    """A public IPv4 address, modelled as an Elastic IP address.

    It stands on its own: no instance, NAT gateway or load balancer refers to it, and none of
    them creates one.

    Attributes:
        allocation_id: Elastic IP allocation ID.
        public_ipv4_arn: ARN of the Elastic IP address.
        address_status: ``in_use`` or ``idle``.
        vpc_state: Current lifecycle state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="public_ipv4", description="Always 'public_ipv4' for public IPv4 addresses"
    )
    allocation_id: str = Field(..., description="Elastic IP allocation ID")
    public_ipv4_arn: str = Field(..., description="ARN of the Elastic IP address")
    address_status: PublicIPv4Status = Field(
        default="in_use", description="Whether the address is in use or idle"
    )
    vpc_state: VPCResourceState = Field(
        default=VPCResourceState.PENDING, description="Lifecycle state"
    )
    state_transitions: list[VPCStateTransition] = Field(
        default_factory=list, description="History of state transitions"
    )


class VPCEndpointResource(Resource):
    """An interface VPC endpoint (AWS PrivateLink).

    Attributes:
        vpc_endpoint_id: Endpoint ID.
        vpc_endpoint_arn: ARN of the endpoint.
        vpc_id: VPC the endpoint is in.
        endpoint_service: Full name of the service it reaches, e.g.
            ``com.amazonaws.us-east-1.secretsmanager``.
        availability_zone_count: Zones it has a network interface in, each billed hourly.
        gb_per_hour: GB it processes each hour.
        vpc_state: Current lifecycle state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="vpc_endpoint", description="Always 'vpc_endpoint' for interface endpoints"
    )
    vpc_endpoint_id: str = Field(..., description="VPC endpoint ID")
    vpc_endpoint_arn: str = Field(..., description="ARN of the VPC endpoint")
    vpc_id: str = Field(..., description="ID of the VPC")
    endpoint_service: str = Field(..., description="Name of the service the endpoint reaches")
    availability_zone_count: int = Field(
        default=1, ge=1, description="Availability Zones the endpoint has an interface in"
    )
    gb_per_hour: float = Field(default=0.0, ge=0, description="GB processed each hour")
    vpc_state: VPCResourceState = Field(
        default=VPCResourceState.PENDING, description="Lifecycle state"
    )
    state_transitions: list[VPCStateTransition] = Field(
        default_factory=list, description="History of state transitions"
    )


class TransitGatewayResource(Resource):
    """A Transit Gateway, which costs nothing itself: AWS bills its attachments.

    Attributes:
        transit_gateway_id: Transit Gateway ID.
        transit_gateway_arn: ARN of the Transit Gateway.
        transit_gateway_name: Name attachments refer to it by.
        vpc_state: Current lifecycle state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="transit_gateway", description="Always 'transit_gateway' for Transit Gateways"
    )
    transit_gateway_id: str = Field(..., description="Transit Gateway ID")
    transit_gateway_arn: str = Field(..., description="ARN of the Transit Gateway")
    transit_gateway_name: str = Field(..., description="Name of the Transit Gateway")
    vpc_state: VPCResourceState = Field(
        default=VPCResourceState.PENDING, description="Lifecycle state"
    )
    state_transitions: list[VPCStateTransition] = Field(
        default_factory=list, description="History of state transitions"
    )


class TransitGatewayAttachmentResource(Resource):
    """A VPC attached to a Transit Gateway.

    ``account_id`` is the account that owns the VPC. AWS bills that account the attachment
    hours and the data the VPC sends, whichever account owns the Transit Gateway:
    https://aws.amazon.com/transit-gateway/pricing/

    Attributes:
        transit_gateway_attachment_id: Attachment ID.
        transit_gateway_attachment_arn: ARN of the attachment.
        transit_gateway_id: Transit Gateway the VPC is attached to.
        transit_gateway_name: Name of that Transit Gateway.
        vpc_id: The attached VPC.
        gb_per_hour: GB the VPC sends into the Transit Gateway each hour.
        vpc_state: Current lifecycle state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="transit_gateway_attachment",
        description="Always 'transit_gateway_attachment' for Transit Gateway VPC attachments",
    )
    transit_gateway_attachment_id: str = Field(..., description="Attachment ID")
    transit_gateway_attachment_arn: str = Field(..., description="ARN of the attachment")
    transit_gateway_id: str = Field(..., description="Transit Gateway the VPC is attached to")
    transit_gateway_name: str = Field(..., description="Name of that Transit Gateway")
    vpc_id: str = Field(..., description="ID of the attached VPC")
    gb_per_hour: float = Field(default=0.0, ge=0, description="GB the VPC sends each hour")
    vpc_state: VPCResourceState = Field(
        default=VPCResourceState.PENDING, description="Lifecycle state"
    )
    state_transitions: list[VPCStateTransition] = Field(
        default_factory=list, description="History of state transitions"
    )


# ========== CloudWatch Logs Models ==========


class CloudWatchLogsState(StrEnum):
    """Valid states for CloudWatch Logs log groups.

    Reference: AWS CloudWatch Logs log group states
    https://docs.aws.amazon.com/AmazonCloudWatchLogs/latest/APIReference/API_LogGroup.html
    """

    CREATING = "creating"
    ACTIVE = "active"
    DELETING = "deleting"
    DELETED = "deleted"


class CloudWatchLogsStateTransition(BaseModel):
    """Represents a single state transition for a CloudWatch Logs log group.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: CloudWatchLogsState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


# Valid retention days for CloudWatch Logs
CloudWatchLogsRetentionDays = Literal[
    1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1827, 3653
]


class CloudWatchLogsResource(Resource):
    """CloudWatch Logs Log Group resource with log group-specific attributes.

    Extends the base Resource class with CloudWatch Logs-specific fields including
    log group configuration, retention settings, and usage metrics for cost calculation.

    Attributes:
        log_group_name: Name of the CloudWatch Logs log group.
        log_group_arn: ARN of the CloudWatch Logs log group.
        retention_days: Log retention period in days (None means never expire).
        kms_key_id: KMS key ID for encryption (optional).
        stored_bytes: Total stored bytes for cost calculation.
        ingested_bytes_per_month: Estimated monthly log ingestion in bytes.
        logs_state: Current CloudWatch Logs log group state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="cloudwatchlogs",
        description="Always 'cloudwatchlogs' for CloudWatch Logs log groups",
    )
    log_group_name: str = Field(..., description="CloudWatch Logs log group name")
    log_group_arn: str = Field(..., description="ARN of the CloudWatch Logs log group")
    retention_days: int | None = Field(
        default=None,
        description="Log retention period in days (None means never expire)",
    )
    kms_key_id: str | None = Field(
        default=None,
        description="KMS key ID for encryption",
    )
    stored_bytes: int = Field(
        default=0,
        ge=0,
        description="Total stored bytes",
    )
    ingested_bytes_per_month: int = Field(
        default=0,
        ge=0,
        description="Estimated monthly log ingestion in bytes",
    )
    logs_state: CloudWatchLogsState = Field(
        default=CloudWatchLogsState.CREATING,
        description="CloudWatch Logs log group state",
    )
    state_transitions: list[CloudWatchLogsStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== CloudWatch Metrics, Alarms and Dashboards Models ==========


class CloudWatchState(StrEnum):
    """Lifecycle states shared by custom metric groups, alarms and dashboards.

    AWS reports no lifecycle state for any of them (an alarm's ``OK``/``ALARM`` value does not
    affect its price), so these only track whether the resource exists.
    """

    CREATING = "creating"
    ACTIVE = "active"
    DELETING = "deleting"
    DELETED = "deleted"


class CloudWatchStateTransition(BaseModel):
    """Represents a single state transition for a CloudWatch metric group, alarm or dashboard.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: CloudWatchState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


#: How often an alarm is evaluated, or that it combines other alarms.
CloudWatchAlarmType = Literal["standard", "high_resolution", "composite"]


class CloudWatchMetricGroupResource(Resource):
    """Custom metrics published to one namespace, with the API requests made for them.

    AWS has no such resource: it bills metrics and requests per account and region. The group
    is what a scenario creates and deletes, and its ID appears in the ground truth only.

    Attributes:
        metric_namespace: Namespace the metrics are published to.
        metric_count: Custom metrics, counting each unique set of dimensions.
        monthly_requests: PutMetricData requests per month.
        monthly_metrics_requested: Metrics requested through GetMetricData per month.
        cloudwatch_state: Current lifecycle state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="cloudwatch_metrics",
        description="Always 'cloudwatch_metrics' for custom metric groups",
    )
    metric_namespace: str = Field(..., description="Namespace the metrics are published to")
    metric_count: int = Field(default=10, ge=0, description="Number of custom metrics")
    monthly_requests: int = Field(default=0, ge=0, description="PutMetricData requests per month")
    monthly_metrics_requested: int = Field(
        default=0, ge=0, description="Metrics requested through GetMetricData per month"
    )
    cloudwatch_state: CloudWatchState = Field(
        default=CloudWatchState.CREATING, description="Lifecycle state"
    )
    state_transitions: list[CloudWatchStateTransition] = Field(
        default_factory=list, description="Ordered list of state transitions"
    )


class CloudWatchAlarmResource(Resource):
    """CloudWatch alarm.

    Attributes:
        alarm_name: Name of the alarm.
        alarm_type: Standard or high resolution, or composite.
        metric_count: Metrics the alarm evaluates, each billed as one alarm. A composite
            alarm is billed once whatever it combines, so it always has 1.
        cloudwatch_state: Current lifecycle state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="cloudwatch_alarm",
        description="Always 'cloudwatch_alarm' for CloudWatch alarms",
    )
    alarm_name: str = Field(..., description="CloudWatch alarm name")
    alarm_type: CloudWatchAlarmType = Field(default="standard", description="Kind of alarm")
    metric_count: int = Field(default=1, ge=1, description="Metrics the alarm evaluates")
    cloudwatch_state: CloudWatchState = Field(
        default=CloudWatchState.CREATING, description="Lifecycle state"
    )
    state_transitions: list[CloudWatchStateTransition] = Field(
        default_factory=list, description="Ordered list of state transitions"
    )


class CloudWatchDashboardResource(Resource):
    """CloudWatch dashboard. Dashboards are global, so ``region`` is empty.

    Attributes:
        dashboard_name: Name of the dashboard.
        metric_count: Metrics the dashboard shows, which decides its usage type.
        cloudwatch_state: Current lifecycle state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="cloudwatch_dashboard",
        description="Always 'cloudwatch_dashboard' for CloudWatch dashboards",
    )
    dashboard_name: str = Field(..., description="CloudWatch dashboard name")
    metric_count: int = Field(default=100, ge=0, description="Metrics the dashboard shows")
    cloudwatch_state: CloudWatchState = Field(
        default=CloudWatchState.CREATING, description="Lifecycle state"
    )
    state_transitions: list[CloudWatchStateTransition] = Field(
        default_factory=list, description="Ordered list of state transitions"
    )


class NATGatewayResource(Resource):
    """NAT Gateway resource with NAT Gateway-specific attributes.

    Extends the base Resource class with NAT Gateway-specific fields including
    VPC and subnet configuration, connectivity type, and data processing metrics.

    Attributes:
        nat_gateway_id: Unique identifier for the NAT Gateway.
        nat_gateway_arn: ARN of the NAT Gateway.
        vpc_id: ID of the VPC containing the NAT Gateway.
        subnet_id: ID of the subnet containing the NAT Gateway.
        connectivity_type: Connectivity type (public or private).
        elastic_ip_allocation_id: Allocation ID for the Elastic IP (public only).
        data_processed_gb: Amount of data processed in GB for cost calculation.
        nat_state: Current NAT Gateway state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="natgateway", description="Always 'natgateway' for NAT Gateways"
    )
    nat_gateway_id: str = Field(..., description="NAT Gateway ID")
    nat_gateway_arn: str = Field(..., description="ARN of the NAT Gateway")
    vpc_id: str = Field(..., description="ID of the VPC")
    subnet_id: str = Field(..., description="ID of the subnet")
    connectivity_type: NATGatewayConnectivityType = Field(
        default="public",
        description="Connectivity type (public or private)",
    )
    elastic_ip_allocation_id: str | None = Field(
        default=None,
        description="Allocation ID for the Elastic IP (public NAT Gateway only)",
    )
    data_processed_gb: float = Field(
        default=0.0,
        ge=0,
        description="Amount of data processed in GB",
    )
    nat_state: NATGatewayState = Field(
        default=NATGatewayState.PENDING,
        description="NAT Gateway state",
    )
    state_transitions: list[NATGatewayStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== KMS Models ==========


class KMSKeyState(StrEnum):
    """Valid states for KMS keys.

    Reference: AWS KMS key states
    https://docs.aws.amazon.com/kms/latest/developerguide/key-state.html
    """

    CREATING = "Creating"
    ENABLED = "Enabled"
    DISABLED = "Disabled"
    PENDING_DELETION = "PendingDeletion"
    DELETED = "Deleted"


# Valid KMS key specs
KMSKeySpec = Literal["SYMMETRIC_DEFAULT", "RSA_2048", "RSA_4096", "ECC_NIST_P256"]

# Valid KMS key usage types
KMSKeyUsage = Literal["ENCRYPT_DECRYPT", "SIGN_VERIFY"]

# Valid KMS key managers: CUSTOMER (customer managed keys, billed monthly) or
# AWS (AWS managed keys, request charges only; cannot be disabled or deleted).
KMSKeyManager = Literal["CUSTOMER", "AWS"]


class KMSStateTransition(BaseModel):
    """Represents a single state transition for a KMS key.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: KMSKeyState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class KMSKeyResource(Resource):
    """KMS Key resource with key-specific attributes.

    Extends the base Resource class with KMS-specific fields including
    key specification, usage type, and state transition history for
    accurate cost calculation.

    Attributes:
        key_id: Unique identifier for the KMS key.
        key_arn: ARN of the KMS key.
        alias: Optional alias for the key (e.g., alias/my-key).
        key_spec: Key specification (SYMMETRIC_DEFAULT, RSA_2048, RSA_4096, ECC_NIST_P256).
        key_usage: Key usage type (ENCRYPT_DECRYPT, SIGN_VERIFY).
        key_manager: Key manager (CUSTOMER or AWS). AWS managed keys have no monthly fee.
        monthly_requests: Estimated monthly API requests for cost calculation.
        kms_state: Current KMS key state.
        state_transitions: Ordered list of state transitions for audit trail.
        deletion_date: Scheduled deletion date (if in PENDING_DELETION state).
        description: Optional description of the key.
    """

    resource_type: str = Field(default="kms", description="Always 'kms' for KMS keys")
    key_id: str = Field(..., description="KMS key ID")
    key_arn: str = Field(..., description="ARN of the KMS key")
    alias: str | None = Field(default=None, description="Optional alias for the key")
    key_spec: KMSKeySpec = Field(
        default="SYMMETRIC_DEFAULT",
        description="Key specification (SYMMETRIC_DEFAULT, RSA_2048, RSA_4096, ECC_NIST_P256)",
    )
    key_usage: KMSKeyUsage = Field(
        default="ENCRYPT_DECRYPT",
        description="Key usage type (ENCRYPT_DECRYPT, SIGN_VERIFY)",
    )
    key_manager: KMSKeyManager = Field(
        default="CUSTOMER",
        description="Key manager: CUSTOMER (monthly fee) or AWS (requests only)",
    )
    monthly_requests: int = Field(
        default=10000,
        ge=0,
        description="Estimated monthly API requests for cost calculation",
    )
    kms_state: KMSKeyState = Field(
        default=KMSKeyState.CREATING,
        description="KMS key state",
    )
    state_transitions: list[KMSStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )
    deletion_date: datetime | None = Field(
        default=None,
        description="Scheduled deletion date (if in PENDING_DELETION state)",
    )
    description: str = Field(default="", description="Optional description of the key")


# ========== API Gateway Models ==========


class APIGatewayState(StrEnum):
    """Valid states for API Gateway APIs.

    Reference: AWS API Gateway states
    https://docs.aws.amazon.com/apigateway/latest/developerguide/apigateway-rest-api.html
    """

    CREATING = "CREATING"
    ACTIVE = "ACTIVE"
    UPDATING = "UPDATING"
    DELETING = "DELETING"
    DELETED = "DELETED"


class APIGatewayStateTransition(BaseModel):
    """Represents a single state transition for an API Gateway API.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: APIGatewayState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


# API Gateway types
APIGatewayType = Literal["REST", "HTTP", "WEBSOCKET"]

# API Gateway endpoint types
APIGatewayEndpointType = Literal["REGIONAL", "EDGE", "PRIVATE"]


class APIGatewayResource(Resource):
    """API Gateway resource with API-specific attributes.

    Extends the base Resource class with API Gateway-specific fields including
    API type, endpoint configuration, and request metrics for cost calculation.

    Attributes:
        api_id: Unique identifier for the API Gateway API.
        api_arn: ARN of the API Gateway API.
        api_name: Name of the API Gateway API.
        api_type: Type of API (REST, HTTP, WEBSOCKET).
        endpoint_type: Endpoint configuration type (REGIONAL, EDGE, PRIVATE).
        monthly_requests: Estimated monthly requests for cost calculation.
        api_state: Current API Gateway state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="apigateway", description="Always 'apigateway' for API Gateway APIs"
    )
    api_id: str = Field(..., description="API Gateway API ID")
    api_arn: str = Field(..., description="ARN of the API Gateway API")
    api_name: str = Field(..., description="Name of the API Gateway API")
    api_type: APIGatewayType = Field(
        default="REST",
        description="Type of API (REST, HTTP, WEBSOCKET)",
    )
    endpoint_type: APIGatewayEndpointType = Field(
        default="REGIONAL",
        description="Endpoint configuration type (REGIONAL, EDGE, PRIVATE)",
    )
    monthly_requests: int = Field(
        default=1000000, ge=0, description="Estimated monthly requests for cost calculation"
    )
    api_state: APIGatewayState = Field(
        default=APIGatewayState.CREATING,
        description="API Gateway state",
    )
    state_transitions: list[APIGatewayStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== CloudFront Models ==========


class CloudFrontState(StrEnum):
    """Valid states for CloudFront distributions.

    Reference: AWS CloudFront distribution states
    https://docs.aws.amazon.com/cloudfront/latest/APIReference/API_Distribution.html
    """

    DEPLOYING = "Deploying"
    DEPLOYED = "Deployed"
    DISABLING = "Disabling"
    DISABLED = "Disabled"
    DELETING = "Deleting"
    DELETED = "Deleted"


class CloudFrontStateTransition(BaseModel):
    """Represents a single state transition for a CloudFront distribution.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: CloudFrontState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


# Price class for CloudFront distributions
CloudFrontPriceClass = Literal["PriceClass_All", "PriceClass_200", "PriceClass_100"]


class CloudFrontDistributionResource(Resource):
    """CloudFront Distribution resource with distribution-specific attributes.

    Extends the base Resource class with CloudFront-specific fields including
    distribution configuration, origin settings, and usage metrics for cost calculation.

    Attributes:
        distribution_id: Unique identifier for the CloudFront distribution.
        distribution_arn: ARN of the CloudFront distribution.
        domain_name: The CloudFront domain name (e.g., d111111abcdef8.cloudfront.net).
        origin_domain: Domain name of the origin server.
        price_class: Price class for the distribution (determines edge location coverage).
        enabled: Whether the distribution is enabled.
        http_version: HTTP version to use (http1.1, http2, http2and3, http3).
        default_root_object: Default root object (e.g., index.html).
        monthly_requests: Estimated monthly requests for cost calculation.
        data_transfer_gb: Estimated monthly data transfer in GB for cost calculation.
        cloudfront_state: Current CloudFront distribution state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="cloudfront", description="Always 'cloudfront' for CloudFront distributions"
    )
    distribution_id: str = Field(..., description="CloudFront distribution ID")
    distribution_arn: str = Field(..., description="ARN of the CloudFront distribution")
    domain_name: str = Field(..., description="CloudFront domain name")
    origin_domain: str = Field(..., description="Domain name of the origin server")
    price_class: CloudFrontPriceClass = Field(
        default="PriceClass_All",
        description="Price class (PriceClass_All, PriceClass_200, PriceClass_100)",
    )
    enabled: bool = Field(default=True, description="Whether the distribution is enabled")
    http_version: str = Field(default="http2", description="HTTP version to use")
    default_root_object: str = Field(default="index.html", description="Default root object")
    monthly_requests: int = Field(default=1000000, ge=0, description="Estimated monthly requests")
    data_transfer_gb: float = Field(
        default=100.0, ge=0, description="Estimated monthly data transfer in GB"
    )
    cloudfront_state: CloudFrontState = Field(
        default=CloudFrontState.DEPLOYING,
        description="CloudFront distribution state",
    )
    state_transitions: list[CloudFrontStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== Secrets Manager Models ==========


class SecretsManagerState(StrEnum):
    """Valid states for Secrets Manager secrets.

    Reference: AWS Secrets Manager secret states
    https://docs.aws.amazon.com/secretsmanager/latest/userguide/manage_retrieve-secret.html
    """

    CREATING = "creating"
    ACTIVE = "active"
    DELETING = "deleting"
    DELETED = "deleted"


class SecretsManagerStateTransition(BaseModel):
    """Represents a single state transition for a Secrets Manager secret.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: SecretsManagerState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class SecretsManagerResource(Resource):
    """Secrets Manager Secret resource with secret-specific attributes.

    Extends the base Resource class with Secrets Manager-specific fields
    including secret configuration, rotation settings, and API call tracking.

    Attributes:
        secret_id: Unique identifier for the secret.
        secret_arn: ARN of the secret.
        secret_name: Name of the secret.
        kms_key_id: KMS key ID for encryption (optional, uses default if not specified).
        rotation_enabled: Whether automatic rotation is enabled.
        monthly_api_calls: Estimated monthly API calls for cost calculation.
        secrets_state: Current Secrets Manager secret state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="secretsmanager", description="Always 'secretsmanager' for Secrets Manager secrets"
    )
    secret_id: str = Field(..., description="Secrets Manager secret ID")
    secret_arn: str = Field(..., description="ARN of the secret")
    secret_name: str = Field(..., description="Name of the secret")
    kms_key_id: str | None = Field(
        default=None,
        description="KMS key ID for encryption (uses default if not specified)",
    )
    rotation_enabled: bool = Field(
        default=False,
        description="Whether automatic rotation is enabled",
    )
    monthly_api_calls: int = Field(
        default=10000,
        ge=0,
        description="Estimated monthly API calls for cost calculation",
    )
    secrets_state: SecretsManagerState = Field(
        default=SecretsManagerState.CREATING,
        description="Secrets Manager secret state",
    )
    state_transitions: list[SecretsManagerStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== Amazon Bedrock Models ==========


class BedrockState(StrEnum):
    """Valid states for Amazon Bedrock model endpoint resources."""

    CREATING = "creating"
    ACTIVE = "active"
    DELETING = "deleting"
    DELETED = "deleted"


class BedrockStateTransition(BaseModel):
    """Represents a single state transition for a Bedrock endpoint resource.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: BedrockState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class BedrockResource(Resource):
    """Amazon Bedrock Model Endpoint / Application resource.

    Tracks foundation model inference configuration and hourly token throughput.

    Attributes:
        endpoint_name: Name of the application endpoint.
        endpoint_arn: ARN of the endpoint or model invocation identity.
        provider: Foundation model provider (e.g. 'Amazon', 'Anthropic', 'Meta').
        model_id: Model identifier (e.g. 'Nova 2.0 Lite', 'Claude 3 Haiku').
        tier: Pricing tier ('standard', 'batch', 'global_standard', 'global_batch').
        hourly_input_tokens: Hourly rate of prompt / input tokens.
        hourly_output_tokens: Hourly rate of completion / output tokens.
        hourly_cache_read_tokens: Hourly rate of prompt cache read tokens.
        hourly_cache_write_tokens: Hourly rate of prompt cache write tokens.
        iam_principal: ARN of the IAM principal that calls the model, or ``None``
            when the scenario names no caller.
        bedrock_state: Current state of the Bedrock endpoint.
        state_transitions: History of state transitions.
    """

    resource_type: str = Field(
        default="bedrock", description="Always 'bedrock' for Amazon Bedrock resources"
    )
    endpoint_name: str = Field(..., description="Endpoint or application name")
    endpoint_arn: str = Field(..., description="ARN of the Bedrock endpoint")
    provider: str = Field(default="Amazon", description="Model provider")
    model_id: str = Field(default="Nova 2.0 Lite", description="Model identifier")
    tier: str = Field(default="standard", description="Pricing tier")
    hourly_input_tokens: int = Field(
        default=100000,
        ge=0,
        description="Hourly input / prompt tokens",
    )
    hourly_output_tokens: int = Field(
        default=20000,
        ge=0,
        description="Hourly output / generation tokens",
    )
    hourly_cache_read_tokens: int = Field(
        default=0,
        ge=0,
        description="Hourly prompt cache read tokens",
    )
    hourly_cache_write_tokens: int = Field(
        default=0,
        ge=0,
        description="Hourly prompt cache write tokens",
    )
    iam_principal: str | None = Field(
        default=None,
        description="ARN of the IAM principal that calls the model",
    )
    bedrock_state: BedrockState = Field(
        default=BedrockState.CREATING,
        description="Bedrock endpoint state",
    )
    state_transitions: list[BedrockStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )


# ========== Amazon SageMaker Models ==========


class SageMakerState(StrEnum):
    """Valid states for Amazon SageMaker resources, spelled as the SageMaker API does.

    Endpoints, notebook instances and jobs share one enum: their states overlap,
    and each resource type only ever reaches its own.
    """

    CREATING = "Creating"
    PENDING = "Pending"
    IN_SERVICE = "InService"
    UPDATING = "Updating"
    STOPPING = "Stopping"
    STOPPED = "Stopped"
    DELETING = "Deleting"
    DELETED = "Deleted"
    # Jobs only.
    STARTING = "Starting"
    IN_PROGRESS = "InProgress"
    COMPLETED = "Completed"


class SageMakerStateTransition(BaseModel):
    """Represents a single state transition for a SageMaker resource.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: SageMakerState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


#: What a SageMaker instance hour is for. AWS prices each use separately, and the
#: pricing file names them the same way (``<use>_hourly_price``).
SageMakerUse = Literal["inference", "notebook", "training", "processing", "transform"]

#: The uses that are jobs: they end on their own.
SageMakerJobType = Literal["training", "processing", "transform"]


class _SageMakerInstances(BaseModel):
    """What SageMaker endpoints, notebook instances and jobs have in common.

    Not a :class:`Resource` itself, so every ``Resource`` subclass stays a real
    resource type.

    Attributes:
        instance_type: ML instance type (e.g. 'ml.m5.xlarge').
        instance_count: Number of instances that bill while the resource runs.
        sagemaker_state: Current state of the resource.
        state_transitions: History of state transitions.
    """

    instance_type: str = Field(default="ml.m5.xlarge", description="ML instance type")
    instance_count: int = Field(default=1, ge=1, description="Number of instances")
    sagemaker_state: SageMakerState = Field(
        default=SageMakerState.CREATING, description="SageMaker resource state"
    )
    state_transitions: list[SageMakerStateTransition] = Field(
        default_factory=list,
        description="History of state transitions",
    )

    @property
    def use(self) -> SageMakerUse:
        """What the instance hours are for, which selects their price."""
        raise NotImplementedError


class SageMakerEndpointResource(_SageMakerInstances, Resource):
    """Amazon SageMaker real-time inference endpoint.

    Attributes:
        endpoint_name: Name of the endpoint.
    """

    resource_type: str = Field(
        default="sagemaker_endpoint", description="Always 'sagemaker_endpoint'"
    )
    endpoint_name: str = Field(..., description="Endpoint name")

    @property
    def use(self) -> SageMakerUse:
        """Endpoint hours are inference hours."""
        return "inference"


class SageMakerNotebookResource(_SageMakerInstances, Resource):
    """Amazon SageMaker notebook instance.

    Attributes:
        notebook_name: Name of the notebook instance.
    """

    resource_type: str = Field(
        default="sagemaker_notebook", description="Always 'sagemaker_notebook'"
    )
    instance_type: str = Field(default="ml.t3.medium", description="ML instance type")
    notebook_name: str = Field(..., description="Notebook instance name")

    @property
    def use(self) -> SageMakerUse:
        """Notebook hours have their own price."""
        return "notebook"


class SageMakerJobResource(_SageMakerInstances, Resource):
    """Amazon SageMaker training, processing or batch transform job.

    Attributes:
        job_name: Name of the job.
        job_type: Which kind of job this is.
        duration_hours: Hours the job runs before it completes.
    """

    resource_type: str = Field(default="sagemaker_job", description="Always 'sagemaker_job'")
    job_name: str = Field(..., description="Job name")
    job_type: SageMakerJobType = Field(default="training", description="Kind of job")
    duration_hours: int = Field(..., ge=1, description="Hours the job runs before it completes")

    @property
    def use(self) -> SageMakerUse:
        """A job's hours are priced by its kind."""
        return self.job_type


#: Any SageMaker resource that bills instance hours. Works with ``isinstance``.
SageMakerResource = SageMakerEndpointResource | SageMakerNotebookResource | SageMakerJobResource


# ========== Amazon Athena Models ==========

#: Smallest capacity reservation Athena sells, in data processing units (DPUs).
ATHENA_MIN_RESERVED_DPUS = 4

#: Step between the DPU counts an Athena capacity reservation may have.
ATHENA_RESERVED_DPU_STEP = 4


class AthenaWorkgroupState(StrEnum):
    """Valid states for Athena workgroups."""

    CREATING = "creating"
    ACTIVE = "active"
    DELETING = "deleting"
    DELETED = "deleted"


class AthenaWorkgroupStateTransition(BaseModel):
    """Represents a single state transition for an Athena workgroup.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: AthenaWorkgroupState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class AthenaWorkgroupResource(Resource):
    """Athena workgroup, which bills the data its SQL queries scan.

    Attributes:
        workgroup_name: Name of the workgroup.
        workgroup_arn: ARN of the workgroup.
        monthly_tb_scanned: Terabytes its queries scan in a 730-hour month.
        workgroup_state: Current workgroup state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="athena_workgroup", description="Always 'athena_workgroup' for Athena workgroups"
    )
    workgroup_name: str = Field(..., description="Athena workgroup name")
    workgroup_arn: str = Field(..., description="ARN of the Athena workgroup")
    monthly_tb_scanned: float = Field(
        default=1.0, ge=0, allow_inf_nan=False, description="Terabytes scanned per month"
    )
    workgroup_state: AthenaWorkgroupState = Field(
        default=AthenaWorkgroupState.CREATING, description="Athena workgroup state"
    )
    state_transitions: list[AthenaWorkgroupStateTransition] = Field(
        default_factory=list, description="History of state transitions"
    )


class AthenaCapacityReservationState(StrEnum):
    """Valid states for Athena capacity reservations."""

    CREATING = "creating"
    ACTIVE = "active"
    DELETING = "deleting"
    DELETED = "deleted"


class AthenaCapacityReservationStateTransition(BaseModel):
    """Represents a single state transition for an Athena capacity reservation.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: AthenaCapacityReservationState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class AthenaCapacityReservationResource(Resource):
    """Athena capacity reservation, which bills its DPUs for every hour it is active.

    Attributes:
        reservation_name: Name of the capacity reservation.
        reservation_arn: ARN of the capacity reservation.
        dpus: Reserved data processing units, in the sizes AWS sells.
        reservation_state: Current reservation state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="athena_capacity_reservation",
        description="Always 'athena_capacity_reservation' for Athena capacity reservations",
    )
    reservation_name: str = Field(..., description="Athena capacity reservation name")
    reservation_arn: str = Field(..., description="ARN of the Athena capacity reservation")
    dpus: int = Field(
        default=ATHENA_MIN_RESERVED_DPUS,
        ge=ATHENA_MIN_RESERVED_DPUS,
        multiple_of=ATHENA_RESERVED_DPU_STEP,
        description="Reserved data processing units (DPUs)",
    )
    reservation_state: AthenaCapacityReservationState = Field(
        default=AthenaCapacityReservationState.CREATING,
        description="Athena capacity reservation state",
    )
    state_transitions: list[AthenaCapacityReservationStateTransition] = Field(
        default_factory=list, description="History of state transitions"
    )


# ========== AWS Glue Models ==========

#: Smallest Spark job, standard or Flex, in data processing units (DPUs).
GLUE_MIN_JOB_DPUS = 2

#: AWS bills every crawler run for at least this long.
GLUE_MIN_CRAWLER_MINUTES = 10

#: Hours between scheduled Glue runs: the divisors of a day, so every day runs alike.
GLUE_RUN_INTERVALS = (1, 2, 3, 4, 6, 8, 12, 24)


class GlueExecutionClass(StrEnum):
    """Execution classes of a Glue Spark job, which AWS prices separately."""

    STANDARD = "STANDARD"
    FLEX = "FLEX"


class GlueSchedule(BaseModel):
    """The daily schedule of a Glue job or crawler, and the run it has in progress.

    Runs start at ``start_hour_utc`` and every ``run_every_hours`` after it. Only the
    hours a run touches are billed, each for the minutes of the run that fall in it.

    Attributes:
        dpus: Data processing units each run uses.
        start_hour_utc: UTC hour of the day at which the first run starts.
        run_every_hours: Hours from one start to the next.
        run_minutes: Length of each run.
        active_run_dpus: DPUs of the run in progress, which an update does not change.
        active_run_minutes_left: Minutes of that run left at the start of the current hour.
    """

    dpus: int = Field(..., ge=1, description="Data processing units (DPUs) per run")
    start_hour_utc: int = Field(default=0, ge=0, le=23, description="UTC hour of the first run")
    run_every_hours: int = Field(default=24, ge=1, le=24, description="Hours between runs")
    run_minutes: int = Field(..., ge=1, le=1440, description="Length of each run in minutes")
    active_run_dpus: int = Field(default=0, ge=0, description="DPUs of the run in progress")
    active_run_minutes_left: int = Field(
        default=0, ge=0, description="Minutes the run in progress has left this hour and later"
    )

    @property
    def billed_dpu_minutes(self) -> int:
        """DPU-minutes the run in progress uses in the current hour."""
        return self.active_run_dpus * min(self.active_run_minutes_left, 60)

    def starts_at(self, hour: int) -> bool:
        """Whether a run is scheduled to start at a UTC hour of the day."""
        return (hour - self.start_hour_utc) % self.run_every_hours == 0


class GlueJobState(StrEnum):
    """Valid states for Glue jobs."""

    CREATING = "creating"
    ACTIVE = "active"
    DELETING = "deleting"
    DELETED = "deleted"


class GlueJobStateTransition(BaseModel):
    """Represents a single state transition for a Glue job.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: GlueJobState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class GlueJobResource(GlueSchedule, Resource):
    """Glue Spark ETL job, which bills DPU-hours only while a run is in progress.

    The schedule fields are described in :class:`GlueSchedule`.

    Attributes:
        job_name: Name of the job.
        job_arn: ARN of the job.
        execution_class: ``STANDARD``, or ``FLEX`` for AWS's cheaper spare capacity.
        active_run_class: Execution class of the run in progress.
        job_state: Current job state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(default="glue_job", description="Always 'glue_job' for Glue jobs")
    job_name: str = Field(..., description="Glue job name")
    job_arn: str = Field(..., description="ARN of the Glue job")
    execution_class: GlueExecutionClass = Field(
        default=GlueExecutionClass.STANDARD, description="STANDARD or FLEX"
    )
    dpus: int = Field(
        default=10, ge=GLUE_MIN_JOB_DPUS, description="Data processing units (DPUs) per run"
    )
    run_minutes: int = Field(default=60, ge=1, le=1440, description="Length of each run in minutes")
    active_run_class: GlueExecutionClass = Field(
        default=GlueExecutionClass.STANDARD, description="Execution class of the run in progress"
    )
    job_state: GlueJobState = Field(default=GlueJobState.CREATING, description="Glue job state")
    state_transitions: list[GlueJobStateTransition] = Field(
        default_factory=list, description="History of state transitions"
    )


class GlueCrawlerState(StrEnum):
    """Valid states for Glue crawlers."""

    CREATING = "creating"
    ACTIVE = "active"
    DELETING = "deleting"
    DELETED = "deleted"


class GlueCrawlerStateTransition(BaseModel):
    """Represents a single state transition for a Glue crawler.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: GlueCrawlerState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class GlueCrawlerResource(GlueSchedule, Resource):
    """Glue crawler, which bills DPU-hours only while a run is in progress.

    The schedule fields are described in :class:`GlueSchedule`.

    Attributes:
        crawler_name: Name of the crawler.
        crawler_arn: ARN of the crawler.
        crawler_state: Current crawler state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="glue_crawler", description="Always 'glue_crawler' for Glue crawlers"
    )
    crawler_name: str = Field(..., description="Glue crawler name")
    crawler_arn: str = Field(..., description="ARN of the Glue crawler")
    dpus: int = Field(default=2, ge=1, description="Data processing units (DPUs) per run")
    run_minutes: int = Field(
        default=GLUE_MIN_CRAWLER_MINUTES,
        ge=GLUE_MIN_CRAWLER_MINUTES,
        le=1440,
        description="Length of each run in minutes",
    )
    crawler_state: GlueCrawlerState = Field(
        default=GlueCrawlerState.CREATING, description="Glue crawler state"
    )
    state_transitions: list[GlueCrawlerStateTransition] = Field(
        default_factory=list, description="History of state transitions"
    )


class GlueCatalogState(StrEnum):
    """Valid states for Glue Data Catalogs."""

    CREATING = "creating"
    ACTIVE = "active"
    DELETING = "deleting"
    DELETED = "deleted"


class GlueCatalogStateTransition(BaseModel):
    """Represents a single state transition for a Glue Data Catalog.

    Attributes:
        state: The state transitioned to.
        timestamp: When the transition occurred.
    """

    state: GlueCatalogState = Field(..., description="Target state of the transition")
    timestamp: datetime = Field(..., description="When the transition occurred")


class GlueCatalogResource(Resource):
    """Glue Data Catalog of one account in one region.

    Attributes:
        catalog_arn: ARN of the Data Catalog.
        stored_objects: Tables, table versions, partitions and other objects stored.
        monthly_requests: Requests made to the catalog in a 730-hour month.
        catalog_state: Current catalog state.
        state_transitions: Ordered list of state transitions for audit trail.
    """

    resource_type: str = Field(
        default="glue_catalog", description="Always 'glue_catalog' for Glue Data Catalogs"
    )
    catalog_arn: str = Field(..., description="ARN of the Glue Data Catalog")
    stored_objects: int = Field(default=100_000, ge=0, description="Objects stored")
    monthly_requests: int = Field(default=1_000_000, ge=0, description="Requests per month")
    catalog_state: GlueCatalogState = Field(
        default=GlueCatalogState.CREATING, description="Glue Data Catalog state"
    )
    state_transitions: list[GlueCatalogStateTransition] = Field(
        default_factory=list, description="History of state transitions"
    )
