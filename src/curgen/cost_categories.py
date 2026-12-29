"""AWS Cost Categories: scenario-declared rules that label every CUR 2.0 line item.

A cost category is a name (``Team``) and an ordered list of rules. AWS evaluates the
rules against each line item and writes the value of the first one that matches, or the
category's default value when none does. A category with no value for a line item leaves
its key out of the map.

This module holds the scenario model and the evaluation. Rules read a line item's own
CUR 2.0 columns, so :meth:`CostCategoryPolicy.apply` runs on a finished table: the same
code labels usage, commitment, Marketplace, discount, credit, refund, tax and Support
rows, hourly or daily. It never changes a cost, a row count or any other column.

The rule vocabulary is AWS's
(https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/manage-cost-categories.html),
without the ``Service`` dimension (Cost Explorer's own service names, which no CUR column
carries), Bedrock product attributes and split charge rules.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, cast

import polars as pl
import pyarrow as pa
import pyarrow.compute as pc
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from curgen.adjustments import ADJUSTMENT_LINE_ITEM_TYPES
from curgen.discounts import DISCOUNT_LINE_ITEM_TYPES
from curgen.marketplace import MARKETPLACE_BILLING_ENTITY
from curgen.tagging import normalized_key_name
from curgen.usage_types import REGION_PREFIX

if TYPE_CHECKING:
    from curgen.scenario import ScenarioConfig

Dimension = Literal[
    "account",
    "billing_entity",
    "charge_type",
    "cost_category",
    "region",
    "service_code",
    "tag",
    "usage_type",
]
Operator = Literal["is", "is_not", "contains", "starts_with", "ends_with", "absent"]

#: Dimensions that name something with a ``key``: which tag, or which cost category.
_KEYED_DIMENSIONS = frozenset({"cost_category", "tag"})
#: Dimensions AWS allows approximate matches on.
_TEXT_DIMENSIONS = frozenset({"account", "cost_category", "tag", "usage_type"})
_TEXT_MATCHES: dict[str, Callable[[str, str], bool]] = {
    "contains": lambda actual, expected: expected in actual,
    "starts_with": str.startswith,
    "ends_with": str.endswith,
}

#: ``charge_type`` values: every ``line_item_line_item_type`` CURGen writes.
CHARGE_TYPES: frozenset[str] = frozenset(
    {
        "DiscountedUsage",
        "Fee",
        "RIFee",
        "SavingsPlanCoveredUsage",
        "SavingsPlanNegation",
        "SavingsPlanRecurringFee",
        "SavingsPlanUpfrontFee",
        "Usage",
        *ADJUSTMENT_LINE_ITEM_TYPES,
        *DISCOUNT_LINE_ITEM_TYPES,
    }
)
_BILLING_ENTITIES = frozenset({"AWS", MARKETPLACE_BILLING_ENTITY})

#: Dimensions with a closed set of values, so a typo fails at load.
_KNOWN_VALUES: dict[str, frozenset[str]] = {
    "billing_entity": _BILLING_ENTITIES,
    "charge_type": CHARGE_TYPES,
    "region": frozenset(REGION_PREFIX),
}

#: The CUR 2.0 column each single-column dimension reads.
_DIMENSION_COLUMNS: dict[str, str] = {
    "account": "line_item_usage_account_id",
    "billing_entity": "bill_billing_entity",
    "charge_type": "line_item_line_item_type",
    "region": "product_region_code",
    "service_code": "line_item_product_code",
    "usage_type": "line_item_usage_type",
}

#: ``tags`` prefixes AWS documents for the two kinds of entry this module touches.
_RESOURCE_TAG_PREFIX = "resourceTags/"
_COST_CATEGORY_PREFIX = "costCategory/"

#: Stands in for a missing tag while rows are grouped. A tag value cannot contain it.
_ABSENT = "\x00"
_MAX_NAME_LENGTH = 50
_MAP_TYPE = pa.map_(pa.string(), pa.string())


def _validate_label(label: str, what: str) -> str:
    """Apply AWS's rule for cost category names and values.

    They have 1 to 50 letters, digits, spaces, hyphens or underscores, and no space at
    either end.
    """
    allowed = all(char in "-_" or unicodedata.category(char)[0] in "LNZ" for char in label)
    if not 1 <= len(label) <= _MAX_NAME_LENGTH or label != label.strip() or not allowed:
        raise ValueError(
            f"{what} {label!r} must be 1 to {_MAX_NAME_LENGTH} letters, digits, spaces, "
            "hyphens or underscores, and must not start or end with a space"
        )
    return label


class CostCategoryCondition(BaseModel):
    """One test of a rule.

    Attributes:
        dimension: What to test. ``account`` compares account IDs for ``is`` and
            ``is_not`` and account names for the text operators, as AWS does.
        key: Which tag key or cost category name to test. Required for those two
            dimensions and rejected for the others.
        operator: How to compare. The text operators are case-sensitive and work on
            accounts, tags, cost categories and usage types; ``absent`` works on tags.
        values: Values to compare with. Any one of them satisfies the condition;
            ``is_not`` needs none of them to match. ``absent`` takes none.
    """

    model_config = ConfigDict(extra="forbid")

    dimension: Dimension
    key: str | None = Field(default=None, min_length=1)
    operator: Operator = "is"
    values: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_condition(self) -> CostCategoryCondition:
        """Reject a condition AWS would not accept or that could never match."""
        dimension = self.dimension
        if (self.key is not None) != (dimension in _KEYED_DIMENSIONS):
            needed = "needs" if dimension in _KEYED_DIMENSIONS else "does not take"
            raise ValueError(f"a {dimension} condition {needed} a key")
        if self.operator == "absent":
            if dimension != "tag":
                raise ValueError("operator 'absent' works only on the tag dimension")
            if self.values:
                raise ValueError("operator 'absent' takes no values")
            return self
        if self.operator in _TEXT_MATCHES and dimension not in _TEXT_DIMENSIONS:
            raise ValueError(
                f"operator {self.operator!r} works only on these dimensions: "
                f"{', '.join(sorted(_TEXT_DIMENSIONS))}"
            )
        if not self.values or any(not value for value in self.values):
            raise ValueError(
                f"a {dimension} condition needs at least one value, none of them blank"
            )
        known = _KNOWN_VALUES.get(dimension)
        for value in self.values:
            if known is not None and value not in known:
                raise ValueError(
                    f"{dimension} value {value!r} is not one CURGen writes. "
                    f"Known values: {', '.join(sorted(known))}"
                )
        return self


class CostCategoryRule(BaseModel):
    """One rule of a cost category: a fixed value, or one inherited from the line item.

    Attributes:
        value: The value to assign when the conditions match (AWS's regular rule).
        match: Whether ``all`` conditions must hold, or ``any`` one of them.
        conditions: The tests of a regular rule.
        inherit_from: Take the value from the line item instead: its ``account`` name,
            or the value of its ``tag`` named by ``key`` (AWS's inherited value rule). A
            line item without that tag moves on to the next rule.
        key: The tag key to inherit from.
    """

    model_config = ConfigDict(extra="forbid")

    value: str | None = None
    match: Literal["all", "any"] = "all"
    conditions: list[CostCategoryCondition] = Field(default_factory=list)
    inherit_from: Literal["account", "tag"] | None = None
    key: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def validate_rule(self) -> CostCategoryRule:
        """Require exactly one of the two rule types, completely declared."""
        if (self.value is None) == (self.inherit_from is None):
            raise ValueError("a cost category rule needs either a value or inherit_from, not both")
        if (self.key is not None) != (self.inherit_from == "tag"):
            raise ValueError("a rule's key names the tag for 'inherit_from: tag' and nothing else")
        if self.value is not None:
            _validate_label(self.value, "cost category value")
            if not self.conditions:
                raise ValueError(
                    f"rule for value {self.value!r} needs conditions; use default_value to "
                    "label everything else"
                )
        elif self.conditions or "match" in self.model_fields_set:
            raise ValueError("an inherit_from rule takes no conditions or match")
        return self


class CostCategoryConfig(BaseModel):
    """One entry of the scenario's ``cost_categories:`` list.

    Attributes:
        name: The category's name, and its key in the bill.
        rules: Rules in the order AWS evaluates them. The first match wins.
        default_value: Value for a line item no rule matches. Without one, the line
            item has no entry for this category.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    rules: list[CostCategoryRule] = Field(..., min_length=1)
    default_value: str | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, name: str) -> str:
        """Reject a name AWS would not accept, or that normalizes to nothing."""
        _validate_label(name, "cost category name")
        if not normalized_key_name(name):
            raise ValueError(f"cost category name {name!r} needs a letter or a digit")
        return name

    @field_validator("default_value")
    @classmethod
    def validate_default_value(cls, value: str | None) -> str | None:
        """Hold the default value to the same rule as any other value."""
        return None if value is None else _validate_label(value, "cost category default_value")


@dataclass(frozen=True)
class _LineItem:
    """What rules can see of one line item: blank columns are ``""``."""

    dimensions: Mapping[str, str]
    account_name: str
    tags: Mapping[str, str]


def _condition_holds(
    condition: CostCategoryCondition, item: _LineItem, categories: Mapping[str, str]
) -> bool:
    """Whether one condition holds for a line item, given its earlier categories."""
    actual: str | None
    if condition.dimension == "tag":
        actual = item.tags.get(cast("str", condition.key))
    elif condition.dimension == "cost_category":
        actual = categories.get(cast("str", condition.key))
    elif condition.dimension == "account" and condition.operator in _TEXT_MATCHES:
        actual = item.account_name
    else:
        actual = item.dimensions[condition.dimension]
    if condition.operator == "absent":
        return actual is None
    if condition.operator == "is":
        return actual in condition.values
    if condition.operator == "is_not":
        return actual not in condition.values
    matches = _TEXT_MATCHES[condition.operator]
    return actual is not None and any(matches(actual, value) for value in condition.values)


def _category_value(
    category: CostCategoryConfig, item: _LineItem, categories: Mapping[str, str]
) -> str | None:
    """Return the value one category gives a line item, or ``None`` for no entry."""
    for rule in category.rules:
        if rule.inherit_from is not None:
            inherited = (
                item.account_name
                if rule.inherit_from == "account"
                else item.tags.get(cast("str", rule.key))
            )
            if inherited:
                return inherited
            continue
        combine = all if rule.match == "all" else any
        if combine(_condition_holds(test, item, categories) for test in rule.conditions):
            return rule.value
    return category.default_value


def _evaluation_order(categories: Sequence[CostCategoryConfig]) -> tuple[CostCategoryConfig, ...]:
    """Order categories so each comes after the ones its rules read.

    Raises:
        ValueError: If a rule names an undeclared category, or categories refer to each
            other in a circle.
    """
    by_name = {category.name: category for category in categories}
    ordered: dict[str, CostCategoryConfig] = {}

    def visit(category: CostCategoryConfig, path: tuple[str, ...]) -> None:
        if category.name in ordered:
            return
        path = (*path, category.name)
        for rule in category.rules:
            for condition in rule.conditions:
                if condition.dimension != "cost_category":
                    continue
                name = cast("str", condition.key)
                if name not in by_name:
                    raise ValueError(
                        f"Cost category {category.name!r} has a rule on cost category {name!r}, "
                        f"which is not declared. Declared: {', '.join(by_name)}."
                    )
                if name in path:
                    raise ValueError(
                        f"Cost categories refer to each other in a circle: "
                        f"{' -> '.join((*path, name))}."
                    )
                visit(by_name[name], path)
        ordered[category.name] = category

    for category in categories:
        visit(category, ())
    return tuple(ordered.values())


def _strings(column: pa.Array[Any] | pa.ChunkedArray[Any], *, blank: str) -> pl.Series:
    """Read an Arrow string column, with ``blank`` in place of nulls."""
    return cast("pl.Series", pl.from_arrow(column)).cast(pl.String).fill_null(blank)


def _concat_maps(first: pa.Array[Any], second: pa.Array[Any]) -> pa.Array[Any]:
    """Join two map columns row by row: each row's ``first`` entries, then its ``second``."""
    parts = []
    for column in (first, second):
        maps = cast("Any", column)
        parts.append(
            [pa.ListArray.from_arrays(maps.offsets, side) for side in (maps.keys, maps.items)]
        )
    order = (
        pl.DataFrame(
            {
                "row": pl.concat(
                    [
                        cast("pl.Series", pl.from_arrow(pc.list_parent_indices(part[0])))
                        for part in parts
                    ]
                )
            }
        )
        .with_row_index("entry")
        .sort("row", "entry")["entry"]
        .to_arrow()
    )
    keys, items = (
        pa.concat_arrays([part[side].flatten() for part in parts]).take(order) for side in (0, 1)
    )
    counts = pc.add(*(pc.list_value_length(part[0]) for part in parts))
    offsets = pa.concat_arrays(
        [pa.array([0], pa.int32()), pc.cumulative_sum(counts).cast(pa.int32())]
    )
    return cast("pa.Array[Any]", pa.MapArray.from_arrays(cast("Any", offsets), keys, items))


@dataclass(frozen=True)
class CostCategoryPolicy:
    """A scenario's cost categories, ready to label a bill.

    Attributes:
        categories: Every category, in declared order.
        account_names: Account names by account ID.
    """

    categories: tuple[CostCategoryConfig, ...]
    account_names: Mapping[str, str]
    _ordered: tuple[CostCategoryConfig, ...] = field(init=False, repr=False)
    _dimensions: tuple[str, ...] = field(init=False, repr=False)
    _tag_keys: tuple[str, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        """Work out the evaluation order and which columns the rules read."""
        conditions = [
            condition
            for category in self.categories
            for rule in category.rules
            for condition in rule.conditions
        ]
        inherited = {
            rule.key for category in self.categories for rule in category.rules if rule.key
        }
        used = {condition.dimension for condition in conditions}
        tag_keys = {c.key for c in conditions if c.dimension == "tag" and c.key} | inherited
        set_field = object.__setattr__
        set_field(self, "_ordered", _evaluation_order(self.categories))
        # The account is always read: it also stands for the account's name.
        set_field(
            self,
            "_dimensions",
            tuple(name for name in _DIMENSION_COLUMNS if name in used or name == "account"),
        )
        set_field(self, "_tag_keys", tuple(sorted(tag_keys)))

    def categorize(
        self, dimensions: Mapping[str, str], tags: Mapping[str, str] | None = None
    ) -> dict[str, str]:
        """Return a line item's cost categories, by name, in declared order.

        Args:
            dimensions: The line item's values by dimension name. ``account`` is its ID.
            tags: The line item's resource tags, as they appear on the bill.

        Returns:
            One entry per category that has a value for the line item.
        """
        item = _LineItem(
            dimensions={name: dimensions.get(name, "") for name in _DIMENSION_COLUMNS},
            account_name=self.account_names.get(dimensions.get("account", ""), ""),
            tags=tags or {},
        )
        values: dict[str, str] = {}
        for category in self._ordered:
            value = _category_value(category, item, values)
            if value is not None:
                values[category.name] = value
        return {
            category.name: values[category.name]
            for category in self.categories
            if category.name in values
        }

    def apply(self, table: pa.Table) -> pa.Table:
        """Fill ``cost_category`` and add the same entries to ``tags``.

        ``cost_category`` keys are normalized as AWS normalizes them. When two names
        normalize to one key, AWS keeps one value without saying which; the first
        declared category wins here. ``tags`` keeps names as written, behind
        ``costCategory/``.

        Args:
            table: A finished CUR 2.0 table: maps are never null.

        Returns:
            The table with those two columns replaced.
        """
        if not table.num_rows:
            return table
        tags = table.column("tags").combine_chunks()
        columns: dict[str, pl.Series] = {
            name: _strings(table.column(_DIMENSION_COLUMNS[name]), blank="")
            for name in self._dimensions
        }
        # One generated name per tag: a tag key can be spelled like a dimension.
        for index, key in enumerate(self._tag_keys):
            found = pc.map_lookup(tags, pa.scalar(_RESOURCE_TAG_PREFIX + key), "first")
            columns[f"tag{index}"] = _strings(found, blank=_ABSENT)
        rows = pl.DataFrame(columns)
        # Rules see a handful of distinct combinations, however many rows there are.
        distinct = rows.unique(maintain_order=True)
        normalized: list[list[tuple[str, str]]] = []
        verbatim: list[list[tuple[str, str]]] = []
        for record in distinct.iter_rows(named=True):
            values = self.categorize(
                record,
                {
                    key: record[f"tag{index}"]
                    for index, key in enumerate(self._tag_keys)
                    if record[f"tag{index}"] != _ABSENT
                },
            )
            by_key: dict[str, str] = {}
            for name, value in values.items():
                by_key.setdefault(normalized_key_name(name), value)
            normalized.append(list(by_key.items()))
            verbatim.append([(_COST_CATEGORY_PREFIX + name, v) for name, v in values.items()])
        positions = rows.join(
            distinct.with_row_index("position"),
            on=rows.columns,
            how="left",
            maintain_order="left",
        )["position"].to_arrow()
        labels = pa.array(normalized, type=_MAP_TYPE).take(positions)
        tag_entries = pa.array(verbatim, type=_MAP_TYPE).take(positions)
        for name, column in (
            ("cost_category", labels),
            ("tags", _concat_maps(tags, tag_entries)),
        ):
            index = table.schema.get_field_index(name)
            table = table.set_column(index, table.schema.field(index), column)
        return table


def resolve_cost_categories(scenario: ScenarioConfig) -> CostCategoryPolicy | None:
    """Resolve a scenario's ``cost_categories`` list.

    Args:
        scenario: The scenario configuration.

    Returns:
        The policy, or ``None`` when the scenario declares no cost category.

    Raises:
        ValueError: If two categories share a name, a rule names an account or cost
            category the scenario does not declare, or categories refer to each other in
            a circle.
    """
    if not scenario.cost_categories:
        return None
    account_names = {account.id: account.name for account in scenario.simulation.accounts}
    seen: set[str] = set()
    for category in scenario.cost_categories:
        if category.name in seen:
            raise ValueError(f"Cost category {category.name!r} is declared more than once.")
        seen.add(category.name)
        for rule in category.rules:
            for condition in rule.conditions:
                if condition.dimension != "account" or condition.operator in _TEXT_MATCHES:
                    continue
                for account_id in condition.values:
                    if account_id not in account_names:
                        raise ValueError(
                            f"Cost category {category.name!r} has a rule on account "
                            f"{account_id!r}, which is not a declared account id. Declared "
                            f"accounts: {', '.join(sorted(account_names))}."
                        )
    return CostCategoryPolicy(tuple(scenario.cost_categories), account_names)
