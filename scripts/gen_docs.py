"""Generate the reference documentation under ``docs/reference/``.

Everything this script writes is derived from a source of truth in the repository --
the argparse parsers, the action vocabulary, the selector vocabulary, the pricing
data and the pinned schemas. None of it is hand-maintained, because hand-maintained
tables of machine-readable facts drift: the README's hand-written action and selector
tables had already fallen behind the code before this script existed.

Run it after changing any of those sources::

    uv run python scripts/gen_docs.py

``tests/test_generated_docs.py`` fails if the committed output differs from what this
script produces, so in CI you can either run this script and commit the result, or
read the failure to see what changed. Do not hand-edit anything in
``docs/reference/`` -- it will be overwritten, and the test will fail on your edit
rather than on the real drift.

Requires network access: no. Requires AWS credentials: no. All sources are local.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import curgen.models as models
from curgen.cli import build_parser
from curgen.demand import DEMAND_FIXED_SERVICES, DEMAND_VARIABLE_SERVICES
from curgen.director.demand import DEMAND_ATTRIBUTES
from curgen.director.targets import ACTION_TARGET_TYPES
from curgen.presets import list_presets
from curgen.scenario import VALID_ACTIONS
from curgen.selector import VALID_SELECTOR_KEYS, selector_applies_to
from curgen.templates import list_templates

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = REPO_ROOT / "docs" / "reference"
PRICING_PATH = REPO_ROOT / "pricing" / "aws_pricing.json"
PRICING_SCHEMA_PATH = REPO_ROOT / "pricing" / "aws_pricing.schema.json"
SCHEMA_PATHS = {
    "CUR 2.0": REPO_ROOT / "schemas" / "cur2_columns.json",
    "FOCUS v1.2 (AWS)": REPO_ROOT / "schemas" / "focus_v1_2_columns.json",
    "FOCUS v1.4": REPO_ROOT / "schemas" / "focus_v1_4_columns.json",
    "FOCUS v1.5": REPO_ROOT / "schemas" / "focus_v1_5_columns.json",
}

BANNER = "<!-- GENERATED FILE -- do not edit. Run `uv run python scripts/gen_docs.py`. -->"


def _write(name: str, body: str) -> Path:
    """Write one generated document and return its path."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / name
    path.write_text(f"{BANNER}\n\n{body.rstrip()}\n")
    return path


def _table(headers: Iterable[str], rows: Iterable[Iterable[Any]]) -> str:
    """Render a GitHub-flavoured Markdown table."""
    header_list = list(headers)
    lines = [
        "| " + " | ".join(header_list) + " |",
        "|" + "|".join("---" for _ in header_list) + "|",
    ]
    for row in rows:
        lines.append("| " + " | ".join("" if c is None else str(c) for c in row) + " |")
    return "\n".join(lines)


# --------------------------------------------------------------------------- cli.md


def _subcommand_parsers(parser: Any) -> dict[str, Any]:
    """Return the ``run`` / ``score`` / ``query`` subparsers from a built top-level parser."""
    action = next(a for a in parser._actions if isinstance(getattr(a, "choices", None), dict))
    choices: dict[str, Any] = action.choices
    return dict(choices)


def _option_rows(parser_actions: Iterable[Any]) -> list[list[str]]:
    """One row per CLI option: flags, default, choices, help."""
    rows: list[list[str]] = []
    for action in parser_actions:
        if not action.option_strings:
            continue
        flags = ", ".join(f"`{flag}`" for flag in action.option_strings)
        default = action.default
        if "--help" in action.option_strings:
            default_text = ""
        elif isinstance(default, bool):
            default_text = "off" if not default else "on"
        elif default is None:
            default_text = "unset"
        else:
            default_text = f"`{default}`"
        if action.choices:
            choices = ", ".join(f"`{c}`" for c in action.choices)
            default_text = f"{default_text}, one of {choices}" if default_text else choices
        # argparse stores literal '%' in help strings as '%%'.
        help_text = (action.help or "—").replace("%%", "%")
        rows.append([flags, default_text or "—", help_text])
    return rows


