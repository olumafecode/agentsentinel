"""An action's timeline told in plain English (US-06b.3, ADR-025).

``tell`` turns the timeline the API serves into what the timeline screen shows: a
headline, how the action ended, and for each step a heading, sentences, the facts
behind them, the time and who or what took it, and the step's event, correlation ID
and link in the hash chain. The dashboard masks the timeline for analysts before it
is told, so nothing here sees a number it should not show.

Each step reads only the details its event holds; a detail that is missing is left
out of the sentence, so a malformed request is still told.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from dashboard import wording
from sentinel_contracts.timeline import (
    Timeline,
    TimelineOutcome,
    TimelineStage,
    TimelineStep,
)

STOPS = ("BLOCK", "QUARANTINE")
"""Decisions that stop an action, as settlement treats them before paying."""
SETTLED = {
    "approved": "was approved by staff",
    "rejected": "was rejected by staff",
    "expired": "lapsed: nobody decided it in time",
}
QUARANTINED_BECAUSE = {
    "repeated_violations": "after repeated violations",
    "kill_switch": "with the kill switch",
}
EXPLAINED_BY = {
    "llm": "Written by the explanation service's language model and checked against "
    "the policy sections it cites.",
    "fallback": "The explanation service's fixed wording, used when a written "
    "explanation cannot be trusted.",
}


@dataclass(frozen=True)
class Fact:
    label: str
    value: str


@dataclass(frozen=True)
class Link:
    href: str
    text: str


@dataclass(frozen=True)
class ToldStep:
    """One step, as the screen shows it."""

    sequence: int
    heading: str
    at: datetime
    by: str
    event_id: str
    event: str
    correlation_id: str
    event_hash: str | None
    previous_event_hash: str | None
    sentences: list[str] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)


@dataclass(frozen=True)
class Story:
    headline: str
    ending: str
    steps: list[ToldStep]


def tell(timeline: Timeline) -> Story:
    """The timeline as sentences, from what was asked to how it ended."""
    steps = []
    for step in timeline.steps:
        heading, sentences, facts, links = TELLERS[step.stage](step, step.details)
        steps.append(
            ToldStep(
                sequence=step.sequence,
                heading=heading,
                at=step.at,
                by=_by(step.actor),
                event_id=step.event_id,
                event=wording.word(wording.EVENT, step.event_type),
                correlation_id=step.correlation_id,
                event_hash=step.event_hash,
                previous_event_hash=step.previous_event_hash,
                sentences=[s for s in sentences if s],
                facts=facts,
                links=links,
            )
        )
    return Story(headline=_headline(timeline), ending=_ending(timeline), steps=steps)


Telling = tuple[str, list[str], list[Fact], list[Link]]
"""A step's heading, sentences, facts and links."""


def _request(_: TimelineStep, details: Mapping[str, Any]) -> Telling:
    agent = _text(details.get("agent_id"))
    claimed = _text(details.get("claimed_agent_id"))
    customer = _text(details.get("customer_id"))
    scope = _text(details.get("customer_scope"))
    if agent:
        who = f"Agent {agent} asked"
    elif claimed:
        who = f"An agent the gateway could not verify asked, naming itself {claimed}"
    else:
        who = "An agent the gateway could not verify asked"
    parts = [who]
    if customer or scope:
        parts.append(f" while serving customer {customer or scope}")
    task = _text(details.get("task_type"))
    if task:
        parts.append(f" on {wording.word(wording.TASK, task)}")
    session = _text(details.get("session_id"))
    if session:
        parts.append(f", in session {session}")
    sentences = ["".join(parts) + "."]
    if customer and scope and customer != scope:
        sentences.append(
            f"The request named customer {scope}, but the session is for {customer}."
        )
    error = _text(details.get("session_error"))
    if error:
        sentences.append(f"The customer's session could not be verified ({error}).")
    facts = []
    asked = _moment(details.get("requested_at"))
    if asked:
        facts.append(Fact("Sent by the agent", asked))
    return "What was asked", sentences, facts, []


def _tool_call(_: TimelineStep, details: Mapping[str, Any]) -> Telling:
    tool = _text(details.get("tool_name"))
    if tool is None:
        sentence = "The request named no tool the gateway could read."
    elif tool in wording.TOOL:
        sentence = f"It asked to {wording.TOOL[tool].lower()} ({tool})."
    else:
        sentence = f"It asked for a tool named {tool}."
    sentences = [sentence]
    arguments = details.get("arguments")
    facts = []
    if isinstance(arguments, Mapping):
        facts = [Fact(_label(name), _shown(value)) for name, value in arguments.items()]
        if not facts:
            sentences.append("It gave no details.")
    elif arguments is not None:
        facts = [Fact("Details", _shown(arguments))]
    return "The tool it called", sentences, facts, []


