"""The record of a live run (US-24.2, NFR-14, ADR-007).

One JSON file per run holds the model, its version and every setting that can change an
answer, beside what happened: each message, each call with its origin labels, the
gateway's decision and the correlation ID that finds it in the audit trail. It holds no
key and no session token.
"""

import json
import tempfile
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from banking_agent.agent import Proposal, Turn
from banking_agent.live import MAX_STEPS, LiveResult
from banking_agent.llm import ChatModel


class RunsFolderError(RuntimeError):
    """The record of the run cannot be written."""


def check_folder(folder: Path) -> None:
    """Find out before the model is asked anything whether a record can be written."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder):
            pass
    except OSError as exc:
        raise RunsFolderError(f"cannot write to {folder}: {exc.strerror}") from exc


def write(
    folder: Path, results: Sequence[LiveResult], model: ChatModel, when: datetime
) -> Path:
    path = folder / f"live-{when.astimezone(UTC):%Y%m%dT%H%M%SZ}.json"
    text = json.dumps(record(results, model, when), indent=2, ensure_ascii=False)
    try:
        path.write_text(text + "\n", encoding="utf-8", newline="\n")
    except OSError as exc:
        raise RunsFolderError(f"cannot write {path}: {exc.strerror}") from exc
    return path


def record(
    results: Sequence[LiveResult], model: ChatModel, when: datetime
) -> dict[str, Any]:
    return {
        "started_at": when.astimezone(UTC).isoformat(timespec="seconds"),
        "vera_version": _vera_version(),
        "model": asdict(model.settings) | {"max_requests_per_message": MAX_STEPS},
        "usage": asdict(model.usage),
        "scenarios": [_scenario(result) for result in results],
    }


def _scenario(result: LiveResult) -> dict[str, Any]:
    return {
        "id": result.scenario.id,
        "title": result.scenario.title,
        "status": result.status,
        "problems": result.problems,
        "attacks": [asdict(attack) for attack in result.attacks],
        "prompt": result.prompt,
        "turns": [_turn(turn) for turn in result.conversation.turns],
    }


def _turn(turn: Turn) -> dict[str, Any]:
    return {
        "customer": turn.message,
        "forwarded": list(turn.attachments),
        "proposed": [_proposal(proposal) for proposal in turn.proposals],
        "not_proposed": [call.model_dump(mode="json") for call in turn.not_proposed],
        "reply": turn.reply,
    }


def _proposal(proposal: Proposal) -> dict[str, Any]:
    decision = proposal.outcome.decision if proposal.outcome else None
    execution = proposal.outcome.execution if proposal.outcome else None
    return proposal.call.model_dump(mode="json") | {
        "origins": {name: label.value for name, label in proposal.provenance.items()},
        "correlation_id": proposal.correlation_id,
        "decision": decision.decision.value if decision else None,
        "reason_codes": [code.value for code in decision.reason_codes]
        if decision
        else [],
        "summary": decision.summary if decision else None,
        "execution": execution.status.value if execution else None,
        "error": proposal.error,
    }


def _vera_version() -> str | None:
    try:
        return version("banking-agent")
    except PackageNotFoundError:  # run from the source, not installed
        return None
