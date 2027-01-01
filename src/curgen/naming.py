"""Plausible default resource names.

Scenario authors normally name their resources. When they leave a name out, the
director has to invent one. These helpers produce names a real engineering team
might have chosen (``payments-fn-1a2b3c``, ``/aws/lambda/orders-handler-1a2b3c``)
instead of ones built from the generator's own vocabulary.

Every name is derived from a single integer drawn from the seeded world RNG, so
the number of random draws per resource is unchanged and a given seed still
produces byte-identical output.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from random import Random
from typing import Final

#: Short service-ish words used as the leading part of a generated name.
_WORDS: Final[tuple[str, ...]] = (
    "orders",
    "billing",
    "auth",
    "search",
    "catalog",
    "payments",
    "users",
    "reports",
    "notifications",
    "inventory",
)

#: Name templates keyed by resource kind. ``{word}`` is a service-ish word and
#: ``{suffix}`` the draw in hex (at least six characters).
_TEMPLATES: Final[dict[str, str]] = {
    "bucket": "{word}-assets-{suffix}",
    "queue": "{word}-queue-{suffix}",
    "topic": "{word}-topic-{suffix}",
    "log-group": "/aws/lambda/{word}-handler-{suffix}",
    "api": "{word}-api-{suffix}",
    "secret": "{word}-secret-{suffix}",
    "bedrock": "{word}-llm-{suffix}",
    "redshift": "{word}-warehouse-{suffix}",
    "function": "{word}-fn-{suffix}",
    "table": "{word}-table-{suffix}",
    "database": "{word}-db-{suffix}",
    "cache": "{word}-cache-{suffix}",
    "sagemaker-endpoint": "{word}-model-{suffix}",
    "sagemaker-notebook": "{word}-notebook-{suffix}",
    "sagemaker-training": "{word}-training-{suffix}",
    "sagemaker-processing": "{word}-processing-{suffix}",
    "sagemaker-transform": "{word}-transform-{suffix}",
    "workgroup": "{word}-workgroup-{suffix}",
    "athena-capacity": "{word}-capacity-{suffix}",
    "glue-job": "{word}-etl-{suffix}",
    "glue-crawler": "{word}-crawler-{suffix}",
    "transit-gateway": "{word}-tgw-{suffix}",
    "metrics": "{word}-metrics-{suffix}",
    "alarm": "{word}-alarm-{suffix}",
    "dashboard": "{word}-dashboard-{suffix}",
}


def friendly_name(n: int, kind: str) -> str:
    """Build a plausible resource name from a single RNG draw.

    Args:
        n: The integer drawn from the seeded world RNG. It selects both the
            leading word and the hex suffix. The whole value is kept in the
            suffix, so distinct draws always give distinct names.
        kind: Resource kind, one of the keys of ``_TEMPLATES`` (``"bucket"``,
            ``"queue"``, ``"topic"``, ``"log-group"``, ``"api"``, ``"secret"``,
            ``"bedrock"``, ``"redshift"``, ``"function"``, ``"table"``,
            ``"database"``, ``"cache"``, ``"sagemaker-endpoint"``,
            ``"sagemaker-notebook"``, ``"sagemaker-training"``,
            ``"sagemaker-processing"``, ``"sagemaker-transform"``,
            ``"workgroup"``, ``"athena-capacity"``,
            ``"glue-job"``, ``"glue-crawler"``,
            ``"transit-gateway"``, ``"metrics"``, ``"alarm"``,
            ``"dashboard"``).

    Returns:
        The generated name, e.g. ``"payments-fn-1a2b3c"``.

    Raises:
        KeyError: If ``kind`` is not a known resource kind.
    """
    template = _TEMPLATES[kind]
    word = _WORDS[n % len(_WORDS)]
    return template.format(word=word, suffix=f"{n:06x}")


def batch_names(
    name: str | None,
    count: int,
    generate: Callable[[], str],
    rng: Random,
    *,
    fifo: bool = False,
) -> Iterator[str]:
    """Yield one resource name per instance created by a batch event.

    A single explicit name is kept verbatim and consumes no random draws. When
    ``count`` is greater than one an explicit name is treated as a base name
    and each instance gets a fresh seeded hex suffix so a batch cannot collide
    with itself. A trailing ``.fifo`` stays at the end (the suffix goes before
    it) for FIFO SQS queues and SNS topics. With no explicit name ``generate``
    is called once per instance, preserving today's random draws and output.

    Args:
        name: Configured name, or None/empty to generate one per instance.
        count: Number of resources the event creates.
        generate: Builds a fresh anonymous name with the action's existing
            draws.
        rng: Seeded world RNG supplying each batch suffix.
        fifo: Whether the created resources are FIFO (SQS queue/SNS topic).

    Returns:
        An iterator yielding one name per resource, in creation order.
    """
    stripped = name[:-5] if name and name.endswith(".fifo") else name
    has_fifo_suffix = fifo or (name is not None and name.endswith(".fifo"))
    for _ in range(count):
        if not name:
            yield generate()
        elif count == 1:
            yield name
        else:
            suffix = rng.randbytes(4).hex()
            yield f"{stripped}-{suffix}{'.fifo' if has_fifo_suffix else ''}"