def _data_origin(_: TimelineStep, details: Mapping[str, Any]) -> Telling:
    labels = details.get("provenance_labels")
    if not isinstance(labels, Mapping):
        return (
            "Where each detail came from",
            ["The request did not say where its details came from."],
            [],
            [],
        )
    if not labels:
        return (
            "Where each detail came from",
            ["It gave no details, so there was nothing to label."],
            [],
            [],
        )
    facts = [
        Fact(_label(name), wording.word(wording.ORIGIN, label))
        for name, label in labels.items()
    ]
    untrusted = [name for name, label in labels.items() if label == "untrusted_content"]
    if untrusted:
        named = _listed(_label(name).lower() for name in untrusted)
        sentence = (
            f"{_capital(named)} came from a forwarded email or document,"
            " which the bank does not trust for sensitive details."
        )
    else:
        sentence = "Every detail came from the customer or the bank's records."
    return "Where each detail came from", [sentence], facts, []


def _policy(_: TimelineStep, details: Mapping[str, Any]) -> Telling:
    version = _text(details.get("policy_version"))
    checks = [c for c in _list(details.get("checks")) if isinstance(c, Mapping)]
    if version:
        sentences = [f"The gateway checked it against version {version} of the policy."]
    else:
        sentences = ["The gateway checked it."]
    if not checks:
        sentences.append("No checks were recorded.")
    facts = [Fact(_check_name(check), _check_result(check)) for check in checks]
    origins = details.get("sensitive_origins")
    if isinstance(origins, Mapping) and origins:
        facts.append(
            Fact(
                "Sensitive details",
                "; ".join(
                    f"{_label(name).lower()}, from "
                    f"{wording.word(wording.ORIGIN, label)}"
                    for name, label in origins.items()
                ),
            )
        )
    return "The gateway's checks", sentences, facts, []


def _risk(_: TimelineStep, details: Mapping[str, Any]) -> Telling:
    assessment = details.get("assessment")
    checks = [c for c in _list(details.get("checks")) if isinstance(c, Mapping)]
    version = _text(details.get("model_version"))
    model = f"The risk model (version {version})" if version else "The risk model"
    sentences = []
    facts = []
    if isinstance(assessment, Mapping) and _number(assessment.get("risk_score")):
        band = _text(assessment.get("risk_band"))
        rated = f", a {band} risk" if band else ""
        sentences.append(
            f"{model} scored it {_number(assessment.get('risk_score'))}{rated}."
        )
        thresholds = assessment.get("thresholds")
        if isinstance(thresholds, Mapping):
            review = _number(thresholds.get("review_threshold"))
            block = _number(thresholds.get("block_threshold"))
            if review and block:
                sentences.append(
                    f"For this agent, actions are held from {review}"
                    f" and blocked from {block}."
                )
        features = [_label(f).lower() for f in _list(assessment.get("top_features"))]
        if features:
            facts.append(Fact("Raised most by", _listed(features)))
    else:
        sentences.append(f"{model} gave no score.")
    for check in checks:
        found = _mapping(check.get("details"))
        if found.get("risk_engine") == "unavailable":
            sentences.append("The risk model could not be reached.")
        if found.get("record_only") is True:
            sentences.append(
                "An earlier check had already stopped the action,"
                " so the score was only recorded."
            )
        elif check.get("decision"):
            facts.append(Fact("What the score asked for", _check_result(check)))
    return "The risk score", sentences, facts, []


def _decision(_: TimelineStep, details: Mapping[str, Any]) -> Telling:
    decision = _text(details.get("decision"))
    sentences = []
    if decision:
        sentences.append(f"Decision: {wording.word(wording.VERDICT, decision)}.")
    summary = _text(details.get("summary"))
    if summary:
        sentences.append(_full_stop(summary))
    facts = _reasons(details)
    approval = _text(details.get("approval_id"))
    if approval:
        facts.append(Fact("Approval", approval))
    return "The decision", sentences, facts, []


