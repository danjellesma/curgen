"""Deterministic Hypothesis settings profile shared by CURGen's property tests.

Not a ``test_*.py`` module (pytest's ``python_files`` glob will not collect
it), so it is imported for its side effect: registering and loading a "ci"
profile before any ``@given``-decorated test in the importing module runs.

``derandomize=True`` pins Hypothesis's own internal example-selection PRNG so
the *set* of examples explored is identical across runs and machines -- this
is on top of, not a replacement for, CURGen's own ``Random(scenario.seed)``
determinism (see CONTRIBUTING.md's Determinism section). Without it, a property
test could pass locally and fail in CI (or vice versa) purely because
Hypothesis tried a different example, which would look exactly like a
simulation-determinism regression and cost real time to rule out.

``deadline=None`` because the simulation-running tests in
``test_simulation_properties.py`` build a scenario and run a real
``FluxDirector`` per example -- wall-clock time varies with host load, and
Hypothesis's default per-example deadline is meant to catch algorithmic
blowups, not to gate on machine speed.

Usage: ``from tests._hypothesis_profiles import load_ci_profile`` at module
import time, then call ``load_ci_profile()`` once (or simply rely on the
module-level ``load_profile`` call below -- importing the module is enough).
"""

from __future__ import annotations

from hypothesis import settings

settings.register_profile(
    "ci",
    derandomize=True,
    max_examples=50,
    deadline=None,
    print_blob=True,
)

settings.load_profile("ci")


def load_ci_profile() -> None:
    """Re-assert the "ci" profile is active.

    Importing this module already loads it; this is for callers that want
    an explicit, readable statement of intent (e.g. after some other code
    path may have called ``settings.load_profile`` with a different name).
    """
    settings.load_profile("ci")
