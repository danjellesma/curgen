"""Curated model identity metadata for Amazon Bedrock models.

FOCUS 1.5 defines ``ModelFamily`` and ``ModelVersion`` on a SKU price, and both
are properties of the model as its developer defines them rather than strings
parsed reliably from a display name. This module holds the small, curated table
for the models in ``pricing/aws_pricing.json`` keyed by the model name the
pricing snapshot bills, so a model with no real version (``Nova Micro``,
``Command R``, ``gpt-oss-*``) omits ``ModelVersion`` and an unknown model omits
both properties instead of having a guess parsed out of its name.

``ModelDeveloper`` and ``ModelId`` come from the billed provider and model
strings directly, so only the family and version live here.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelIdentity:
    """Curated FOCUS ``ModelFamily`` and optional ``ModelVersion`` for a model.

    Attributes:
        family: FOCUS ``ModelFamily`` -- the developer's grouping of related
            models.
        version: FOCUS ``ModelVersion`` -- the version within that family, or
            ``None`` when the model has no version distinct from its family.
    """

    family: str
    version: str | None = None


#: Billed model name -> curated identity, covering every model in the snapshot.
MODEL_IDENTITIES: dict[str, ModelIdentity] = {
    "Qwen3 235B A22B 2507": ModelIdentity("Qwen3", "2507"),
    "Amazon Ergo 1.0": ModelIdentity("Amazon Ergo", "1.0"),
    "Nova 2.0 Lite": ModelIdentity("Nova Lite", "2.0"),
    "Nova 2.0 Pro": ModelIdentity("Nova Pro", "2.0"),
    "Nova Micro": ModelIdentity("Nova Micro"),
    "Claude 3 Haiku": ModelIdentity("Claude Haiku", "3"),
    "Claude Haiku 5.5": ModelIdentity("Claude Haiku", "5.5"),
    "Claude Opus 5.5": ModelIdentity("Claude Opus", "5.5"),
    "Claude Sonnet 5.5": ModelIdentity("Claude Sonnet", "5.5"),
    "Command R": ModelIdentity("Command R"),
    "Command R+": ModelIdentity("Command R+"),
    "DeepSeek v3.2": ModelIdentity("DeepSeek", "3.2"),
    "Gemma 3 27B": ModelIdentity("Gemma", "3"),
    "Llama 3.2 3B": ModelIdentity("Llama", "3.2"),
    "Llama 3.3 70B": ModelIdentity("Llama", "3.3"),
    "Llama 4 Maverick 17B": ModelIdentity("Llama", "4"),
    "Ministral 8B 3.0": ModelIdentity("Ministral", "3.0"),
    "Mistral Large 3": ModelIdentity("Mistral Large", "3"),
    "Kimi K3": ModelIdentity("Kimi", "K3"),
    "GPT-6.2 Sol": ModelIdentity("GPT Sol", "6.2"),
    "gpt-oss-120b": ModelIdentity("gpt-oss"),
    "gpt-oss-20b": ModelIdentity("gpt-oss"),
    "Grok 4.7": ModelIdentity("Grok", "4.7"),
}


def model_identity(model: str) -> ModelIdentity | None:
    """Return the curated identity for a billed model name, if there is one.

    Args:
        model: The model name as billed, e.g. ``"Claude Opus 5.5"``.

    Returns:
        The curated family and version, or ``None`` for an unknown model.
    """
    return MODEL_IDENTITIES.get(model)