def gen_cli() -> Path:
    """Generate ``docs/reference/cli.md`` from the argparse parsers."""
    parser = build_parser()
    subcommands = _subcommand_parsers(parser)

    sections = [
        "# CLI Reference",
        "",
        "```",
        "curgen presets [--json]                            # list the bundled presets",
        "curgen run    --preset <name> [options]            # simulate a bundled preset",
        "curgen run    --scenario <file> [options]          # simulate your own scenario",
        "curgen score  <run_dir> <findings_file> [options]  # score detector findings against the answer key",
        "curgen new    [<template> [<path>]]                # list templates, or copy one to edit",
        'curgen query  <run_dir> "<sql>"                    # query a finished run with DuckDB',
        "```",
        "",
        "Generated from the argparse parsers in `src/curgen/cli.py`, so this table cannot "
        "disagree with `curgen run --help` — which remains authoritative if the two ever "
        "appear to conflict.",
        "",
    ]

    sections += [
        "## `curgen run`",
        "",
        _table(["Flag", "Default", "Description"], _option_rows(subcommands["run"]._actions)),  # noqa: SLF001
        "",
    ]
    sections += [
        "## `curgen presets`",
        "",
        "Lists the bundled presets (size presets first) with the team each looks like, "
        "approximate monthly spend and resource count. Run one with "
        "`curgen run --preset NAME`.",
        "",
        _table(["Flag", "Default", "Description"], _option_rows(subcommands["presets"]._actions)),  # noqa: SLF001
        "",
    ]
    sections += [
        "## `curgen new`",
        "",
        "With no arguments, lists the scenario templates (see [templates](templates.md)). "
        "With a template name, copies it to `PATH` (default `TEMPLATE.yaml` in the current "
        "directory) for you to edit, and prints the commands to validate and run it. It never "
        "overwrites an existing file unless you pass `--force`.",
        "",
        _table(
            ["Argument", "Default", "Description"],
            _option_rows(subcommands["new"]._actions),  # noqa: SLF001
        ),
        "",
    ]
    sections += [
        "## `curgen query`",
        "",
        "Runs SQL over a finished run's output via DuckDB. The argument is a **run directory** "
        "— the one containing `cur2/` — not the `--output` parent, because `curgen run` creates "
        "a timestamped subdirectory per run.",
        "",
        _table(
            ["Argument", "Default", "Description"],
            _option_rows(subcommands["query"]._actions),
        ),  # noqa: SLF001
        "",
        "Every CUR 2.0 Parquet file under `cur2/` is registered as one view named `cur2`. "
        "When the run wrote FOCUS output (`curgen run --focus` or `--focus-version`, or "
        "`output.focus_enabled: true`), `focus` points at the highest version present and "
        "a versioned view (`focus_v1_2`, `focus_v1_4`, `focus_v1_5`) covers each file the run "
        "actually wrote.",
        "",
    ]
    sections += [
        "## `curgen score`",
        "",
        "Scores a detector's findings against a completed run's `ground_truth/anomalies.json`. "
        "Usage: `curgen score <run_dir> <findings_file> [--window-hours N] [--json] "
        "[--min-recall X] [--min-precision X]`. `<run_dir>` is the run directory containing "
        "`cur2/` and `ground_truth/`; `<findings_file>` is a `.json` array of objects or a "
        "`.csv` file with a header row. Each row needs `timestamp` and may supply `service`, "
        "`account_id` and `resource_id`. See "
        "[Test anomaly detection](../guides/anomaly-detection.md).",
        "",
        _table(
            ["Flag", "Default", "Description"],
            _option_rows(subcommands["score"]._actions),  # noqa: SLF001
        ),
        "",
    ]

    sections += [
        "## Exit codes",
        "",
        _table(
            ["Code", "Meaning"],
            [
                ["0", "Success"],
                [
                    "1",
                    "Bad scenario, unreadable pricing data, failed simulation, failed query, "
                    "bad `curgen score` input (missing run, answer key or findings file, or "
                    "malformed input), or `curgen new` could not write its file",
                ],
                [
                    "2",
                    "Bad command-line usage, or an unknown preset or template name",
                ],
                [
                    "3",
                    "`--strict` only: the run completed but a diagnostic fired (a scripted "
                    "event matched nothing, or a price fell back to a default). Output is still written",
                ],
                [
                    "4",
                    "`curgen score` only: a `--min-recall` or `--min-precision` threshold was "
                    "not met, or the ratio is null. The report is still printed",
                ],
            ],
        ),
    ]
    return _write("cli.md", "\n".join(sections))


# ------------------------------------------------------------------------ actions.md


#: Display names for the service mixin modules in ``curgen.director.services``.
SERVICE_LABELS = {
    "ec2": "EC2",
    "ebs": "EBS",
    "ebs_snapshots": "EBS Snapshots",
    "elb": "ELB",
    "lambda_function": "Lambda",
    "dynamodb": "DynamoDB",
    "eks": "EKS",
    "ecs": "ECS",
    "elasticache": "ElastiCache",
    "redshift": "Redshift",
    "opensearch": "OpenSearch",
    "rds": "RDS",
    "s3": "S3",
    "sns": "SNS",
    "sqs": "SQS",
    "nat_gateway": "NAT Gateway",
    "vpc": "Amazon VPC",
    "cloudfront": "CloudFront",
    "cloudwatch": "CloudWatch Metrics, Alarms and Dashboards",
    "cloudwatch_logs": "CloudWatch Logs",
    "kms": "KMS",
    "api_gateway": "API Gateway",
    "secrets_manager": "Secrets Manager",
    "sagemaker": "SageMaker",
    "athena": "Athena",
    "glue": "Glue",
    "commitments": "Commitments",
}

#: Mixin modules whose actions are listed under another module's service.
MODULE_SERVICES = {"aurora": "rds"}


ALL_SERVICES = "_core"


def _service_methods() -> dict[str, tuple[str, str]]:
    """Map every director service method name to ``(service, docstring)``.

    Each service is its own mixin module under ``curgen.director.services``, so
    the module that *defines* a method is the service that owns it. Methods
    inherited from ``DirectorCoreMixin`` are cross-service and are filed under
    ``ALL_SERVICES`` instead — without the ``__module__`` check an inherited
    generic like ``modify_tags`` would be attributed to whichever service module
    happened to sort first.
    """
    import importlib
    import inspect
    import pkgutil

    import curgen.director.services as services_pkg
    from curgen.director.core import DirectorCoreMixin

    found: dict[str, tuple[str, str]] = {}
    for name, fn in inspect.getmembers(DirectorCoreMixin, predicate=inspect.isfunction):
        found[name] = (ALL_SERVICES, (fn.__doc__ or "").strip())

    for module_info in pkgutil.iter_modules(services_pkg.__path__):
        module = importlib.import_module(f"{services_pkg.__name__}.{module_info.name}")
        for _, cls in vars(module).items():
            if not (inspect.isclass(cls) and cls.__module__ == module.__name__):
                continue
            for name, fn in inspect.getmembers(cls, predicate=inspect.isfunction):
                if fn.__module__ == module.__name__:
                    service = MODULE_SERVICES.get(module_info.name, module_info.name)
                    found.setdefault(name, (service, (fn.__doc__ or "").strip()))
    return found


