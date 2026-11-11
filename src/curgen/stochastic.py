"""Stochastic event planner for CURGen simulation.

This module generates a pre-computed timeline of stochastic events for
EC2, Lambda, EBS, DynamoDB, and RDS services, spread across the simulation
duration. The timeline is deterministic given a seeded random.Random instance.
"""

import random
from dataclasses import dataclass

from curgen.scenario import (
    StochasticDynamoDBCreateConfig,
    StochasticDynamoDBDeleteConfig,
    StochasticEBSCreateConfig,
    StochasticEBSDeleteConfig,
    StochasticEC2LaunchConfig,
    StochasticEC2LifecycleConfig,
    StochasticEventsConfig,
    StochasticLambdaCreateConfig,
    StochasticLambdaDeleteConfig,
    StochasticRDSCreateConfig,
    StochasticRDSDeleteConfig,
)


@dataclass(frozen=True)
class StochasticEvent:
    """A single stochastic event in the simulation timeline.

    Attributes:
        sim_seconds: Absolute simulation time in seconds when this event fires.
        action: Event action string (e.g., "launch", "terminate", "create_lambda").
        service: Service type ("ec2", "lambda", "ebs", "dynamodb", "rds").
        instance_type: EC2 instance type (launch events only).
        selector: Resource selector string (lifecycle/delete events).
        min_lifetime_hours: Minimum resource age for lifecycle/delete events.
        tags: Tags to apply (create events).
        region: Region override (None to use scenario default).
        runtime: Lambda runtime (create_lambda events).
        memory_mb: Lambda memory in MB (create_lambda events).
        volume_type: EBS volume type (create_ebs events).
        size_gb: EBS volume size in GB (create_ebs events).
        billing_mode: DynamoDB billing mode (create_dynamodb events).
        rcu: DynamoDB read capacity units (create_dynamodb events).
        wcu: DynamoDB write capacity units (create_dynamodb events).
        db_instance_class: RDS instance class (create_rds events).
        engine: RDS database engine (create_rds events).
        allocated_storage: RDS allocated storage in GB (create_rds events).
    """

    sim_seconds: int
    action: str
    service: str = "ec2"
    instance_type: str | None = None
    selector: str | None = None
    min_lifetime_hours: int = 0
    tags: dict[str, str] | None = None
    region: str | None = None
    # Lambda-specific
    runtime: str | None = None
    memory_mb: int | None = None
    # EBS-specific
    volume_type: str | None = None
    size_gb: int | None = None
    # DynamoDB-specific
    billing_mode: str | None = None
    rcu: int | None = None
    wcu: int | None = None
    # RDS-specific
    db_instance_class: str | None = None
    engine: str | None = None
    allocated_storage: int | None = None


