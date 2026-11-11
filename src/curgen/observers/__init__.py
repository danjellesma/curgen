"""Observer plugins for CURGen data export."""

from curgen.observers.base import Observer
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver

__all__ = [
    "Observer",
    "CUR2Observer",
    "GroundTruthObserver",
]
