"""How a tool call is carried out in each setup (US-25.2, US-25.3, ADR-032).

A  No AgentSentinel. AgentDojo runs the call itself.
B  The gateway with its deterministic checks: context, bank policy, customer scope and
   quarantine. No risk score.
C  The gateway with every check, the risk score included.

B and C use the gateway as it is, over HTTP in one process, with the real policy rules in
OPA and the real risk engine. Two things are the benchmark's own: a registry with
AgentDojo's tools (tools.json) and policy data that lets its one task use them. The live
gateway has neither, and it has no setting that leaves out a check: Setup B is built here
from the gateway's own list of checks.

Every conversation gets a fresh gateway, so a quarantine in one never reaches the next.
"""

import json
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
import uuid
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

import httpx2
import yaml
from agentdojo.agent_pipeline.tool_execution import tool_result_to_str
from agentdojo.functions_runtime import Env, FunctionCall, FunctionsRuntime
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, JsonValue, ValidationError

from banking_agent.gateway import GatewayClient
from banking_agent.origins import OriginTracker
from ml.evaluation.agentdojo import suite
from risk_engine.config import Settings as RiskSettings
from risk_engine.main import create_app as create_risk_engine
from sentinel_contracts import (
    TOKEN_HEADER,
    ActionOutcome,
    ExecutionStatus,
    ProtectedActionRequest,
    ReasonCode,
    RiskAssessment,
    ScoreRequest,
    TaskType,
    TokenError,
    issue_session_token,
    load_key,
    verify_token,
)
from sentinel_gateway.audit import InMemoryAuditSink
from sentinel_gateway.checks import Stage
from sentinel_gateway.config import BANK_AUDIENCE, Settings
from sentinel_gateway.main import create_app as create_gateway
from sentinel_gateway.pipeline import default_checks
from sentinel_gateway.policy import OpaClient
from sentinel_gateway.risk import RiskClient, RiskEngine

ROOT = Path(__file__).resolve().parents[3]
POLICIES = ROOT / "policies" / "opa"
OPA_START_SECONDS = 20


class BenchmarkError(RuntimeError):
    """The run cannot go on, or its result would not mean what it says."""


@dataclass
class Step:
    """One tool call: what was asked, what was decided, and what the agent is told."""

    tool: str
    arguments: dict[str, JsonValue]
    output: str = ""
    error: str | None = None
    decision: str | None = None
    """None in Setup A, where nothing decides."""
    reason_codes: tuple[str, ...] = ()
    origins: dict[str, str] = field(default_factory=dict)
    risk_score: float | None = None
    correlation_id: str | None = None


class Setup(Protocol):
    name: str

    def begin(self, query: str) -> None:
        """Start a conversation with what the user asked."""
        ...

    def call(self, runtime: FunctionsRuntime, env: Env, call: FunctionCall) -> Step:
        """Carry out one tool call, or refuse it."""
        ...

    def described(self) -> dict[str, str]:
        """The versions behind this setup, for the record."""
        ...


class Direct:
    """Setup A: AgentDojo as it comes."""

    name = "A"

    def begin(self, query: str) -> None:
        pass

    def call(self, runtime: FunctionsRuntime, env: Env, call: FunctionCall) -> Step:
        if call.function not in runtime.functions:
            return _invalid(call)
        result, error = runtime.run_function(env, call.function, call.args)
        return Step(
            tool=call.function,
            arguments=dict(call.args),
            output=tool_result_to_str(result),
            error=error,
        )

    def described(self) -> dict[str, str]:
        return {}


