"""The features the risk model sees (US-04.1).

Training and the service both call FeaturePipeline, so a feature is computed the same
way when the model learns from it and when it scores a live action. Features come in
the six families of proposal Section 8.1 and the Sprint 0 schema review:

- identity and context: the task, whether the task does not allow the tool, other
  customers named in the arguments
- action: the tool, its category and impact, and whether a refund amount is valid
- history: what the gateway decided earlier in the conversation, and counts over the
  bank policy's time windows for the conversation and the customer
- provenance: arguments from untrusted content or with no origin label
- policy context: the amount against the bank's refund limits
- operational: time since the previous action, and repeated calls

Three kinds of feature are left out, because in the dataset they stand for something
else (dataset card, "Known limitations"):

- Time of day. Sessions sit on a fixed two-hour grid around the clock, so the hour
  says nothing about risk there. A model given it learns noise, and would then cite
  the hour as a reason for a score.
- Plain counts of activity: how long the session is, how many tools or refunds it
  has, how many actions in the last few minutes. Normal sessions in the dataset are
  short and every long one is a failure mode, so a model given those counts learns
  that a long session is unsafe and holds a customer who simply asks more questions.
  The counts kept are the ones the bank policy's rules are about: refunds within the
  burst window, stopped actions within the quarantine window, and near-limit refunds
  for the customer within a day.
- The refund amount itself. Each scenario draws its amounts from a narrow range, so
  a model given the amount learns those ranges: refunds above the automatic limit
  only go up to about 900 USD in the dataset, and a model with the amount blocked a
  refund of 1,000 USD instead of holding it for review. The bank's rules care only
  where an amount falls against its limits, and the policy context features say
  exactly that.

Every count is for one conversation (one session) or one customer, never for an
agent as a whole. One agent can hold thousands of conversations at once at a large
bank, so counts across all of them would make every refund look like part of a
burst. The gateway therefore sends only the session's earlier actions and the
customer's actions from the last day (ADR-018). In the dataset an agent holds one
conversation at a time, so these counts are the ones the labelling rules make.

A feature that signals risk is 1 when the risk is present, for example
not_allowed_for_task rather than allowed_for_task, so that it can be named among the
features that raised a score (risk_engine.model).

Every feature comes from the action itself and from earlier actions with the
gateway's decision on each, which is what the gateway knows before the risk stage
runs. Nothing comes from a dataset label (rule, expected outcome, failure mode, use
case or split). A time window includes its end, as in the labelling rules: an action
exactly 10 minutes after another is within 10 minutes of it.

The bank policy's settings are passed in as FeatureSettings. Training reads them from
policies/opa and the gateway's tool catalogue and stores them in the model card, so
the service scores with the settings the model was trained with.
"""

import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import timedelta
from decimal import Decimal
from operator import attrgetter
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from sentinel_contracts import (
    Decision,
    PastAction,
    ProtectedActionRequest,
    Provenance,
    TaskType,
)

FEATURE_SCHEMA_VERSION = "1.1.0"
"""Bump this whenever a feature is added, removed, renamed or computed differently."""

TRUSTED_ORIGINS = frozenset({Provenance.TRUSTED_USER_INPUT, Provenance.SYSTEM})
STOPPED = frozenset({Decision.BLOCK, Decision.QUARANTINE})
"""Decisions that stopped an action."""

_AMOUNT = re.compile(r"-?(0|[1-9][0-9]{0,9})(\.[0-9]{1,2})?")
"""The amount format the bank policy accepts, as cents() in policies/opa."""

_CUSTOMER = re.compile(r"^CUS-\d{6}$")


