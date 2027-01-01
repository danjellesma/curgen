"""EDP and private-pricing discounts: the scenario model and its resolution.

An Enterprise Discount Program (EDP) agreement, or a privately negotiated rate, lowers what an
account pays below AWS's public on-demand rates. CUR 2.0 carries the result in three places: the
``discount`` struct column names the private discount that applies, the ``line_item_net_*``
columns carry the after-discount amount, and every discounted charge also appears as its own
``EdpDiscount`` / ``PrivateRateDiscount`` line item, so a gross-to-net reconciliation adds up.

CURGen models a discount as a default percentage off every service's public rate, with
per-service overrides, plus an opt-in for Marketplace. Marketplace is excluded by default on
purpose: AWS's own discounts do not reach third-party software bought through Marketplace, and a
scenario that wants them discounted has to say so.

A discount is a scenario-level fact rather than a world resource: no scripted action changes it
and it draws nothing from the simulation's random generators, so declaring one never changes any
other output. Every renderer resolves the same :class:`DiscountPolicy` through
:func:`resolve_discount`, so CUR 2.0, FOCUS and ground truth agree on the rate applied.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

if TYPE_CHECKING:
    from curgen.scenario import ScenarioConfig

#: Every ``service`` value a CURGen charge can carry: one per billable resource type
#: (``Resource.resource_type``). These are the keys ``discount.services`` accepts, and the value
#: each renderer resolves a charge's rate with -- ``resource_type``, never the AWS product code or
#: a FOCUS display name. The set mirrors the resource types ``curgen.expansion`` prices, and
#: ``tests/test_discounts.py`` fails if the two drift apart. FOCUS metadata is keyed by product
#: code (:data:`curgen.focus_metadata.FOCUS_SERVICE_INFO`), which is a different vocabulary, so it
#: is not compared here.
#:
#: Marketplace is deliberately absent. It is not an AWS service and
#: ``DiscountConfig.include_marketplace`` is how it is discounted, because a per-service key
#: cannot say "and the third-party rows too".
DISCOUNTABLE_SERVICES: frozenset[str] = frozenset(
    {
        "apigateway",
        "athena_capacity_reservation",
        "athena_workgroup",
        "bedrock",
        "cloudfront",
        "cloudwatch_alarm",
        "cloudwatch_dashboard",
        "cloudwatch_metrics",
        "cloudwatchlogs",
        "data_transfer",
        "dynamodb",
        "ebs",
        "ec2",
        "eks_cluster",
        "eks_nodegroup",
        "ecs_service",
        "ecs_task",
        "elasticache",
        "elb",
        "glue_catalog",
        "glue_crawler",
        "glue_job",
        "kms",
        "lambda",
        "natgateway",
        "opensearch",
        "public_ipv4",
        "rds",
        "redshift",
        "s3",
        "sagemaker_endpoint",
        "sagemaker_job",
        "sagemaker_notebook",
        "secretsmanager",
        "sns",
        "sqs",
        "transit_gateway_attachment",
        "vpc_endpoint",
    }
)


#: Line-item types that are never discounted, whichever renderer is drawing
#: them. A Savings Plan's ``SavingsPlanCoveredUsage`` row bills the public
#: on-demand cost of what the plan covered and the ``SavingsPlanNegation``
#: paired with it cancels that cost exactly, so the pair already reconciles to
#: nothing: discounting either would invent a charge from a row that nets to
#: zero. CUR 2.0 renders no discount line item for them either, which is what
#: keeps its gross-plus-discount-row total equal to FOCUS's netted one.
DISCOUNT_EXEMPT_LINE_ITEM_TYPES: tuple[str, ...] = (
    "SavingsPlanCoveredUsage",
    "SavingsPlanNegation",
)


class DiscountConfig(BaseModel):
    """A private discount declared under ``discount:``.

    Attributes:
        type: ``edp`` for an Enterprise Discount Program agreement, ``private_rate`` for a
            privately negotiated rate. The two differ only in the line-item type they render.
        percent: Default discount off the public rate, for every service. ``0 <= percent < 100``.
        services: Per-service override of ``percent``, keyed by the ``service`` value CURGen
            puts on a charge (``ec2``, ``s3``, ``eks_cluster``, ...). A rate of ``0`` means that
            service is *not* discounted, which is how an EDP usually excludes something it does
            not cover.
        include_marketplace: Whether Marketplace charges are discounted too. Default ``false``:
            AWS's own discounts do not apply to third-party Marketplace spend.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["edp", "private_rate"] = Field(
        default="edp", description="edp for an Enterprise Discount Program, else private_rate"
    )
    percent: float = Field(
        ...,
        ge=0,
        lt=100,
        description="Default discount off the public rate, for every service",
    )
    services: dict[str, float] = Field(
        default_factory=dict,
        description="Per-service discount overrides, keyed by the charge's service",
    )
    include_marketplace: bool = Field(
        default=False, description="Also discount third-party AWS Marketplace charges"
    )

    @field_validator("services")
    @classmethod
    def validate_service_rates(cls, v: dict[str, float]) -> dict[str, float]:
        """Reject a per-service rate outside ``0 <= rate < 100``.

        Whether the key is a real service is checked by
        ``ScenarioConfig.validate_discount``, where the message can list the vocabulary.
        """
        for service, rate in v.items():
            if not 0 <= rate < 100:
                raise ValueError(
                    f"services[{service!r}] is {rate}, but a discount rate must satisfy "
                    "0 <= rate < 100 (0 means the service is not discounted)"
                )
        return v


