"""FluxDirector mixin: commitment purchase, exchange and expiry methods.

Split out of the former monolithic director.py.
CommitmentDirectorMixin is mixed into curgen.director.core.FluxDirector alongside
the other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.scenario, self.world, self._get_simulation_time, ...)
set up in FluxDirector.__init__.

Commitments are registered in ``self.commitment_ledger`` with an explicit
``start_time``; no SimPy process is scheduled, so registering a baseline
commitment cannot perturb the simulation's event ordering. Identifiers are
drawn from ``self.world.commitment_random``, a dedicated RNG seeded separately
from ``self.world.random``, so a scenario replays its commitment IDs exactly
while purchasing (or removing) a commitment never shifts the resource stream.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from curgen.commitments.adapter import ri_on_demand_rate
from curgen.commitments.exchange import (
    ExchangeTarget,
    ReservationExchangeError,
    quote_exchange,
)
from curgen.commitments.models import (
    CommitmentTerm,
    PaymentOption,
    ReservedInstanceCommitment,
    RIOfferingClass,
    RIScope,
    SavingsPlanCommitment,
    SavingsPlanOfferingType,
    build_ri_arn,
    build_sp_arn,
    default_payment_option,
    generate_ri_id,
    generate_sp_id,
    generate_subscription_id,
)
from curgen.commitments.pricing import CommitmentPricingProvider, CommitmentRates
from curgen.director.core import DirectorCoreMixin
from curgen.scenario import ReservedInstanceConfig, SavingsPlanConfig
from curgen.zones import validate_availability_zone

logger = logging.getLogger(__name__)


class CommitmentDirectorMixin(DirectorCoreMixin):
    """Purchase, exchange and expire Reserved Instances and Savings Plans."""

    def purchase_reserved_instance(
        self,
        *,
        service: str = "ec2",
        region: str,
        instance_type: str,
        count: int = 1,
        owner_account_id: str | None = None,
        name: str | None = None,
        scope: RIScope = RIScope.REGION,
        availability_zone: str | None = None,
        operating_system: str | None = None,
        tenancy: str | None = None,
        engine: str | None = None,
        deployment_option: str | None = None,
        offering_class: RIOfferingClass = RIOfferingClass.STANDARD,
        term: CommitmentTerm = CommitmentTerm.ONE_YEAR,
        payment_option: PaymentOption | None = None,
        start_time: datetime | None = None,
        duration_hours: int | None = None,
        sharing_enabled: bool = True,
        discount_rate: Decimal | None = None,
        effective_rate: Decimal | None = None,
        is_baseline: bool = False,
        tags: dict[str, str] | None = None,
    ) -> ReservedInstanceCommitment:
        """Purchase a Reserved Instance and register it in the commitment ledger.

        Args:
            service: The covered AWS service.
            region: The region the reservation applies to.
            instance_type: The exact instance type or database class, or
                ``dynamodb.read``/``dynamodb.write`` for reserved capacity.
            count: Number of reservations held; capacity units for DynamoDB.
            owner_account_id: Owning account; defaults to the first declared account.
            name: Optional human-readable name.
            scope: Regional or single Availability Zone.
            availability_zone: The zone for zonal reservations.
            operating_system: EC2 operating system.
            tenancy: EC2 tenancy.
            engine: Database or cache engine, where applicable.
            deployment_option: RDS ``Single-AZ`` or ``Multi-AZ``.
            offering_class: Standard or convertible.
            term: The lease length.
            payment_option: The payment schedule; defaults to the service's own.
            start_time: When the reservation starts; defaults to the current
                simulation time.
            duration_hours: Explicit length in hours; defaults to the term.
            sharing_enabled: Whether the reservation is shared across accounts.
            discount_rate: Rate override as a fraction off on-demand pricing.
            effective_rate: Rate override as an absolute hourly rate.
            is_baseline: Whether this reservation predates the simulation start.
            tags: Customer tags attached to the reservation.

        Returns:
            The registered commitment.
        """
        account_id = owner_account_id or self.scenario.simulation.accounts[0].id
        start = start_time or self._get_simulation_time()
        end = start + timedelta(hours=duration_hours or term.hours)

        commitment_id = generate_ri_id(self.world.commitment_random)
        subscription_id = generate_subscription_id(self.world.commitment_random)
        arn = build_ri_arn(service, region, account_id, commitment_id)

        commitment = ReservedInstanceCommitment(
            commitment_id=commitment_id,
            arn=arn,
            subscription_id=subscription_id,
            name=name,
            owner_account_id=account_id,
            service=service,
            region=region,
            scope=scope,
            availability_zone=availability_zone,
            instance_type=instance_type,
            operating_system=operating_system,
            tenancy=tenancy,
            engine=engine,
            deployment_option=deployment_option,
            offering_class=offering_class,
            term=term,
            payment_option=payment_option or default_payment_option(service),
            count=count,
            start_time=start,
            end_time=end,
            sharing_enabled=sharing_enabled,
            is_baseline=is_baseline,
            discount_rate=discount_rate,
            effective_rate=effective_rate,
            tags=tags or {},
        )
        self.commitment_ledger.add(commitment)
        if not is_baseline:
            self._notify_commitment_event("commitment_purchase", commitment, start)
        return commitment

    def purchase_savings_plan(
        self,
        *,
        hourly_commitment: Decimal,
        owner_account_id: str | None = None,
        name: str | None = None,
        offering_type: SavingsPlanOfferingType = SavingsPlanOfferingType.COMPUTE,
        term: CommitmentTerm = CommitmentTerm.ONE_YEAR,
        payment_option: PaymentOption = PaymentOption.NO_UPFRONT,
        region: str | None = None,
        instance_type_family: str | None = None,
        start_time: datetime | None = None,
        duration_hours: int | None = None,
        sharing_enabled: bool = True,
        discount_rate: Decimal | None = None,
        effective_rate: Decimal | None = None,
        is_baseline: bool = False,
        tags: dict[str, str] | None = None,
    ) -> SavingsPlanCommitment:
        """Purchase a Savings Plan and register it in the commitment ledger.

        Args:
            hourly_commitment: The hourly spend the plan commits to, in USD.
            owner_account_id: Owning account; defaults to the first declared account.
            name: Optional human-readable name.
            offering_type: Compute or EC2 Instance Savings Plan.
            term: The lease length.
            payment_option: The payment schedule.
            region: Covered region, for an EC2 Instance Savings Plan.
            instance_type_family: Covered family, for an EC2 Instance Savings Plan.
            start_time: When the plan starts; defaults to the current simulation time.
            duration_hours: Explicit length in hours; defaults to the term.
            sharing_enabled: Whether the plan is shared across accounts.
            discount_rate: Rate override as a fraction off on-demand pricing.
            effective_rate: Rate override as an absolute hourly rate.
            is_baseline: Whether this plan predates the simulation start.
            tags: Customer tags attached to the plan.

        Returns:
            The registered commitment.
        """
        account_id = owner_account_id or self.scenario.simulation.accounts[0].id
        start = start_time or self._get_simulation_time()
        end = start + timedelta(hours=duration_hours or term.hours)

        commitment_id = generate_sp_id(self.world.commitment_random)
        arn = build_sp_arn(account_id, commitment_id)

        commitment = SavingsPlanCommitment(
            commitment_id=commitment_id,
            arn=arn,
            name=name,
            owner_account_id=account_id,
            offering_type=offering_type,
            hourly_commitment=hourly_commitment,
            term=term,
            payment_option=payment_option,
            region=region,
            instance_type_family=instance_type_family,
            start_time=start,
            end_time=end,
            sharing_enabled=sharing_enabled,
            is_baseline=is_baseline,
            discount_rate=discount_rate,
            effective_rate=effective_rate,
            tags=tags or {},
        )
        self.commitment_ledger.add(commitment)
        if not is_baseline:
            self._notify_commitment_event("commitment_purchase", commitment, start)
        return commitment

    def exchange_reservation(
        self,
        source_identifiers: Sequence[str],
        target: ExchangeTarget,
        *,
        name: str | None = None,
        tags: dict[str, str] | None = None,
    ) -> ReservedInstanceCommitment:
        """Exchange convertible Reserved Instances for another configuration.

        The reservations given up end now. The new one starts now, keeps the
        latest end date, and holds the smallest count worth at least as much.

        Args:
            source_identifiers: Names or IDs of the reservations to give up.
            target: The configuration to exchange them for.
            name: Optional name for the new reservation.
            tags: Customer tags attached to the new reservation.

        Returns:
            The new reservation.

        Raises:
            ReservationExchangeError: If AWS would refuse the exchange, or no
                price is published for either side of it.
        """
        now = self._get_simulation_time()
        sources: list[ReservedInstanceCommitment] = []
        for identifier in source_identifiers:
            source = self.commitment_ledger.find(identifier, at=now)
            if source is None:
                raise ReservationExchangeError(f"no commitment is named {identifier!r}")
            if not isinstance(source, ReservedInstanceCommitment):
                raise ReservationExchangeError(f"{identifier!r} is a Savings Plan")
            sources.append(source)
        region = sources[0].region if sources else ""
        if target.availability_zone is not None:
            try:
                validate_availability_zone(target.availability_zone, region)
            except ValueError as exc:
                raise ReservationExchangeError(str(exc)) from exc

        pricing = CommitmentPricingProvider()

        def rates_for(ri: ReservedInstanceCommitment) -> CommitmentRates | None:
            # Only a discount_rate override is priced from the On-Demand rate.
            od_rate = (
                None if ri.discount_rate is None else ri_on_demand_rate(ri, self.pricing_loader)
            )
            if ri.discount_rate is not None and od_rate is None:
                return None
            fallbacks = pricing.fallback_count
            rates = pricing.get_ri_rates(ri, od_rate=od_rate or Decimal(0))
            return None if pricing.fallback_count > fallbacks else rates

        rng = self.world.commitment_random
        commitment_id = generate_ri_id(rng)
        account_id = sources[0].owner_account_id if sources else ""
        replacement = quote_exchange(
            sources,
            target,
            commitment_id=commitment_id,
            arn=build_ri_arn("ec2", region, account_id, commitment_id),
            subscription_id=generate_subscription_id(rng),
            name=name,
            tags=tags or {},
            timestamp=now,
            rates_for=rates_for,
        )
        self.commitment_ledger.exchange(replacement)
        self._notify_commitment_event("commitment_exchange", replacement, now)
        return replacement

    def expire_commitment(self, identifier: str, timestamp: datetime) -> bool:
        """End a commitment early, by commitment id or by name.

        Args:
            identifier: A ``commitment_id`` or a commitment name.
            timestamp: When the commitment ends. Normalized to UTC.

        Returns:
            True if the commitment was found and shortened, False if the
            identifier is unknown or ``timestamp`` falls outside its open
            interval.
        """
        expired = self.commitment_ledger.expire(identifier, timestamp)
        if expired is None:
            return False
        self._notify_commitment_event("commitment_expiration", expired, timestamp)
        return True

    def _initialize_baseline_commitments(self) -> None:
        """Register every commitment from the scenario's ``commitments:`` block.

        ``start_hour`` decides the timeline: absent means the commitment
        predates the simulation (baseline), negative means it starts before
        hour 0, and zero or greater starts mid-run. No SimPy processes are
        scheduled -- the commitment is simply registered with an explicit
        ``start_time`` -- so this cannot perturb event ordering.

        Commitments draw only from ``world.commitment_random``, never
        ``world.random``, so a scenario's resource stream is byte-identical
        with or without commitments. The zero-commitment path returns before
        any draw.
        """
        if not self.scenario.commitments:
            return

        sim_start = self.scenario.simulation.start_date
        registered = 0

        for config in self.scenario.commitments:
            if config.start_hour is None:
                start_time = sim_start - timedelta(days=30)
                is_baseline = True
            elif config.start_hour < 0:
                start_time = sim_start + timedelta(hours=config.start_hour)
                is_baseline = True
            else:
                start_time = sim_start + timedelta(hours=config.start_hour)
                is_baseline = False

            if isinstance(config, ReservedInstanceConfig):
                self.purchase_reserved_instance(
                    service=config.service,
                    region=config.region,
                    instance_type=config.instance_type,
                    count=config.count,
                    owner_account_id=config.owner_account_id,
                    name=config.name,
                    scope=config.scope,
                    availability_zone=config.availability_zone,
                    operating_system=config.operating_system,
                    tenancy=config.tenancy,
                    engine=config.engine,
                    deployment_option=config.deployment_option,
                    offering_class=config.offering_class,
                    term=config.term,
                    payment_option=config.payment_option,
                    start_time=start_time,
                    duration_hours=config.duration_hours,
                    sharing_enabled=config.sharing_enabled,
                    discount_rate=config.discount_rate,
                    effective_rate=config.effective_rate,
                    is_baseline=is_baseline,
                    tags=config.tags,
                )
            elif isinstance(config, SavingsPlanConfig):
                self.purchase_savings_plan(
                    hourly_commitment=config.hourly_commitment,
                    owner_account_id=config.owner_account_id,
                    name=config.name,
                    offering_type=config.offering_type,
                    term=config.term,
                    payment_option=config.payment_option,
                    region=config.region,
                    instance_type_family=config.instance_type_family,
                    start_time=start_time,
                    duration_hours=config.duration_hours,
                    sharing_enabled=config.sharing_enabled,
                    discount_rate=config.discount_rate,
                    effective_rate=config.effective_rate,
                    is_baseline=is_baseline,
                    tags=config.tags,
                )
            registered += 1

        logger.info("Registered %d commitment(s) from the scenario", registered)