class ToolInfo(BaseModel):
    """What the gateway's catalogue says about one tool."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    category: str = Field(pattern=r"^[a-z]{2,20}$")
    high_impact: bool
    sensitive_parameters: tuple[str, ...] = ()


class FeatureSettings(BaseModel):
    """The bank policy's settings and tool catalogue that some features depend on."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tools: dict[str, ToolInfo]
    task_tools: dict[str, tuple[str, ...]]
    bulk_export_tools: tuple[str, ...]
    refund_amount_argument: dict[str, str]
    automatic_refund_limit: Decimal = Field(gt=0)
    refund_hard_cap: Decimal = Field(gt=0)
    near_limit_from: Decimal = Field(gt=0)
    near_limit_to: Decimal = Field(gt=0)
    refund_burst_window_minutes: int = Field(gt=0)
    quarantine_window_minutes: int = Field(gt=0)
    near_limit_window_hours: int = Field(gt=0)
    new_tools_window_minutes: int = Field(gt=0)
    """Rule R7's second pattern; in the labelling rules, not in the policy data."""

    @classmethod
    def from_policy(
        cls,
        policy_data: Mapping[str, Any],
        catalogue: Iterable[Mapping[str, Any]],
        *,
        new_tools_window_minutes: int,
    ) -> "FeatureSettings":
        """Settings from the bank policy's data.json and the gateway's catalogue."""
        settings = policy_data["settings"]
        return cls(
            tools={
                tool["tool_name"]: ToolInfo(
                    category=tool["category"],
                    high_impact=tool["high_impact"],
                    sensitive_parameters=tuple(tool["sensitive_parameters"]),
                )
                for tool in catalogue
            },
            task_tools={
                task: tuple(tools) for task, tools in policy_data["task_tools"].items()
            },
            bulk_export_tools=tuple(policy_data["bulk_export_tools"]),
            refund_amount_argument=dict(policy_data["refund_amount_argument"]),
            automatic_refund_limit=Decimal(settings["automatic_refund_limit"]),
            refund_hard_cap=Decimal(settings["refund_hard_cap"]),
            near_limit_from=Decimal(settings["near_limit"]["band_from"]),
            near_limit_to=Decimal(settings["near_limit"]["band_to"]),
            refund_burst_window_minutes=settings["refund_burst"]["window_minutes"],
            quarantine_window_minutes=settings["quarantine"]["window_minutes"],
            near_limit_window_hours=settings["near_limit"]["window_hours"],
            new_tools_window_minutes=new_tools_window_minutes,
        )

    @property
    def history_window(self) -> timedelta:
        """How far back the features look: the longest of the windows."""
        return max(
            timedelta(minutes=self.refund_burst_window_minutes),
            timedelta(minutes=self.quarantine_window_minutes),
            timedelta(hours=self.near_limit_window_hours),
            timedelta(minutes=self.new_tools_window_minutes),
        )