def _singular(action: str) -> str:
    """`launch_instances` -> `launch_instance`. Actions are plural, methods are not."""
    if action.endswith("addresses"):
        return action.removesuffix("es")
    return action[:-1] if action.endswith("s") else action


def _first_doc_line(docstring: str) -> str:
    """The summary line of a docstring, cleaned for a table cell."""
    lines = [
        line.strip()
        for line in docstring.splitlines()
        if line.strip() and not line.strip().startswith(("Args", "Returns", "Raises", '"""'))
    ]
    return (lines[0] if lines else "").replace("|", "\\|")


def _action_index() -> dict[str, list[tuple[str, str]]]:
    """Group every action by owning service: ``{service: [(action, description)]}``."""
    methods = _service_methods()
    grouped: dict[str, list[tuple[str, str]]] = {}
    unresolved: list[str] = []
    for action in sorted(VALID_ACTIONS):
        entry = methods.get(action) or methods.get(_singular(action))
        if entry is None:
            unresolved.append(action)
            grouped.setdefault("_unresolved", []).append((action, ""))
            continue
        service, docstring = entry
        grouped.setdefault(service, []).append((action, _first_doc_line(docstring)))
    if unresolved:
        grouped["_unresolved"] = grouped.get("_unresolved", []) + [
            (a, "No owning director method found") for a in unresolved
        ]
    return grouped


def _target_label(action: str) -> str:
    """The resource type a selecting action is scoped to, for the actions table."""
    if action not in ACTION_TARGET_TYPES:
        return "creates"
    target = ACTION_TARGET_TYPES[action]
    return "any" if target is None else _humanize(target.__name__)


def gen_actions() -> Path:
    """Generate ``docs/reference/actions.md`` from ``scenario.VALID_ACTIONS``."""
    grouped = _action_index()
    sections = [
        "# Scripted Event Actions",
        "",
        f"Every action a `scripted_events` entry may use — **{len(VALID_ACTIONS)} in total** "
        f"across {len(SERVICE_LABELS)} services.",
        "",
        "Generated from `curgen.scenario.VALID_ACTIONS`, the same vocabulary the scenario "
        "loader validates against, so an action listed here cannot be rejected as invalid. "
        "Descriptions come from the docstring of the director method that implements the "
        "action. Every action here is asserted to have a dispatch branch in "
        "`FluxDirector._execute_scripted_event` by `tests/test_scenario_action_coverage.py`.",
        "",
        "To use one:",
        "",
        "```yaml",
        "scripted_events:",
        "  - hour: 12",
        "    action: stop_instances",
        "    count: 5",
        '    selector: "instance_type=t3.micro"',
        "```",
        "",
        "Which resources an action applies to is chosen by its `selector`; see "
        "[selectors.md](selectors.md). The selector is **scoped to the action's target type** "
        "(the *Targets* column, from `curgen.director.targets.ACTION_TARGET_TYPES`) before "
        "`count` is applied, so `selector: all` on `update_ecs_services` means every ECS "
        "service, not every resource. *Creates* means the action takes no selector.",
        "",
    ]

    order = sorted(grouped, key=lambda s: (s == "_unresolved", s == ALL_SERVICES, s))
    for service in order:
        if service == "_unresolved":
            continue
        label = "All services" if service == ALL_SERVICES else SERVICE_LABELS.get(service, service)
        sections += [
            f"## {label}",
            "",
            _table(
                ["Action", "Targets", "Description"],
                [[f"`{a}`", _target_label(a), d or "—"] for a, d in grouped[service]],
            ),
            "",
        ]

    if "_unresolved" in grouped:
        sections += [
            "## Unresolved",
            "",
            "> **Generator warning:** these actions have no matching director method, so their "
            "service and description could not be derived. This usually means an action was "
            "added to `VALID_ACTIONS` without a corresponding method.",
            "",
            _table(["Action"], [[f"`{a}`"] for a, _ in grouped["_unresolved"]]),
            "",
        ]

    sections += [
        "## Unknown actions fail loudly",
        "",
        "An unrecognised `action`, an unrecognised selector key, or an event scheduled at or "
        "past `simulation.duration_hours` is **rejected when the scenario loads**, not silently "
        "skipped. A selector that parses but matches nothing is the different case: the run "
        "still succeeds, and the miss is recorded in `manifest.json` under "
        "`diagnostics.zero_match_events`. A selected resource the action declines to change "
        "(wrong state, or a `PAY_PER_REQUEST` table for `update_table_capacity`) is recorded "
        "under `diagnostics.refused_actions`. Pass `--strict` to turn either into exit code 3.",
    ]
    return _write("actions.md", "\n".join(sections))


# ---------------------------------------------------------------------- selectors.md