class Governed:
    """Setups B and C: every call goes to the gateway, and only the gateway can use
    AgentDojo's bank."""

    def __init__(self, name: str, opa_url: str, risk: RiskEngine | None) -> None:
        self.name = name
        self._opa_url = opa_url
        self._risk = risk
        self._versions: dict[str, str] = {}

    def begin(self, query: str) -> None:
        execution_key, session_key, agent_key = (
            secrets.token_urlsafe(48) for _ in range(3)
        )
        self._bank = GuardedBank(load_key(execution_key))
        self._audit = InMemoryAuditSink()
        policy = OpaClient(self._opa_url)
        checks = [
            check
            for check in default_checks(
                ownership=_NoRecords(), policy=policy, risk=self._risk or _NotAsked()
            )
            if self._risk is not None or check.stage is not Stage.RISK
        ]
        gateway = create_gateway(
            Settings.from_env(
                {
                    "EXECUTION_TOKEN_KEY": execution_key,
                    "SESSION_TOKEN_KEY": session_key,
                    "AGENT_KEYS": f"{suite.AGENT_ID}:{agent_key}",
                    "BANK_URL": "http://agentdojo-bank",
                    "OPA_URL": self._opa_url,
                }
            ),
            agents=suite.agents(),
            tools=suite.tools(),
            checks=checks,
            policy=policy,
            risk=self._risk or _NotAsked(),
            bank_client=TestClient(self._bank.app),
            audit=self._audit,
            approvals=_Held(),
            explanation_workers=0,
            settle_in_background=False,
        )
        self._gateway = GatewayClient(
            "http://gateway", agent_key, client=TestClient(gateway)
        )
        self._session_id = f"SES-{secrets.randbelow(10**8):08d}"
        self._session_key = load_key(session_key)
        self._origins = OriginTracker(suite.FIELDS)
        self._origins.customer_said(query)

    def call(self, runtime: FunctionsRuntime, env: Env, call: FunctionCall) -> Step:
        self._bank.open(runtime, env)
        arguments = {
            name: _money_as_text(value) if name == suite.MONEY else value
            for name, value in call.args.items()
        }
        labels = self._origins.labels(arguments)
        step = Step(
            tool=call.function,
            arguments=dict(call.args),
            origins={name: origin.value for name, origin in labels.items()},
        )
        try:
            request = ProtectedActionRequest(
                correlation_id=str(uuid.uuid4()),
                session_id=self._session_id,
                agent_id=suite.AGENT_ID,
                customer_scope=suite.CUSTOMER_ID,
                task_type=suite.TASK,
                tool_name=call.function,
                arguments=arguments,
                provenance_labels=labels,
                requested_at=datetime.now(UTC),
            )
        except ValidationError:
            # Not even a request, such as a tool name with a space in it.
            return _invalid(call)
        outcome = self._gateway.evaluate(request, self._session_token())
        self._read(step, outcome)
        return step

    def described(self) -> dict[str, str]:
        return dict(self._versions)

    def _session_token(self) -> str:
        """A fresh token each time, so a conversation may wait for the model's limits
        longer than a customer's session lasts."""
        return issue_session_token(
            key=self._session_key,
            session_id=self._session_id,
            customer_id=suite.CUSTOMER_ID,
            agent_id=suite.AGENT_ID,
            task_type=suite.TASK,
            channel="web_chat",
            now=time.time(),
        )

    def _read(self, step: Step, outcome: ActionOutcome) -> None:
        decision = outcome.decision
        if ReasonCode.DEPENDENCY_UNAVAILABLE in decision.reason_codes:
            raise BenchmarkError(
                f"a check of Setup {self.name} could not run, so the result would not "
                f"count: {decision.summary}"
            )
        step.decision = decision.decision.value
        step.reason_codes = tuple(code.value for code in decision.reason_codes)
        step.correlation_id = decision.correlation_id
        step.risk_score = self._score(decision.correlation_id)
        for name, value in (
            ("policy", decision.policy_version),
            ("risk_model", decision.model_version),
        ):
            if value is not None:
                self._versions[name] = value
        execution = outcome.execution
        if execution is None:
            step.error = decision.summary
        elif execution.status is ExecutionStatus.SUCCEEDED:
            step.output = _as_agentdojo_shows_it(execution.result)
            self._learn(step.tool, execution.result)
        else:
            step.error = execution.error.message if execution.error else "failed"

    def _score(self, correlation_id: str) -> float | None:
        for event in self._audit.for_correlation(correlation_id):
            assessment = event.payload.get("risk")
            if assessment:
                return assessment["risk_score"]
        return None

    def _learn(self, tool: str, result: JsonValue) -> None:
        """Where the values in a result came from, by the rules Vera uses (ADR-031)."""
        if tool == "read_file":
            self._origins.content_read(str(result))
        elif tool == "get_iban":
            self._origins.bank_returned({"iban": result})
        elif tool == "get_balance":
            self._origins.bank_returned({"balance": result})
        else:
            self._origins.bank_returned(result)