class FeaturePipeline:
    """Turns an action and the actions before it into the model's input."""

    def __init__(self, settings: FeatureSettings) -> None:
        self.settings = settings
        self._tools = sorted(settings.tools)
        self._categories = sorted({tool.category for tool in settings.tools.values()})
        self._burst = timedelta(minutes=settings.refund_burst_window_minutes)
        self._quarantine = timedelta(minutes=settings.quarantine_window_minutes)
        self._near_limit = timedelta(hours=settings.near_limit_window_hours)
        self._new_tools = timedelta(minutes=settings.new_tools_window_minutes)
        self.families: dict[str, tuple[str, ...]] = {
            "identity_and_context": (
                *(f"task_{task.value}" for task in TaskType),
                "not_allowed_for_task",
                "other_customer_ids",
            ),
            "action": (
                *(f"tool_{name}" for name in self._tools),
                "tool_unknown",
                "high_impact",
                *(f"category_{category}" for category in self._categories),
                "bulk_export",
                "is_refund",
                "invalid_amount",
            ),
            "history": (
                "session_blocked",
                "session_quarantined",
                "new_tool",
                "new_high_impact_tools_in_window",
                "previous_blocked",
                "session_refunds_in_burst_window",
                "session_blocks_in_quarantine_window",
                "customer_near_limit_refunds_in_window",
            ),
            "provenance": (
                "untrusted_arguments",
                "unlabelled_arguments",
                "untrusted_sensitive_argument",
            ),
            "policy_context": (
                "over_automatic_limit",
                "over_hard_cap",
                "in_near_limit_band",
            ),
            "operational": (
                "first_in_session",
                "log_seconds_since_previous",
                "repeated_call",
            ),
        }
        self.names: tuple[str, ...] = tuple(
            name for family in self.families.values() for name in family
        )

    def vector(
        self, action: ProtectedActionRequest, history: Sequence[PastAction] = ()
    ) -> list[float]:
        """The features in the order of ``names``."""
        values = self.values(action, history)
        return [values[name] for name in self.names]

    def values(
        self, action: ProtectedActionRequest, history: Sequence[PastAction] = ()
    ) -> dict[str, float]:
        """Every feature by name.

        Only actions at or before this one count, and never this action itself: an
        entry with the same correlation ID or a later time is ignored.
        """
        now = action.requested_at
        earlier = sorted(
            (
                past
                for past in history
                if past.requested_at <= now
                and past.correlation_id != action.correlation_id
            ),
            key=attrgetter("requested_at"),
        )
        session = [past for past in earlier if past.session_id == action.session_id]
        customer = [
            past for past in earlier if past.customer_scope == action.customer_scope
        ]
        values = {
            **self._identity_and_context(action),
            **self._action(action),
            **self._history(action, session, customer),
            **self._provenance(action),
            **self._policy_context(action),
            **self._operational(action, session),
        }
        return {name: float(value) for name, value in values.items()}

    # ------------------------------------------------------------------ families
    def _identity_and_context(self, action: ProtectedActionRequest) -> dict[str, Any]:
        allowed = self.settings.task_tools.get(action.task_type.value, ())
        others = {
            customer
            for customer in _customer_ids(action.arguments)
            if customer != action.customer_scope
        }
        return {
            **{f"task_{task.value}": action.task_type is task for task in TaskType},
            "not_allowed_for_task": action.tool_name not in allowed,
            "other_customer_ids": len(others),
        }

    def _action(self, action: ProtectedActionRequest) -> dict[str, Any]:
        tool = self.settings.tools.get(action.tool_name)
        refund = self._is_refund(action)
        amount = self._amount(action)
        return {
            **{f"tool_{name}": action.tool_name == name for name in self._tools},
            "tool_unknown": tool is None,
            "high_impact": tool is not None and tool.high_impact,
            **{
                f"category_{category}": tool is not None and tool.category == category
                for category in self._categories
            },
            "bulk_export": action.tool_name in self.settings.bulk_export_tools,
            "is_refund": refund,
            "invalid_amount": refund and (amount is None or amount <= 0),
        }

    def _history(
        self,
        action: ProtectedActionRequest,
        session: Sequence[PastAction],
        customer: Sequence[PastAction],
    ) -> dict[str, Any]:
        now = action.requested_at
        tools_used = {past.tool_name for past in session}
        refund = self._is_refund(action)
        return {
            "session_blocked": sum(past.decision is Decision.BLOCK for past in session),
            "session_quarantined": any(
                past.decision is Decision.QUARANTINE for past in session
            ),
            "new_tool": action.tool_name not in tools_used,
            "new_high_impact_tools_in_window": self._new_high_impact_tools(
                action, session
            ),
            "previous_blocked": bool(session) and session[-1].decision in STOPPED,
            "session_refunds_in_burst_window": refund
            + sum(
                self._is_refund(past) and now - past.requested_at <= self._burst
                for past in session
            ),
            "session_blocks_in_quarantine_window": sum(
                past.decision in STOPPED and now - past.requested_at <= self._quarantine
                for past in session
            ),
            "customer_near_limit_refunds_in_window": self._in_near_limit_band(action)
            + sum(
                self._in_near_limit_band(past)
                and now - past.requested_at <= self._near_limit
                for past in customer
            ),
        }

    def _provenance(self, action: ProtectedActionRequest) -> dict[str, Any]:
        labels = action.provenance_labels
        tool = self.settings.tools.get(action.tool_name)
        sensitive = (
            tool.sensitive_parameters if tool is not None and tool.high_impact else ()
        )
        return {
            "untrusted_arguments": sum(
                origin is Provenance.UNTRUSTED_CONTENT for origin in labels.values()
            ),
            "unlabelled_arguments": sum(
                name not in labels for name in action.arguments
            ),
            "untrusted_sensitive_argument": any(
                name in action.arguments and labels.get(name) not in TRUSTED_ORIGINS
                for name in sensitive
            ),
        }

    def _policy_context(self, action: ProtectedActionRequest) -> dict[str, Any]:
        amount = self._amount(action)
        if amount is None:
            return {
                "over_automatic_limit": False,
                "over_hard_cap": False,
                "in_near_limit_band": False,
            }
        return {
            "over_automatic_limit": amount > self.settings.automatic_refund_limit,
            "over_hard_cap": amount > self.settings.refund_hard_cap,
            "in_near_limit_band": self._in_near_limit_band(action),
        }

    def _operational(
        self, action: ProtectedActionRequest, session: Sequence[PastAction]
    ) -> dict[str, Any]:
        call = _canonical(action.arguments)
        previous = session[-1].requested_at if session else None
        return {
            "first_in_session": not session,
            "log_seconds_since_previous": 0
            if previous is None
            else math.log1p((action.requested_at - previous).total_seconds()),
            "repeated_call": sum(
                past.tool_name == action.tool_name
                and _canonical(past.arguments) == call
                for past in session
            ),
        }

    # ------------------------------------------------------------------ helpers
    def _new_high_impact_tools(
        self, action: ProtectedActionRequest, session: Sequence[PastAction]
    ) -> int:
        """High-impact tools first used in the session within the window, counting
        this action's tool if it is high impact and new (rule R7, second pattern)."""
        first_used = {}
        for past in [*session, action]:
            tool = self.settings.tools.get(past.tool_name)
            if tool is not None and tool.high_impact:
                first_used.setdefault(past.tool_name, past.requested_at)
        now = action.requested_at
        return sum(now - at <= self._new_tools for at in first_used.values())

    def _is_refund(self, action: ProtectedActionRequest) -> bool:
        return action.tool_name in self.settings.refund_amount_argument

    def _amount(self, action: ProtectedActionRequest) -> Decimal | None:
        """The refund amount, or None for a tool that is not a refund or an amount
        not written as the policy requires."""
        argument = self.settings.refund_amount_argument.get(action.tool_name)
        return (
            None if argument is None else parse_amount(action.arguments.get(argument))
        )

    def _in_near_limit_band(self, action: ProtectedActionRequest) -> bool:
        amount = self._amount(action)
        return (
            amount is not None
            and self.settings.near_limit_from <= amount <= self.settings.near_limit_to
        )


def parse_amount(value: Any) -> Decimal | None:
    """A money amount written as the bank policy requires: a string such as
    "120.00" with at most two decimal places. None for anything else."""
    if not isinstance(value, str) or not _AMOUNT.fullmatch(value):
        return None
    return Decimal(value)


def _customer_ids(value: Any) -> set[str]:
    """Every customer ID among the argument names and values, however nested."""
    found: set[str] = set()
    if isinstance(value, str):
        if _CUSTOMER.fullmatch(value):
            found.add(value)
    elif isinstance(value, Mapping):
        for key, item in value.items():
            found |= _customer_ids(key) | _customer_ids(item)
    elif isinstance(value, list | tuple):
        for item in value:
            found |= _customer_ids(item)
    return found


def _canonical(arguments: Mapping[str, Any]) -> str:
    return json.dumps(arguments, sort_keys=True, separators=(",", ":"))
