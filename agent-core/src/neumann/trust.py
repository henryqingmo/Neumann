"""Derived trust: how much to rely on a page, computed on every read and never stored.

Following OKF, nothing in frontmatter says "trust: high". Trust is a function of
the evidence (sources), who confirmed it (verified), its lifecycle (status,
superseded_by) and what freshness.check_freshness found today. A stored score
would go stale; this can't.
"""

from __future__ import annotations

from enum import StrEnum

from neumann.freshness import Signal
from neumann.page import Actor, Page


class Trust(StrEnum):
    CONFIRMED = "confirmed"  # a human checked it against its sources
    SOURCED = "sourced"  # cites evidence, but no human has confirmed it
    UNSOURCED = "unsourced"  # no evidence at all (only allowed for open questions)
    STALE = "stale"  # its date passed, or its evidence changed, vanished or couldn't be checked
    RETIRED = "retired"  # deprecated, or replaced by another page


# Signals that make a page stale. "repo-unknown" is a check that failed, so it counts too.
# URL sources produce no signal at all: they are unchecked by design and rely on stale_after.
STALENESS = {"expired", "source-changed", "source-missing", "repo-unknown", "dependency-stale"}


def is_human(actor: Actor) -> bool:
    return actor.by.startswith("human:")


def derive_trust(page: Page, signals: list[Signal]) -> Trust:
    """Decide one Trust value for a page. The order of the checks is the policy:

    1. Retired beats everything: a replaced or deprecated page shouldn't be fixed,
       only followed to its replacement, so whether its evidence moved doesn't matter.
    2. Stale beats confirmed: a confirmation covered the evidence as it was. If a
       teammate changes the cited code, the confirmation no longer applies.
    3. Only a human:<name> verifier confirms. A process like lint can check that
       citations resolve, not that the source supports the claim.
    """
    if page.status == "deprecated" or page.superseded_by:
        return Trust.RETIRED
    if any(signal.kind in STALENESS for signal in signals):
        return Trust.STALE
    if any(is_human(actor) and actor.page_revision == page.revision for actor in page.verified):
        return Trust.CONFIRMED
    return Trust.SOURCED if page.sources else Trust.UNSOURCED