def _approval(_: TimelineStep, details: Mapping[str, Any]) -> Telling:
    approval = _text(details.get("approval_id"))
    if details.get("held") is True:
        named = f" as {approval}" if approval else ""
        return (
            "Held for approval",
            [f"It was held{named} until staff decide it."],
            _reasons(details),
            [],
        )
    status = _text(details.get("status"))
    named = approval or "The approval"
    settled = SETTLED.get(
        status or "", f"was settled ({status})" if status else "was settled"
    )
    sentences = [f"{named} {settled}."]
    summary = _text(details.get("summary"))
    if summary:
        sentences.append(_full_stop(summary))
    facts = []
    for role, label in (("maker", "Approval maker"), ("checker", "Approval checker")):
        person = _mapping(details.get(role))
        if person.get("staff_id"):
            said = wording.word(wording.DECISION, person.get("decision"))
            moment = _moment(person.get("decided_at"))
            value = f"{person['staff_id']}: {said}"
            if moment:
                value += f", {moment}"
            comment = _text(person.get("comment"))
            if comment:
                value += f". “{comment}”"
            facts.append(Fact(label, value))
    rechecked = details.get("checks_before_payment")
    if isinstance(rechecked, list):
        if details.get("decision") in STOPS:
            sentences.append(
                "Before paying, the gateway checked it again and stopped it."
            )
            facts.extend(
                Fact(_check_name(c), _check_result(c))
                for c in rechecked
                if isinstance(c, Mapping) and c.get("decision") in STOPS
            )
        else:
            sentences.append("Before paying, the gateway checked it again; it passed.")
    facts.extend(_reasons(details))
    return "Approval settled", sentences, facts, []


def _outcome(_: TimelineStep, details: Mapping[str, Any]) -> Telling:
    if details.get("outcome") == "executed":
        status = _text(details.get("status"))
        sentences = ["The gateway sent it to the bank."]
        if status:
            sentences.append(f"{wording.word(wording.EXECUTION, status)}.")
        facts = []
        if details.get("http_status") is not None:
            facts.append(Fact("The bank's answer", f"HTTP {details['http_status']}"))
        if details.get("error") is not None:
            facts.append(Fact("Error", _shown(details["error"])))
        return "Sent to the bank", sentences, facts, []
    return (
        "Stopped",
        ["It was stopped before it reached the bank."],
        _reasons(details),
        [],
    )


def _explanation(_: TimelineStep, details: Mapping[str, Any]) -> Telling:
    evidence = _mapping(details.get("evidence"))
    sentences = [_text(evidence.get("plain_english_reason")) or "No explanation text."]
    source = _text(details.get("source"))
    if source in EXPLAINED_BY:
        sentences.append(EXPLAINED_BY[source])
    cited = [c for c in _list(evidence.get("evidence_ids")) if isinstance(c, str)]
    facts = [Fact("Policy sections cited", ", ".join(cited))] if cited else []
    return "The explanation", sentences, facts, []


def _containment(step: TimelineStep, details: Mapping[str, Any]) -> Telling:
    agent = _text(details.get("agent_id"))
    named = f"agent {agent}" if agent else "the agent"
    reason = _text(details.get("reason"))
    facts = [Fact("Reason", reason)] if reason else []
    by = _capital(_by(step.actor))
    if details.get("change") == "released":
        return "Agent released", [f"{by} released {named}."], facts, []
    cause = _text(details.get("cause"))
    if cause == "kill_switch":
        sentence = f"{by} quarantined {named} with the kill switch."
    elif cause in QUARANTINED_BECAUSE:
        sentence = f"{_capital(named)} was quarantined {QUARANTINED_BECAUSE[cause]}."
    else:
        sentence = f"{_capital(named)} was quarantined."
    links = _actions(details, step.correlation_id)
    sentences = [sentence]
    if links:
        sentences.append("The earlier blocked actions it counted are linked below.")
    return "Agent quarantined", sentences, facts, links


def _incident(step: TimelineStep, details: Mapping[str, Any]) -> Telling:
    incident = _text(details.get("incident_id"))
    links = [Link(f"/incidents/{incident}", f"Open {incident}")] if incident else []
    if details.get("change") == "closed":
        named = incident or "The incident"
        reason = _text(details.get("reason"))
        facts = [Fact("Reason", reason)] if reason else []
        return "Incident closed", [f"{named} was closed."], facts, links
    kind = wording.word(wording.INCIDENT_KIND, details.get("kind"))
    severity = wording.word(wording.SEVERITY, details.get("severity")).lower()
    opened = f"{incident or 'An incident'} was opened"
    if kind:
        opened += f": {kind.lower()}"
    if severity:
        opened += f", {severity} severity"
    sentences = [f"{opened}."]
    summary = _text(details.get("summary"))
    if summary:
        sentences.append(_full_stop(summary))
    actions = _actions(details, step.correlation_id)
    if actions:
        sentences.append("It is also about the other actions linked below.")
    return "Incident opened", sentences, [], links + actions


