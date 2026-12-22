"""The dashboard has words for every check the gateway records (US-06b.3).

An action's timeline names each check by the name the gateway writes in the trail,
so a check added to the gateway must get words on the dashboard too.
"""

import sentinel_gateway.pipeline  # noqa: F401  (imports every check)
from dashboard.wording import ACTOR, CHECK
from sentinel_gateway.checks import REQUEST_SHAPE, Check
from sentinel_gateway.explanations import ACTOR as EXPLANATION_ACTOR
from sentinel_gateway.service import ACTOR as GATEWAY_ACTOR


def every_check(kind=Check):
    """The gateway's own checks; stand-ins defined by tests are left out."""
    for subclass in kind.__subclasses__():
        if subclass.__module__.startswith("sentinel_gateway."):
            yield subclass
        yield from every_check(subclass)


def test_every_check_the_gateway_records_has_words():
    names = {check.name for check in every_check()} | {REQUEST_SHAPE}

    assert names == set(CHECK)


def test_every_service_that_writes_to_the_trail_has_words():
    assert {GATEWAY_ACTOR, EXPLANATION_ACTOR} == set(ACTOR)