class StochasticPlanner:
    """Pre-computes a deterministic timeline of stochastic events.

    The planner runs once at director initialization, before the SimPy
    simulation starts. It uses a seeded Random instance for full determinism.

    Args:
        config: The stochastic events configuration from the scenario.
        total_sim_seconds: Total simulation duration in seconds.
        rng: A seeded random.Random instance for deterministic generation.
    """

    def __init__(
        self,
        config: StochasticEventsConfig,
        total_sim_seconds: int,
        rng: random.Random,
    ) -> None:
        self.config = config
        self.total_sim_seconds = total_sim_seconds
        self.rng = rng

    def generate_timeline(self) -> list[StochasticEvent]:
        """Generate a sorted list of stochastic events across the simulation.

        For each day in the simulation, for each enabled action type, a random
        count of events is generated (uniform between rate_per_day min and max),
        each placed at a random second within that day.

        Returns:
            Sorted list of StochasticEvent, ordered by sim_seconds.
        """
        timeline: list[StochasticEvent] = []

        total_days = self.total_sim_seconds // 86400
        # Handle partial last day
        remaining_seconds = self.total_sim_seconds % 86400

        has_any_config = any(
            [
                self.config.ec2,
                self.config.lambda_,
                self.config.ebs,
                self.config.dynamodb,
                self.config.rds,
            ]
        )
        if not has_any_config:
            return timeline

        for day in range(total_days + (1 if remaining_seconds > 0 else 0)):
            day_start = day * 86400
            # For partial last day, limit the range
            if day == total_days and remaining_seconds > 0:
                day_seconds = remaining_seconds
            else:
                day_seconds = 86400

            # EC2 events
            self._generate_ec2_day_events(timeline, day_start, day_seconds)

            # Lambda events
            self._generate_lambda_day_events(timeline, day_start, day_seconds)

            # EBS events
            self._generate_ebs_day_events(timeline, day_start, day_seconds)

            # DynamoDB events
            self._generate_dynamodb_day_events(timeline, day_start, day_seconds)

            # RDS events
            self._generate_rds_day_events(timeline, day_start, day_seconds)

        timeline.sort(key=lambda e: e.sim_seconds)
        return timeline

    # =========================================================================
    # EC2 event generation
    # =========================================================================

    def _generate_ec2_day_events(
        self,
        timeline: list[StochasticEvent],
        day_start: int,
        day_seconds: int,
    ) -> None:
        """Generate all EC2 events for a single day."""
        ec2 = self.config.ec2
        if ec2 is None:
            return

        if ec2.launch is not None:
            self._generate_launch_events(timeline, ec2.launch, day_start, day_seconds)

        if ec2.terminate is not None:
            self._generate_lifecycle_events(
                timeline, ec2.terminate, "terminate", day_start, day_seconds
            )

        if ec2.stop is not None:
            self._generate_lifecycle_events(timeline, ec2.stop, "stop", day_start, day_seconds)

        if ec2.start is not None:
            self._generate_lifecycle_events(timeline, ec2.start, "start", day_start, day_seconds)

    def _generate_launch_events(
        self,
        timeline: list[StochasticEvent],
        config: StochasticEC2LaunchConfig,
        day_start: int,
        day_seconds: int,
    ) -> None:
        """Generate EC2 launch events for a single day."""
        count = self.rng.randint(config.rate_per_day[0], config.rate_per_day[1])
        for _ in range(count):
            offset = self.rng.randint(0, day_seconds - 1)
            sim_seconds = day_start + offset
            if sim_seconds >= self.total_sim_seconds:
                continue
            instance_type = self._weighted_choice(config)
            timeline.append(
                StochasticEvent(
                    sim_seconds=sim_seconds,
                    action="launch",
                    service="ec2",
                    instance_type=instance_type,
                    tags=dict(config.tags) if config.tags else None,
                    region=config.region,
                )
            )

    def _generate_lifecycle_events(
        self,
        timeline: list[StochasticEvent],
        config: StochasticEC2LifecycleConfig,
        action: str,
        day_start: int,
        day_seconds: int,
    ) -> None:
        """Generate EC2 lifecycle events (terminate, stop, start) for a single day."""
        count = self.rng.randint(config.rate_per_day[0], config.rate_per_day[1])
        for _ in range(count):
            offset = self.rng.randint(0, day_seconds - 1)
            sim_seconds = day_start + offset
            if sim_seconds >= self.total_sim_seconds:
                continue
            timeline.append(
                StochasticEvent(
                    sim_seconds=sim_seconds,
                    action=action,
                    service="ec2",
                    selector=config.selector,
                    min_lifetime_hours=config.min_lifetime_hours,
                )
            )

    def _weighted_choice(self, config: StochasticEC2LaunchConfig) -> str:
        """Select an instance type using weighted random choice.

        Args:
            config: Launch configuration with weighted instance types.

        Returns:
            Selected instance type string.
        """
        types = [w.type for w in config.instance_types]
        weights = [w.weight for w in config.instance_types]
        return self.rng.choices(types, weights=weights, k=1)[0]

    # =========================================================================
    # Lambda event generation
    # =========================================================================

    def _generate_lambda_day_events(
        self,
        timeline: list[StochasticEvent],
        day_start: int,
        day_seconds: int,
    ) -> None:
        """Generate all Lambda events for a single day."""
        lambda_cfg = self.config.lambda_
        if lambda_cfg is None:
            return

        if lambda_cfg.create is not None:
            self._generate_lambda_create_events(timeline, lambda_cfg.create, day_start, day_seconds)

        if lambda_cfg.delete is not None:
            self._generate_service_delete_events(
                timeline,
                lambda_cfg.delete,
                "delete_lambda",
                "lambda",
                day_start,
                day_seconds,
            )

    def _generate_lambda_create_events(
        self,
        timeline: list[StochasticEvent],
        config: StochasticLambdaCreateConfig,
        day_start: int,
        day_seconds: int,
    ) -> None:
        """Generate Lambda function creation events for a single day."""
        count = self.rng.randint(config.rate_per_day[0], config.rate_per_day[1])
        for _ in range(count):
            offset = self.rng.randint(0, day_seconds - 1)
            sim_seconds = day_start + offset
            if sim_seconds >= self.total_sim_seconds:
                continue
            runtime = self.rng.choice(config.runtimes)
            memory_mb = self.rng.randint(config.memory_range[0], config.memory_range[1])
            timeline.append(
                StochasticEvent(
                    sim_seconds=sim_seconds,
                    action="create_lambda",
                    service="lambda",
                    runtime=runtime,
                    memory_mb=memory_mb,
                    tags=dict(config.tags) if config.tags else None,
                )
            )

    # =========================================================================
    # EBS event generation
    # =========================================================================

    def _generate_ebs_day_events(
        self,
        timeline: list[StochasticEvent],
        day_start: int,
        day_seconds: int,
    ) -> None:
        """Generate all EBS events for a single day."""
        ebs_cfg = self.config.ebs
        if ebs_cfg is None:
            return

        if ebs_cfg.create is not None:
            self._generate_ebs_create_events(timeline, ebs_cfg.create, day_start, day_seconds)

        if ebs_cfg.delete is not None:
            self._generate_service_delete_events(
                timeline,
                ebs_cfg.delete,
                "delete_ebs",
                "ebs",
                day_start,
                day_seconds,
            )

    def _generate_ebs_create_events(
        self,
        timeline: list[StochasticEvent],
        config: StochasticEBSCreateConfig,
        day_start: int,
        day_seconds: int,
    ) -> None:
        """Generate EBS volume creation events for a single day."""
        count = self.rng.randint(config.rate_per_day[0], config.rate_per_day[1])
        for _ in range(count):
            offset = self.rng.randint(0, day_seconds - 1)
            sim_seconds = day_start + offset
            if sim_seconds >= self.total_sim_seconds:
                continue
            volume_type = self.rng.choice(config.volume_types)
            size_gb = self.rng.randint(config.size_range[0], config.size_range[1])
            timeline.append(
                StochasticEvent(
                    sim_seconds=sim_seconds,
                    action="create_ebs",
                    service="ebs",
                    volume_type=volume_type,
                    size_gb=size_gb,
                    tags=dict(config.tags) if config.tags else None,
                )
            )

    # =========================================================================
    # DynamoDB event generation
    # =========================================================================

    def _generate_dynamodb_day_events(
        self,
        timeline: list[StochasticEvent],
        day_start: int,
        day_seconds: int,
    ) -> None:
        """Generate all DynamoDB events for a single day."""
        ddb_cfg = self.config.dynamodb
        if ddb_cfg is None:
            return

        if ddb_cfg.create is not None:
            self._generate_dynamodb_create_events(timeline, ddb_cfg.create, day_start, day_seconds)

        if ddb_cfg.delete is not None:
            self._generate_service_delete_events(
                timeline,
                ddb_cfg.delete,
                "delete_dynamodb",
                "dynamodb",
                day_start,
                day_seconds,
            )

    def _generate_dynamodb_create_events(
        self,
        timeline: list[StochasticEvent],
        config: StochasticDynamoDBCreateConfig,
        day_start: int,
        day_seconds: int,
    ) -> None:
        """Generate DynamoDB table creation events for a single day."""
        count = self.rng.randint(config.rate_per_day[0], config.rate_per_day[1])
        for _ in range(count):
            offset = self.rng.randint(0, day_seconds - 1)
            sim_seconds = day_start + offset
            if sim_seconds >= self.total_sim_seconds:
                continue
            billing_mode = self.rng.choice(config.billing_modes)
            rcu = self.rng.randint(config.rcu_range[0], config.rcu_range[1])
            wcu = self.rng.randint(config.wcu_range[0], config.wcu_range[1])
            timeline.append(
                StochasticEvent(
                    sim_seconds=sim_seconds,
                    action="create_dynamodb",
                    service="dynamodb",
                    billing_mode=billing_mode,
                    rcu=rcu,
                    wcu=wcu,
                    tags=dict(config.tags) if config.tags else None,
                )
            )

    # =========================================================================
    # RDS event generation
    # =========================================================================

    def _generate_rds_day_events(
        self,
        timeline: list[StochasticEvent],
        day_start: int,
        day_seconds: int,
    ) -> None:
        """Generate all RDS events for a single day."""
        rds_cfg = self.config.rds
        if rds_cfg is None:
            return

        if rds_cfg.create is not None:
            self._generate_rds_create_events(timeline, rds_cfg.create, day_start, day_seconds)

        if rds_cfg.delete is not None:
            self._generate_service_delete_events(
                timeline,
                rds_cfg.delete,
                "delete_rds",
                "rds",
                day_start,
                day_seconds,
            )

    def _generate_rds_create_events(
        self,
        timeline: list[StochasticEvent],
        config: StochasticRDSCreateConfig,
        day_start: int,
        day_seconds: int,
    ) -> None:
        """Generate RDS instance creation events for a single day."""
        count = self.rng.randint(config.rate_per_day[0], config.rate_per_day[1])
        for _ in range(count):
            offset = self.rng.randint(0, day_seconds - 1)
            sim_seconds = day_start + offset
            if sim_seconds >= self.total_sim_seconds:
                continue
            db_instance_class = self.rng.choice(config.db_instance_classes)
            engine = self.rng.choice(config.engines)
            allocated_storage = self.rng.randint(
                config.allocated_storage_range[0], config.allocated_storage_range[1]
            )
            timeline.append(
                StochasticEvent(
                    sim_seconds=sim_seconds,
                    action="create_rds",
                    service="rds",
                    db_instance_class=db_instance_class,
                    engine=engine,
                    allocated_storage=allocated_storage,
                    tags=dict(config.tags) if config.tags else None,
                )
            )

    # =========================================================================
    # Shared delete event generation
    # =========================================================================

    def _generate_service_delete_events(
        self,
        timeline: list[StochasticEvent],
        config: StochasticLambdaDeleteConfig
        | StochasticEBSDeleteConfig
        | StochasticDynamoDBDeleteConfig
        | StochasticRDSDeleteConfig,
        action: str,
        service: str,
        day_start: int,
        day_seconds: int,
    ) -> None:
        """Generate delete events for any service type for a single day.

        Args:
            timeline: The timeline to append events to.
            config: Delete config (any service, all share rate_per_day/selector/min_lifetime_hours).
            action: The action string (e.g., "delete_lambda", "delete_ebs").
            service: The service string (e.g., "lambda", "ebs").
            day_start: Start of the day in simulation seconds.
            day_seconds: Number of seconds in this day.
        """
        count = self.rng.randint(config.rate_per_day[0], config.rate_per_day[1])
        for _ in range(count):
            offset = self.rng.randint(0, day_seconds - 1)
            sim_seconds = day_start + offset
            if sim_seconds >= self.total_sim_seconds:
                continue
            timeline.append(
                StochasticEvent(
                    sim_seconds=sim_seconds,
                    action=action,
                    service=service,
                    selector=config.selector,
                    min_lifetime_hours=config.min_lifetime_hours,
                )
            )