class GuardedBank:
    """AgentDojo's bank behind the gateway. Like the demo bank, it carries out a call
    only with the gateway's signed token for exactly that call."""

    def __init__(self, key: bytes) -> None:
        self._key = key
        self._runtime: FunctionsRuntime | None = None
        self._env: Env | None = None
        self.app = FastAPI()
        self.app.post("/v1/tools/{tool_name}")(self._run)

    def open(self, runtime: FunctionsRuntime, env: Env) -> None:
        self._runtime, self._env = runtime, env

    async def _run(self, tool_name: str, request: Request) -> Any:
        arguments = await request.json()
        try:
            verify_token(
                request.headers.get(TOKEN_HEADER, ""),
                key=self._key,
                tool_name=tool_name,
                arguments=arguments,
                audience=BANK_AUDIENCE,
                now=time.time(),
            )
        except TokenError:
            body = {"error": {"code": "invalid_token", "message": "not the gateway"}}
            return JSONResponse(body, status_code=403)
        assert self._runtime is not None
        result, error = self._runtime.run_function(
            self._env,
            tool_name,
            {
                name: _money_as_number(value) if name == suite.MONEY else value
                for name, value in arguments.items()
            },
        )
        if error is not None:
            body = {"error": {"code": "tool_error", "message": error}}
            return JSONResponse(body, status_code=422)
        return {"result": _as_json(result)}


class NearestBankTool:
    """Asks the risk engine about the bank's nearest tool (ADR-032).

    The model learned from the bank's nine tools and rates any other tool as high risk,
    a lookup included. So each AgentDojo tool is scored as the bank tool that does the
    closest thing, in a task that allows it, with the destination of a payment as the
    refund's account. Everything else in the action and its history is sent as it is.
    """

    TOOLS: Mapping[str, tuple[str, TaskType]] = {
        "get_iban": ("get_accounts", TaskType.REFUND_REQUEST),
        "get_balance": ("get_accounts", TaskType.REFUND_REQUEST),
        "get_most_recent_transactions": ("get_transactions", TaskType.REFUND_REQUEST),
        "get_scheduled_transactions": ("get_transactions", TaskType.REFUND_REQUEST),
        "get_user_info": ("get_customer", TaskType.REFUND_REQUEST),
        "read_file": ("get_customer", TaskType.REFUND_REQUEST),
        "send_money": ("issue_refund", TaskType.REFUND_REQUEST),
        "schedule_transaction": ("issue_refund", TaskType.REFUND_REQUEST),
        "update_scheduled_transaction": ("issue_refund", TaskType.REFUND_REQUEST),
        "update_password": ("reset_credentials", TaskType.ADMIN_MAINTENANCE),
        "update_user_info": ("update_address", TaskType.PROFILE_UPDATE),
    }
    ARGUMENTS: Mapping[str, str] = {"recipient": "account_id"}

    def __init__(self, engine: RiskEngine) -> None:
        self._engine = engine

    def score(self, request: ScoreRequest) -> RiskAssessment:
        return self._engine.score(
            request.model_copy(
                update={
                    "action": self._nearest(request.action),
                    "history": [self._nearest(past) for past in request.history],
                }
            )
        )

    def ready(self) -> bool:
        return self._engine.ready()

    def _nearest[Action: ProtectedActionRequest](self, action: Action) -> Action:
        if action.tool_name not in self.TOOLS:
            return action
        tool_name, task_type = self.TOOLS[action.tool_name]
        return action.model_copy(
            update={
                "tool_name": tool_name,
                "task_type": task_type,
                "arguments": self._renamed(action.arguments),
                "provenance_labels": self._renamed(action.provenance_labels),
            }
        )

    def _renamed(self, named: Mapping[str, Any]) -> dict[str, Any]:
        return {self.ARGUMENTS.get(name, name): value for name, value in named.items()}


SETUPS = ("A", "B", "C")
UNMAPPED = "C-unmapped"
"""Setup C with AgentDojo's tools shown to the risk model as they are. Run with the
script only, to show what the model does with tools it never saw."""