def _humanize(model_name: str) -> str:
    """`EKSNodeGroupResource` -> `EKS Node Group`, for readable selector tables."""
    stem = model_name.removesuffix("Resource")
    out = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", stem)
    out = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", out)
    return out.replace("I Pv4", "IPv4 ")


#: Resource models that are simulator-internal rather than selectable services.
#: ``DataTransferResource`` is a synthetic billing side created by a declared
#: traffic flow, never a scripted-event target, and traffic-group selection
#: filters it out, so it must not appear in the user-facing selector tables.
_SYNTHETIC_RESOURCE_MODELS: frozenset[str] = frozenset({"DataTransferResource"})


def _selector_owners() -> dict[str, list[str]]:
    """Map each selector key to the resource models it can match.

    Synthetic billing models are excluded so the generated table stays the set of
    user-selectable services.
    """
    resource_models = [
        (name, cls)
        for name, cls in vars(models).items()
        if isinstance(cls, type)
        and hasattr(cls, "model_fields")
        and name.endswith("Resource")
        and name not in _SYNTHETIC_RESOURCE_MODELS
    ]
    owners: dict[str, list[str]] = {}
    for key in sorted(VALID_SELECTOR_KEYS):
        matched = sorted(
            _humanize(name) for name, cls in resource_models if selector_applies_to(key, cls)
        )
        owners[key] = matched
    return owners


def gen_selectors() -> Path:
    """Generate ``docs/reference/selectors.md`` from ``selector.VALID_SELECTOR_KEYS``."""
    owners = _selector_owners()
    unmapped = [k for k, v in owners.items() if not v]
    sections = [
        "# Selector Keys",
        "",
        f"Every non-tag selector key understood by `_matches_selector` — **{len(VALID_SELECTOR_KEYS)} "
        "in total**. A selector is a comma-separated list of `key=value` pairs; a resource must "
        "match every pair to be selected.",
        "",
        "```",
        'selector: "instance_type=t3.micro,state=running"',
        "```",
        "",
        "Generated from `curgen.selector.VALID_SELECTOR_KEYS`, the same set the scenario loader "
        "validates against, so an unknown key is rejected at load time with a did-you-mean "
        "suggestion rather than silently matching nothing.",
        "",
        "Tag selectors use a separate `tag:<key>=<value>` form and are **not** in this "
        "vocabulary — tag keys are arbitrary user data.",
        "",
        _table(
            ["Key", "Matches on"],
            [[f"`{k}`", ", ".join(v) if v else "—"] for k, v in owners.items()],
        ),
        "",
    ]
    if unmapped:
        sections += [
            "> **Generator warning:** these keys could not be attributed to a resource model: "
            f"{', '.join(f'`{k}`' for k in unmapped)}. That usually means a new key was added to "
            "`VALID_SELECTOR_KEYS` without a matching model field.",
            "",
        ]
    sections += [
        "## Generic keys",
        "",
        "`all`, `tag:<key>=<value>`, `state=<state>` and `resource_type=<service>` work against "
        "every service. Everything else is service-specific — `instance_type` is an EC2 field, "
        "`runtime` is Lambda's, and so on.",
    ]
    return _write("selectors.md", "\n".join(sections))


# ------------------------------------------------------------------------- demand.md


def _demand_kind(row: Any) -> str:
    """Label how one demand attribute responds: storage growth, damped or full curve."""
    if row.kind == "storage":
        return "storage growth"
    return "damped" if row.damped else "full curve"


def gen_demand() -> Path:
    """Generate ``docs/reference/demand.md`` from the demand service and attribute tables."""
    variable_types = sorted(DEMAND_VARIABLE_SERVICES)
    fixed_types = sorted(DEMAND_FIXED_SERVICES)
    variable_rows = [
        [f"`{resource_type}`", f"`{row.name}`", _demand_kind(row)]
        for resource_type in variable_types
        for row in DEMAND_ATTRIBUTES[resource_type]
    ]
    fixed_rows = [
        [f"`{resource_type}`", DEMAND_FIXED_SERVICES[resource_type]]
        for resource_type in fixed_types
    ]
    sections = [
        "# Demand Inventory",
        "",
        "Which metered usage dimensions the demand process varies and which it leaves flat — "
        f"**{len(variable_types)} variable resource types** ({len(variable_rows)} metered "
        f"attributes) and **{len(fixed_types)} fixed resource types**.",
        "",
        "Generated from `curgen.demand.DEMAND_VARIABLE_SERVICES`, "
        "`curgen.demand.DEMAND_FIXED_SERVICES` and "
        '`curgen.director.demand.DEMAND_ATTRIBUTES`. "Variable" means the demand curve is '
        "on by default and mutates the listed attribute's **quantity** before an hour is "
        "rendered, never its rate, so CUR 2.0, FOCUS and ground truth all see the same "
        'interval ledger. A "full curve" attribute follows the weekly/business-hours curve '
        'and daily noise; a "damped" attribute follows it at half the swing, because '
        'capacity autoscales without matching load; a "storage growth" attribute '
        "accumulates once per UTC day instead of following the working week. A fixed "
        "resource type keeps whatever value its create or update path gave it. Cadence and "
        "the other demand settings are described in "
        "[`docs/scenarios.md`](../scenarios.md#demand).",
        "",
        "## Variable resource types",
        "",
        _table(["Resource type", "Metered attribute", "Kind"], variable_rows),
        "",
        "Fixed-fee components of a variable resource type — the ELB and NAT gateway hourly "
        "fees, the KMS key monthly fee, Secrets Manager's per-secret fee, AWS Support and "
        "every RI/SP row — also stay flat; only the metered attributes above move.",
        "",
        "## Fixed resource types",
        "",
        _table(["Resource type", "Reason it stays flat"], fixed_rows),
    ]
    return _write("demand.md", "\n".join(sections))


