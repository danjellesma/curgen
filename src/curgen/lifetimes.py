"""Tell apart resources that share one AWS ID at different times.

An ID built from a name (an S3 bucket, an SQS queue, an ECS service, ...) becomes free
again once its resource is deleted, so one run can hold several resources with the same
AWS ID, one after the other. Each of them is a *lifetime*.

Inside the simulation every lifetime needs its own identity, because the interval
ledger, demand state, change causes, delayed transitions and ground truth all key their
state by ``Resource.id``. :class:`curgen.world.WorldState` therefore gives a re-created
resource an ID with a lifetime suffix. The first lifetime keeps the plain AWS ID, so a
run that never reuses a name carries no suffix anywhere.

The suffix must never reach an output file. Write ``Resource.aws_id`` there, or
``BillingInterval.resource_id``, which the ledger has already converted.
"""

from __future__ import annotations

# A control character cannot occur in an AWS ID, so a suffix is never mistaken for part
# of a name. It also sorts below every character that can, which keeps a lifetime's
# position relative to other resources the same as its AWS ID's.
_LIFETIME_MARKER = "\x1f#"


def lifetime_id(aws_id: str, lifetime: int) -> str:
    """Return the simulation-internal ID of one lifetime of an AWS ID.

    Args:
        aws_id: The ID AWS reports for the resource.
        lifetime: 1 for the first resource with that ID, 2 for the next, and so on.

    Returns:
        ``aws_id`` itself for the first lifetime, otherwise ``aws_id`` with a suffix.
    """
    return aws_id if lifetime == 1 else f"{aws_id}{_LIFETIME_MARKER}{lifetime}"


def split_lifetime_id(internal_id: str) -> tuple[str, int]:
    """Split an internal ID into ``(AWS ID, lifetime)``; inverse of :func:`lifetime_id`."""
    aws_id, marker, lifetime = internal_id.partition(_LIFETIME_MARKER)
    return (aws_id, int(lifetime)) if marker else (internal_id, 1)