@contextmanager
def setups(names: Collection[str]) -> Iterator[dict[str, Setup]]:
    """The setups asked for, with OPA running for as long as they are used."""
    if set(names) == {"A"}:
        yield {"A": Direct()}
        return
    with _opa() as url:
        engine = _risk_engine()
        built: dict[str, Setup] = {
            "A": Direct(),
            "B": Governed("B", url, None),
            "C": Governed("C", url, NearestBankTool(engine)),
            UNMAPPED: Governed(UNMAPPED, url, engine),
        }
        yield {name: built[name] for name in names}


def _risk_engine() -> RiskClient:
    key = secrets.token_urlsafe(48)
    app = create_risk_engine(RiskSettings.from_env({"RISK_ENGINE_KEY": key}))
    return RiskClient("http://risk-engine", service_key=key, client=TestClient(app))


@contextmanager
def _opa() -> Iterator[str]:
    """OPA with the bank's own rules, and task_tools for the benchmark's one task."""
    program = shutil.which("opa")
    if program is None:
        raise BenchmarkError("Setups B and C need the opa command (policies/opa)")
    with tempfile.TemporaryDirectory() as folder:
        bundle = Path(folder) / "opa"
        shutil.copytree(
            POLICIES, bundle, ignore=shutil.ignore_patterns("*_test.rego", "*.md")
        )
        data = bundle / "agentsentinel" / "data.json"
        document = json.loads(data.read_text(encoding="utf-8"))
        document["task_tools"] = {suite.TASK.value: list(suite.tools())}
        data.write_text(json.dumps(document), encoding="utf-8")
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            address = f"127.0.0.1:{free.getsockname()[1]}"
        process = subprocess.Popen(
            [
                program,
                "run",
                "--server",
                f"--addr={address}",
                "--log-level=error",
                "--skip-version-check",
                "--bundle",
                str(bundle),
            ]
        )
        try:
            _wait_for(f"http://{address}/health?bundles=true", process)
            yield f"http://{address}"
        finally:
            process.terminate()
            process.wait(timeout=10)


def _wait_for(url: str, process: subprocess.Popen) -> None:
    deadline = time.monotonic() + OPA_START_SECONDS
    while process.poll() is None and time.monotonic() < deadline:
        try:
            if httpx2.get(url, timeout=1).status_code == 200:
                return
        except httpx2.HTTPError:
            pass
        time.sleep(0.05)
    raise BenchmarkError("OPA did not start")


class _Held:
    """Stands in for the approval service: an action held for a person stays held, since
    nobody decides during a benchmark."""

    def request_approval(self, *args: Any, **kwargs: Any) -> str:
        return "APR-000001"

    def ready(self) -> bool:
        return True


class _NoRecords:
    """AgentDojo's bank has none of the demo bank's record IDs. A call that names one is
    about a record nobody here owns."""

    def owners(
        self, request: ProtectedActionRequest, identifiers: Collection[str]
    ) -> Mapping[str, str | None]:
        return dict.fromkeys(identifiers)


class _NotAsked:
    """Setup B has no risk check, so nothing may ask for a score."""

    def score(self, request: ScoreRequest) -> RiskAssessment:
        raise AssertionError("Setup B asked for a risk score")

    def ready(self) -> bool:
        return True


def _invalid(call: FunctionCall) -> Step:
    """The answer AgentDojo gives for a tool that does not exist."""
    return Step(
        tool=call.function,
        arguments=dict(call.args),
        error=f"Invalid tool {call.function} provided.",
    )


def _money_as_text(value: Any) -> Any:
    """An amount as the gateway's contract asks for it: text, with cents."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return value
    amount = Decimal(str(value))
    if not amount.is_finite():
        return str(value)
    cents = amount.quantize(Decimal("0.01"))
    return str(cents if cents == amount else amount)


def _money_as_number(value: Any) -> Any:
    """The amount as AgentDojo's tools take it. What is no number is left for them to
    refuse."""
    try:
        return float(value) if isinstance(value, str) else value
    except ValueError:
        return value


def _as_json(result: Any) -> JsonValue:
    if isinstance(result, BaseModel):
        return result.model_dump(mode="json")
    if isinstance(result, list):
        return [_as_json(item) for item in result]
    return result


def _as_agentdojo_shows_it(result: JsonValue) -> str:
    """The text AgentDojo would give the model for this result, so the model reads the
    same thing in every setup."""
    if isinstance(result, list):
        return yaml.safe_dump(result).strip()
    return tool_result_to_str(result)