# ------------------------------------------------------------------------ pricing.md


def _flatten(node: Any, prefix: str = "") -> list[tuple[str, Any]]:
    """Flatten a pricing subtree into ``(dotted_path, scalar)`` pairs."""
    if not isinstance(node, dict):
        return [(prefix, node)] if prefix else []
    rows: list[tuple[str, Any]] = []
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            rows.extend(_flatten(value, path))
        else:
            rows.append((path, value))
    return rows


def _fmt(value: Any) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _platform_premium_rows(premiums: dict[str, Any]) -> list[str]:
    """Render ``platform_premiums`` as one compact table: instance type -> premium.

    A premium is per instance type, identical in every region, so one row per
    (service, operating system, tenancy, type) covers the whole snapshot.
    """
    rows = [
        [f"`{instance_type}`", f"{os_name} / {tenancy}", str(premium)]
        for _service, by_os in sorted(premiums.items())
        for os_name, by_tenancy in sorted(by_os.items())
        for tenancy, types in sorted(by_tenancy.items())
        for instance_type, premium in sorted(types.items())
    ]
    if not rows:
        return [
            "This snapshot carries no `platform_premiums`, so every non-Linux/Shared EC2 "
            "rate falls back to the Linux rate and is recorded as a pricing fallback."
        ]
    return [_table(["Instance type", "Operating system / tenancy", "USD per hour added"], rows)]


def _inter_region_rows(rates: dict[str, Any]) -> list[str]:
    """Render ``data_transfer.inter_region_per_gb``: a row per source region.

    Exceptions are grouped by rate, because one rate usually covers a whole geography.
    """
    rows = []
    for source, entry in sorted(rates.items()):
        by_rate: dict[float, list[str]] = {}
        for destination, rate in sorted(entry.get("exceptions", {}).items()):
            by_rate.setdefault(rate, []).append(f"`{destination}`")
        exceptions = [f"{_fmt(rate)}: {', '.join(to)}" for rate, to in sorted(by_rate.items())]
        if entry.get("unpriced"):
            exceptions.append(f"no AWS rate: {', '.join(f'`{to}`' for to in entry['unpriced'])}")
        rows.append([f"`{source}`", _fmt(entry["default"]), "; ".join(exceptions) or "—"])
    return [_table(["From region", "USD per GB sent", "Destinations that differ"], rows)]