@dataclass(frozen=True)
class _DiscountKind:
    """The vocabulary that differs between the two kinds of private discount.

    Attributes:
        line_item_type: ``line_item_line_item_type`` of the discount's own line item.
        map_key: Key under which the discount appears in the CUR 2.0 ``discount`` struct.
        description: ``line_item_line_item_description`` of the discount's line item.
    """

    line_item_type: str
    map_key: str
    description: str


#: The two kinds of private discount, by ``DiscountConfig.type``.
_DISCOUNT_KINDS: dict[str, _DiscountKind] = {
    "edp": _DiscountKind(
        line_item_type="EdpDiscount",
        map_key="edp_discount",
        description="Enterprise Discount Program discount",
    ),
    "private_rate": _DiscountKind(
        line_item_type="PrivateRateDiscount",
        map_key="private_rate_discount",
        description="Private rate discount",
    ),
}

#: ``line_item_line_item_type`` of the discount line items, one per kind.
DISCOUNT_LINE_ITEM_TYPES: tuple[str, ...] = tuple(
    kind.line_item_type for kind in _DISCOUNT_KINDS.values()
)


@dataclass(frozen=True)
class DiscountPolicy:
    """A resolved discount: percent rates as fractions, ready to apply per charge.

    Attributes:
        kind: ``"edp"`` or ``"private_rate"``, as declared.
        line_item_type: ``EdpDiscount`` or ``PrivateRateDiscount``.
        map_key: Key in the CUR 2.0 ``discount`` struct, i.e. ``edp_discount`` or
            ``private_rate_discount``.
        description: The discount line item's description.
        default_rate: Fraction off the public rate, for a service with no override.
        service_rates: Per-service override fractions, keyed by the charge's service.
        include_marketplace: Whether Marketplace charges are discounted.
    """

    kind: str
    line_item_type: str
    map_key: str
    description: str
    default_rate: float
    service_rates: Mapping[str, float]
    include_marketplace: bool

    def rate_for(self, service: str, *, marketplace: bool) -> float:
        """The fraction to take off one charge's public rate.

        Args:
            service: The charge's ``service`` value (``ec2``, ``s3``, ...).
            marketplace: Whether the charge is a Marketplace one.

        Returns:
            The discount as a fraction of the public amount: ``0.0`` for a Marketplace charge
            the scenario leaves out, otherwise the service's override if it declares one, else
            :attr:`default_rate`.
        """
        if marketplace and not self.include_marketplace:
            return 0.0
        return self.service_rates.get(service, self.default_rate)


def resolve_discount(scenario: ScenarioConfig) -> DiscountPolicy | None:
    """Resolve the scenario's discount, or ``None`` when it discounts nothing.

    Args:
        scenario: The validated scenario.

    Returns:
        The policy every renderer applies, or ``None`` when no discount is declared or every
        effective rate is zero -- a discount that lowers nothing is indistinguishable from no
        discount, and the renderers should not emit empty discount line items for it.
    """
    config = scenario.discount
    if config is None:
        return None
    kind = _DISCOUNT_KINDS[config.type]
    default_rate = config.percent / 100.0
    service_rates = {service: percent / 100.0 for service, percent in config.services.items()}
    if default_rate == 0.0 and not any(service_rates.values()):
        return None
    return DiscountPolicy(
        kind=config.type,
        line_item_type=kind.line_item_type,
        map_key=kind.map_key,
        description=kind.description,
        default_rate=default_rate,
        service_rates=service_rates,
        include_marketplace=config.include_marketplace,
    )
