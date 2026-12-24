"""Asking what a service depends on whether it is ready (US-09.5).

tests/acceptance/test_stopped_dependency.py stops the real ones.
"""

import logging
import threading

import pytest

from sentinel_telemetry import readiness
from sentinel_telemetry.readiness import ASK_AGAIN_SECONDS, Dependency, all_ready


@pytest.fixture
def wait_at_most(monkeypatch):
    """Sets how long an answer may take. Where every question is answered, a long time
    costs nothing and keeps a busy machine from failing the test."""

    def seconds(number):
        monkeypatch.setattr(readiness, "ANSWER_SECONDS", number)

    return seconds


@pytest.fixture
def never():
    """A question nobody answers until the test ends, counting how often it is asked."""
    ended = threading.Event()
    asked = []

    def ask():
        asked.append(True)
        ended.wait(60)
        return True

    ask.asked, ask.ended = asked, ended
    yield ask
    ended.set()


def test_each_answer_is_in_the_order_asked():
    needs = [Dependency(str(ready), lambda r=ready: r) for ready in (True, 0, "yes")]

    assert all_ready(needs) == [True, False, True]


def test_all_are_asked_at_once(wait_at_most):
    """Each answers only when all three have been asked."""
    wait_at_most(30)
    together = threading.Barrier(3, timeout=10)

    needs = [Dependency(name, lambda: together.wait() >= 0) for name in "abc"]
    assert all_ready(needs) == [True, True, True]


def test_the_answer_does_not_wait_for_one_that_never_comes(wait_at_most, never):
    """The first two would be ready had it waited for them."""
    wait_at_most(2)

    answers = all_ready(
        [
            Dependency("the audit trail", never),
            Dependency("the record", never),
            Dependency("the bank policy", lambda: True),
        ]
    )

    assert answers == [False, False, True]


def test_an_open_question_is_joined_and_not_asked_again(wait_at_most, never):
    wait_at_most(0.2)
    trail = Dependency("the audit trail", never)

    assert [trail.ready() for _ in range(3)] == [False, False, False]
    assert len(never.asked) == 1

    wait_at_most(30)
    never.ended.set()
    assert trail.ready()


def test_a_question_open_for_too_long_is_asked_again(wait_at_most, never):
    wait_at_most(0.2)
    now = [100.0]
    trail = Dependency("the audit trail", never, clock=lambda: now[0])

    trail.ready()
    now[0] += ASK_AGAIN_SECONDS
    trail.ready()

    assert len(never.asked) == 2


def test_a_question_that_fails_is_a_no_and_is_logged(caplog):
    def ask():
        raise ConnectionError("no route")

    assert not Dependency("the risk engine", ask).ready()
    assert "could not ask whether the risk engine is ready" in caplog.text


def test_only_a_change_is_logged(caplog):
    answers = iter([True, False, False, True, True])
    opa = Dependency("the bank policy", lambda: next(answers))

    with caplog.at_level(logging.INFO, logger="sentinel_telemetry"):
        for _ in range(5):
            opa.ready()

    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        ("WARNING", "the bank policy is not ready"),
        ("INFO", "the bank policy is ready again"),
    ]