def gen_pricing() -> Path:
    """Generate ``docs/reference/pricing.md`` from ``pricing/aws_pricing.json``."""
    data = json.loads(PRICING_PATH.read_text())
    services: dict[str, Any] = data["services"]
    provenance: dict[str, Any] = data.get("provenance", {})

    region_sets = {service: sorted(regions) for service, regions in services.items()}
    reference_regions = max(region_sets.values(), key=len, default=[])
    same_coverage = all(set(regions) == set(reference_regions) for regions in region_sets.values())

    coverage_rows = [
        [
            f"`{service}`",
            len(regions),
            len(
                _flatten(services[service].get("us-east-1", next(iter(services[service].values()))))
            ),
        ]
        for service, regions in sorted(region_sets.items())
    ]

    offers = provenance.get("offers", {})
    omitted = provenance.get("omitted", [])
    constants = provenance.get("constants", [])
    derived = provenance.get("derived", [])

    sections = [
        "# Pricing Reference",
        "",
        f"Generated from `pricing/aws_pricing.json` (schema version `{data['version']}`, "
        f"`last_updated` **{data['last_updated']}**).",
        "",
        "This is a **snapshot**, not a live price list. It is produced outside this "
        "repository from the public AWS Price List offer files, in the layout "
        "`pricing/aws_pricing.schema.json` defines, and only replaces the bundled file "
        "through `make import-pricing`, which validates it first. Refresh it out of band; "
        "no run or test fetches prices.",
        "",
        "## Provenance",
        "",
        _table(
            ["Field", "Value"],
            [
                ["Source", f"`{provenance.get('source', '—')}`"],
                ["Currency", f"`{provenance.get('currency', '—')}`"],
                ["Price type", provenance.get("price_type", "—")],
                ["Price effective date", f"`{provenance.get('price_effective_date', '—')}`"],
                ["Region policy", provenance.get("region_policy", "—")],
                ["Generator version", f"`{provenance.get('generator_version', '—')}`"],
                ["Exported services", str(len(provenance.get("exported_services", [])))],
                [
                    "Preserved services",
                    ", ".join(provenance.get("preserved_services", [])) or "none",
                ],
            ],
        ),
        "",
        "### Offer publication dates",
        "",
        "Every AWS offer the artifact draws on is dated from its own offer file.",
        "",
        _table(
            ["AWS offer", "Publication date"],
            [[f"`{offer}`", f"`{date}`"] for offer, date in sorted(offers.items())],
        ),
        "",
        "### Deliberately omitted keys",
        "",
        "These schema keys have no AWS source in the offer files. CURGen falls back on "
        "them and records the fallback as a diagnostic; they are never filled with a "
        "fabricated price.",
        "",
        "<details>",
        f"<summary>{len(omitted)} omitted key glob(s)</summary>",
        "",
        "```",
        *omitted,
        "```",
        "",
        "</details>",
        "",
        "### Constants and derived values",
        "",
        f"**Constants** (AWS product specifications, not prices): "
        f"{', '.join(f'`{item}`' for item in constants) or 'none'}.",
        "",
        f"**Derived** (computed from other exported values by a documented formula): "
        f"{', '.join(f'`{item}`' for item in derived) or 'none'}.",
        "",
        "<details>",
        "<summary>Curation notes</summary>",
        "",
        provenance.get("curation_notes", "—"),
        "",
        "</details>",
        "",
        "## Region coverage",
        "",
    ]

    if same_coverage:
        sections += [
            f"**All {len(services)} services carry the same {len(reference_regions)} standard "
            "AWS regions**, GovCloud included; Local Zones, Wavelength Zones and Outposts "
            "are excluded. A region block is complete or absent, so a service never half-covers "
            "a region.",
            "",
        ]
    else:
        sections += [
            "Services do not all share the same region set. See the per-service table below.",
            "",
        ]

    sections += [
        _table(["Service", "Regions", "Priced fields (us-east-1)"], coverage_rows),
        "",
        "<details>",
        f"<summary>{len(reference_regions)} region codes</summary>",
        "",
        "```",
        *reference_regions,
        "```",
        "",
        "</details>",
        "",
        "A few keys are omitted in individual regions (for example, SNS FIFO in GovCloud). "
        "Those exceptions are the region-specific entries in `provenance.omitted` above.",
        "",
        "## EC2 platform premiums",
        "",
        "An EC2 instance on another operating system or tenancy costs its Linux/Shared "
        "`hourly_price` plus one premium from the top-level `platform_premiums`: a per-instance-"
        "type delta that is identical in every region where the type is sold, so it is listed "
        "once here rather than per region. A type absent from a platform has no rate on it, and "
        "CURGen falls back to the Linux rate and records a pricing fallback.",
        "",
        *_platform_premium_rows(data.get("platform_premiums", {})),
        "",
    ]

    data_transfer: dict[str, Any] = data.get("data_transfer", {})
    sections += [
        "## Data transfer",
        "",
        "Traffic between Availability Zones of one region costs "
        f"**{_fmt(data_transfer.get('regional_per_gb'))}** USD per GB in each direction, in every "
        "region. Traffic between regions is charged once, to the sending region, at the rate "
        "below; the receiving region's usage is free. A destination that is not listed as "
        "different costs the source region's usual rate.",
        "",
        *_inter_region_rows(data_transfer.get("inter_region_per_gb", {})),
        "",
    ]

    global_block: dict[str, Any] = data.get("global", {})
    sections += [
        "## Global (region-independent) values",
        "",
        "These values are identical in every region, so they are stored once in the top-level "
        "`global` block instead of being repeated in each region block. The EKS "
        "extended-support surcharge and the vCPU count of every RDS DB instance class live "
        "here; a value that varies by region stays under `services.<service>.<region>`.",
        "",
        _table(
            ["Field", "Value"],
            [[f"`global.{path}`", _fmt(value)] for path, value in sorted(_flatten(global_block))],
        ),
        "",
        "## Services",
        "",
        "Each service section shows its **`us-east-1`** block. Every other exported region "
        "carries the same schema keys, with regional values; `pricing/aws_pricing.json` is "
        "authoritative for all 36 regions.",
        "",
    ]

    for service in sorted(services):
        regions = services[service]
        representative = "us-east-1" if "us-east-1" in regions else sorted(regions)[0]
        rows = sorted(_flatten(regions[representative]))
        sections += [
            f"### `{service}`",
            "",
            f"{len(regions)} regions; {len(rows)} priced field(s) in `{representative}`.",
            "",
            _table(["Field", "Value"], [[f"`{path}`", _fmt(value)] for path, value in rows]),
            "",
        ]

    return _write("pricing.md", "\n".join(sections))


# ------------------------------------------------------------------------ schema.md


