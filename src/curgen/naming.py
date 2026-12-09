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
            ``"database"``, ``"cache"``).

    Returns:
        The generated name, e.g. ``"payments-fn-1a2b3c"``.

    Raises:
        KeyError: If ``kind`` is not a known resource kind.
    """
    template = _TEMPLATES[kind]
    word = _WORDS[n % len(_WORDS)]
    return template.format(word=word, suffix=f"{n:06x}")
