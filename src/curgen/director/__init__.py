"""FluxDirector package - re-exports the public FluxDirector class.

The implementation is split across core.py (shared machinery + dispatcher)
and services/<svc>.py (one mixin per AWS service).
"""

from curgen.director.core import FluxDirector

__all__ = ["FluxDirector"]