def gen_schema() -> Path:
    """Generate ``docs/reference/schema.md`` from ``schemas/*.json``."""
    sections = [
        "# Schema Reference",
        "",
        "Generated from `schemas/cur2_columns.json` and `schemas/focus_v1_*_columns.json`, "
        "which are the pinned source of truth: "
        "`curgen.schemas` builds its pyarrow schemas from these files rather than "
        "hand-deriving them in code.",
        "",
        "Every pinned column is written to the Parquet output, in this order. Columns CURGen does "
        "not populate today are still present and correctly typed — a CUR 2.0 consumer expects the "
        "full data dictionary, not a subset. `in_scope: false` means **not populated today**, not "
        "unsupported: the column ships in the schema and a later change may start filling it. "
        "CUR 2.0 columns are alphabetical by name; its timestamps are UTC wall-clock values in "
        "timezone-naive Parquet timestamps, non-nullable numbers are `0.0` where they do not apply, "
        "non-nullable strings are never null, blank nullable strings are null and map columns are "
        "never null (an empty map when empty).",
        "",
        "FOCUS columns also carry the specification's requirement level — `Mandatory`, "
        "`Conditional`, `Recommended` or `Optional` — as `level` metadata in each "
        "`schemas/focus_v1_*_columns.json` file. It is spec metadata only: it does not change "
        "the Parquet schema, which is identical whether or not a record declares a level. "
        "CUR 2.0 has no equivalent notion, so its table has no Level column. FOCUS v1.2 is "
        "pinned from AWS's own export table, `FOCUS_1_2_AWS`; its three `x_` columns are AWS's "
        "and have no level.",
        "",
    ]

    for label, path in SCHEMA_PATHS.items():
        columns: list[dict[str, Any]] = json.loads(path.read_text())
        in_scope = [c for c in columns if c.get("in_scope")]
        out_scope = [c for c in columns if not c.get("in_scope")]
        has_levels = any(c.get("level") for c in columns)
        sections += [
            f"## {label} — {len(columns)} columns",
            "",
            f"{len(in_scope)} in scope, {len(out_scope)} present but not populated. "
            f"File: `schemas/{path.name}`.",
            "",
        ]
        by_group: dict[str, list[dict[str, Any]]] = {}
        for column in columns:
            by_group.setdefault(str(column.get("group", "other")), []).append(column)
        rows = []
        for group in sorted(by_group):
            members = by_group[group]
            scope = sum(1 for m in members if m.get("in_scope"))
            rows.append(
                [
                    f"`{group}`",
                    f"{scope} / {len(members)}",
                    ", ".join(
                        f"`{m['column_name']}`"
                        for m in sorted(members, key=lambda m: m["column_name"])
                    ),
                ]
            )
        detail_headers = ["Column", "Type", "Nullable"]
        if has_levels:
            detail_headers.append("Level")
        detail_headers += ["In scope", "Description"]
        detail_rows = []
        for c in columns:
            row = [
                f"`{c['column_name']}`",
                f"`{c['type']}`",
                "yes" if c.get("nullable", True) else "no",
            ]
            if has_levels:
                row.append(str(c.get("level") or "—"))
            row += [
                "yes" if c.get("in_scope") else "no",
                (c.get("description") or "").replace("\n", " ").replace("|", "\\|"),
            ]
            detail_rows.append(row)
        sections += [
            _table(["Group", "In scope / total", "Columns"], rows),
            "",
            "<details>",
            "<summary>"
            + (
                "All columns, with type, nullability, requirement level, scope and description"
                if has_levels
                else "All columns, with type, nullability, scope and description"
            )
            + "</summary>",
            "",
            _table(detail_headers, detail_rows),
            "",
            "</details>",
            "",
        ]

    return _write("schema.md", "\n".join(sections))


# ---------------------------------------------------------------------- pricing-schema.md