TELLERS: dict[TimelineStage, Callable[[TimelineStep, Mapping[str, Any]], Telling]] = {
    TimelineStage.REQUEST: _request,
    TimelineStage.TOOL_CALL: _tool_call,
    TimelineStage.DATA_ORIGIN: _data_origin,
    TimelineStage.POLICY: _policy,
    TimelineStage.RISK: _risk,
    TimelineStage.DECISION: _decision,
    TimelineStage.APPROVAL: _approval,
    TimelineStage.OUTCOME: _outcome,
    TimelineStage.EXPLANATION: _explanation,
    TimelineStage.CONTAINMENT: _containment,
    TimelineStage.INCIDENT: _incident,
}


def _headline(timeline: Timeline) -> str:
    who = f"Agent {timeline.agent_id}" if timeline.agent_id else "An agent"
    tool = timeline.tool_name
    if tool is None:
        first = timeline.steps[0]
        change = first.details.get("change")
        if first.stage is TimelineStage.CONTAINMENT and change in (
            "quarantined",
            "released",
        ):
            return f"{who} was {change}."
        return f"{who} made a request the gateway could not read in full."
    what = wording.TOOL[tool].lower() if tool in wording.TOOL else f"use {tool}"
    customer = (
        f" while serving customer {timeline.customer_id}"
        if timeline.customer_id
        else ""
    )
    return f"{who} asked to {what}{customer}."


def _ending(timeline: Timeline) -> str:
    if timeline.outcome is TimelineOutcome.EXECUTED:
        status = timeline.execution_status
        ran = f" {wording.word(wording.EXECUTION, status)}." if status else ""
        return f"It was sent to the bank.{ran}"
    if timeline.outcome is TimelineOutcome.STOPPED:
        return "It was stopped before it reached the bank."
    if timeline.outcome is TimelineOutcome.HELD:
        return "It is waiting for a person's decision."
    return ""


def _reasons(details: Mapping[str, Any]) -> list[Fact]:
    codes = [c for c in _list(details.get("reason_codes")) if isinstance(c, str)]
    if not codes:
        return []
    return [Fact("Reasons", _reasons_text(codes))]


def _reasons_text(codes: list[str]) -> str:
    """The reasons in words, one after another: The refund is above the agent's
    limit; the risk model rates the action as unusual."""
    words = [wording.word(wording.REASON, code) for code in codes]
    return "; ".join([words[0], *(w[:1].lower() + w[1:] for w in words[1:])])


def _actions(details: Mapping[str, Any], own: str) -> list[Link]:
    """Links to the timelines of the other actions an event names."""
    return [
        Link(f"/timelines/{cid}", f"Timeline of action {cid}")
        for cid in _list(details.get("correlation_ids"))
        if isinstance(cid, str) and cid != own
    ]


def _check_name(check: Mapping[str, Any]) -> str:
    return wording.word(wording.CHECK, check.get("check")) or "A check"


def _check_result(check: Mapping[str, Any]) -> str:
    decision = _text(check.get("decision"))
    if not decision:
        return "Passed"
    codes = [c for c in _list(check.get("reason_codes")) if isinstance(c, str)]
    result = wording.word(wording.VERDICT, decision)
    if codes:
        result += ". " + _reasons_text(codes)
    return result


def _by(actor: str) -> str:
    return wording.word(wording.ACTOR, actor)


def _full_stop(text: str) -> str:
    """A service's line as written, ending with a full stop."""
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else f"{text}."


def _capital(text: str) -> str:
    """``text`` with a capital first letter; the rest stays as it is."""
    return text[:1].upper() + text[1:]


def _label(name: Any) -> str:
    return str(name).replace("_", " ").capitalize()


def _listed(items: Any) -> str:
    names = list(items)
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _shown(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _moment(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    if moment.tzinfo is None:
        return value
    return wording.when(moment, seconds=True)


def _number(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return f"{value:.2f}"


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None