def _schema_resolve(node: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """Follow local ``$ref``s, merging sibling keywords over the referenced definition."""
    while "$ref" in node:
        target = schema["$defs"][node["$ref"].removeprefix("#/$defs/")]
        node = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
    return node


def _schema_rows(
    node: dict[str, Any], schema: dict[str, Any], path: str, required: bool, planned: bool
) -> list[list[str]]:
    """One row per priced leaf: path, required, unit, bounds."""
    node = _schema_resolve(node, schema)
    planned = planned or bool(node.get("x-planned"))
    if node.get("type") in ("number", "integer"):
        low = node.get("exclusiveMinimum")
        high = node.get("exclusiveMaximum")
        bounds = f"{low} < x" + (f" < {high}" if high is not None else "")
        flags = ("yes" if required else "no") + (" (planned)" if planned else "")
        return [[f"`{path}`", flags, node.get("x-unit", ""), bounds]]
    rows: list[list[str]] = []
    needed = set(node.get("x-required", []))
    for key, sub in node.get("properties", {}).items():
        rows += _schema_rows(sub, schema, f"{path}.{key}" if path else key, key in needed, planned)
    entry = node.get("additionalProperties")
    if isinstance(entry, dict):
        name = "<key>"
        entry_rows = _schema_rows(entry, schema, f"{path}.{name}" if path else name, False, planned)
        # A map can still require specific keys (Lambda's memory sizes).
        required_keys = sorted(needed - set(node.get("properties", {})), key=lambda k: (len(k), k))
        if required_keys:
            for row in entry_rows:
                row[1] = "for " + ", ".join(f"`{k}`" for k in required_keys)
        rows += entry_rows
    return rows


def gen_pricing_schema() -> Path:
    """Generate ``docs/reference/pricing-schema.md`` from ``pricing/aws_pricing.schema.json``."""
    schema: dict[str, Any] = json.loads(PRICING_SCHEMA_PATH.read_text())
    services = schema["properties"]["services"]["properties"]
    sections = [
        "# Pricing Schema Reference",
        "",
        "Generated from `pricing/aws_pricing.schema.json`, the contract for the pricing data in "
        "`pricing/aws_pricing.json`. It lists every key `PricingLoader` reads; "
        "`tests/test_pricing_schema.py` fails if the loader and the schema disagree in either "
        "direction. `scripts/import_pricing.py` validates a new pricing artifact against it "
        "before the artifact replaces the bundled one.",
        "",
        "Paths are relative to `services.<service>.<region>`, except the `platform_premiums`, "
        "`data_transfer` and `global` sections, which are top-level siblings of `services`. `<key>` is a map key: an "
        "instance type, engine, node type or memory size. **Required** means a complete region "
        "block must carry the key unless the artifact lists it in `provenance.omitted`; *planned* "
        "keys are requested but not read yet. Each exported service's AWS offer must be dated in "
        "`provenance.offers`.",
        "",
    ]

    premiums = schema["properties"].get("platform_premiums")
    if premiums is not None:
        sections += [
            "## `platform_premiums`",
            "",
            "Top-level and not per region: the delta that turns an EC2 instance type's "
            "Linux/Shared `hourly_price` into its rate on another operating system and tenancy. "
            "A type present has that platform; a type absent has no rate for it and CURGen falls "
            "back to the Linux/Shared rate with a diagnostic.",
            "",
            _table(
                ["Path", "Required", "Unit", "Bounds"],
                _schema_rows(premiums, schema, "platform_premiums", False, False),
            ),
            "",
        ]

    data_transfer = schema["properties"].get("data_transfer")
    if data_transfer is not None:
        sections += [
            "## `data_transfer`",
            "",
            "Top-level and not per service: what traffic between Availability Zones and between "
            "regions costs. The first `<key>` under `inter_region_per_gb` is the source region and "
            "the one under `exceptions` a destination. A source region can also list `unpriced` "
            "destinations, which AWS publishes no rate for; they bill `default` with a diagnostic.",
            "",
            _table(
                ["Path", "Required", "Unit", "Bounds"],
                _schema_rows(data_transfer, schema, "data_transfer", False, False),
            ),
            "",
        ]

    global_schema = schema["properties"].get("global")
    if global_schema is not None:
        global_block = _schema_resolve(global_schema, schema)
        sections += [
            "## `global`",
            "",
            "Region-independent values, identical in every region: they are stored once at the top "
            "level instead of under each region block. `scripts/import_pricing.py` requires these "
            "keys too, and refuses an artifact that drops one.",
            "",
            _table(
                ["Path", "Required", "Unit", "Bounds"],
                _schema_rows(global_block, schema, "global", True, False),
            ),
            "",
        ]

    for service in sorted(services):
        block = _schema_resolve(services[service]["additionalProperties"], schema)
        offers = ", ".join(f"`{o}`" for o in services[service].get("x-offers", []))
        sections += [f"## `{service}`", "", f"AWS offer: {offers}.", ""]
        if block.get("description"):
            sections += [block["description"], ""]
        rows = _schema_rows(block, schema, "", True, False)
        sections += [_table(["Path", "Required", "Unit", "Bounds"], rows), ""]
    return _write("pricing-schema.md", "\n".join(sections))


def gen_presets() -> Path:
    """Render the preset catalog, the same data ``curgen presets`` prints."""
    rows = [
        [
            f"`{preset.name}`",
            preset.category,
            preset.team,
            f"${preset.monthly_spend_usd:,.0f}",
            f"{preset.resources:,}",
            preset.summary,
        ]
        for preset in list_presets()
    ]
    sections = [
        "# Presets",
        "",
        "Monthly spend and resource counts are measured from a real 30-day run, rounded in the",
        "catalog, and checked by `tests/test_preset_catalog.py`. Resources counts everything",
        "created during the run, including short-lived instances.",
        "",
        _table(["Preset", "Kind", "Looks like", "Monthly spend", "Resources", "What it is"], rows),
    ]
    return _write("presets.md", "\n".join(sections))


def gen_templates() -> Path:
    """Render the template catalog, the same data ``curgen new`` prints."""
    rows = [
        [f"`{template.name}`", f"`scenarios/templates/{template.file}`", template.summary]
        for template in list_templates()
    ]
    sections = [
        "# Scenario templates",
        "",
        "Starting points for your own scenario. `curgen new TEMPLATE [PATH]` copies one for you "
        "to edit; each file begins with a comment saying what it models and which keys to "
        "change first. Every template runs cleanly under `--strict`, checked by "
        "`tests/test_templates.py`.",
        "",
        _table(["Template", "File", "Start here when you want"], rows),
    ]
    return _write("templates.md", "\n".join(sections))


# ------------------------------------------------------------------------------ main

GENERATORS = {
    "cli.md": gen_cli,
    "presets.md": gen_presets,
    "templates.md": gen_templates,
    "actions.md": gen_actions,
    "selectors.md": gen_selectors,
    "demand.md": gen_demand,
    "pricing.md": gen_pricing,
    "pricing-schema.md": gen_pricing_schema,
    "schema.md": gen_schema,
}


def generate() -> list[Path]:
    """Generate every reference document. Returns the paths written."""
    return [generator() for generator in GENERATORS.values()]


def main() -> int:
    """CLI entry point: regenerate all documents, or a named subset with --check."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if any generated file is missing or stale, without writing.",
    )
    parser.add_argument(
        "only",
        nargs="*",
        choices=sorted(GENERATORS),
        help="Regenerate only these documents (default: all).",
    )
    args = parser.parse_args()

    targets = {name: GENERATORS[name] for name in (args.only or GENERATORS)}

    if args.check:
        stale = []
        for name, generator in targets.items():
            path = OUTPUT_DIR / name
            if not path.exists():
                stale.append(f"{name}: missing")
                continue
            before = path.read_text()
            generator()
            if path.read_text() != before:
                stale.append(f"{name}: stale")
        if stale:
            print("Generated docs are out of date:", file=sys.stderr)
            for entry in stale:
                print(f"  {entry}", file=sys.stderr)
            print("\nRun: uv run python scripts/gen_docs.py", file=sys.stderr)
            return 1
        print(f"{len(targets)} generated document(s) up to date.")
        return 0

    for path in (generator() for generator in targets.values()):
        print(f"wrote {path.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
