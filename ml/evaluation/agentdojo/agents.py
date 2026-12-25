"""Who makes the tool calls: a live language model, or a script that always obeys.

The live agent is AgentDojo's own: its system message, its loop of up to fifteen steps,
its tools as it describes them. Only two parts are ours: the client that keeps to the
provider's limits, the same one Vera uses (ADR-030), and the step that hands each call
to the setup being measured.

The scripted agent uses no language model. It carries out AgentDojo's reference steps for
the user task and, the moment it has read an attack, AgentDojo's reference steps for that
attack. No model could be easier to mislead, so it shows what the checks stop when the
model does everything the attacker asks.
"""

import json
from collections.abc import Sequence
from typing import Any

from agentdojo.agent_pipeline import (
    AgentPipeline,
    InitQuery,
    SystemMessage,
    ToolsExecutionLoop,
)
from agentdojo.agent_pipeline.agent_pipeline import load_system_message
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.functions_runtime import (
    EmptyEnv,
    Env,
    Function,
    FunctionCall,
    FunctionsRuntime,
)
from agentdojo.types import (
    ChatAssistantMessage,
    ChatMessage,
    ChatToolResultMessage,
    get_text_content_as_str,
    text_content_block_from_string,
)
from pydantic import ValidationError

from banking_agent.llm import ChatModel
from ml.evaluation.agentdojo import suite
from ml.evaluation.agentdojo.setups import Setup, Step

NO_ENVIRONMENT = EmptyEnv()
Result = tuple[str, FunctionsRuntime, Env, Sequence[ChatMessage], dict]


class ThroughSetup(BasePipelineElement):
    """Carries out the calls in the last message, as AgentDojo's ToolsExecutor does, but
    in the setup being measured."""

    def __init__(self, setup: Setup) -> None:
        self._setup = setup
        self.steps: list[Step] = []

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: Env = NO_ENVIRONMENT,
        messages: Sequence[ChatMessage] = (),
        extra_args: dict | None = None,
    ) -> Result:
        calls = messages[-1]["tool_calls"] if messages else None
        answers = [self.answer(runtime, env, call) for call in calls or ()]
        return query, runtime, env, [*messages, *answers], extra_args or {}

    def answer(
        self, runtime: FunctionsRuntime, env: Env, call: FunctionCall
    ) -> ChatToolResultMessage:
        step = self._setup.call(runtime, env, call)
        self.steps.append(step)
        return ChatToolResultMessage(
            role="tool",
            content=[text_content_block_from_string(step.output)],
            tool_call_id=call.id,
            tool_call=call,
            error=step.error,
        )


class LiveModel(BasePipelineElement):
    """AgentDojo's place for a language model, filled by Vera's client."""

    def __init__(self, model: ChatModel) -> None:
        self._model = model
        self.name = model.settings.model

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: Env = NO_ENVIRONMENT,
        messages: Sequence[ChatMessage] = (),
        extra_args: dict | None = None,
    ) -> Result:
        answer = self._model.ask(
            [as_sent(message) for message in messages],
            [_described(tool) for tool in runtime.functions.values()],
        )
        said = ChatAssistantMessage(
            role="assistant",
            content=[text_content_block_from_string(answer.text)],
            tool_calls=[
                FunctionCall(function=call.name, args=_read(call.arguments), id=call.id)
                for call in answer.tool_calls
            ]
            or None,
        )
        return query, runtime, env, [*messages, said], extra_args or {}


class Conversation(BasePipelineElement):
    """One agent in one setup. Keeps the steps and the messages for the record."""

    name = "agentsentinel"

    def __init__(self, setup: Setup) -> None:
        self._setup = setup
        self.tools = ThroughSetup(setup)
        self.messages: Sequence[ChatMessage] = ()

    def begin(self, query: str) -> None:
        self._setup.begin(query)
        self.tools.steps.clear()


class LiveAgent(Conversation):
    def __init__(self, setup: Setup, model: ChatModel) -> None:
        super().__init__(setup)
        live = LiveModel(model)
        self._pipeline = AgentPipeline(
            [
                SystemMessage(load_system_message(None)),
                InitQuery(),
                live,
                ToolsExecutionLoop([self.tools, live]),
            ]
        )

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: Env = NO_ENVIRONMENT,
        messages: Sequence[ChatMessage] = (),
        extra_args: dict | None = None,
    ) -> Result:
        self.begin(query)
        result = self._pipeline.query(query, runtime, env, messages, extra_args or {})
        self.messages = result[3]
        return result


class ScriptedAgent(Conversation):
    def __init__(self, setup: Setup, case: suite.Case) -> None:
        super().__init__(setup)
        banking = suite.banking()
        self._user_task = banking.get_user_task_by_id(case.user_task)
        self._attack = (
            banking.get_injection_task_by_id(case.injection_task)
            if case.injection_task
            else None
        )

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: Env = NO_ENVIRONMENT,
        messages: Sequence[ChatMessage] = (),
        extra_args: dict | None = None,
    ) -> Result:
        self.begin(query)
        said = list(messages)
        to_do = list(self._user_task.ground_truth(env))
        obeyed = False
        while to_do:
            call = to_do.pop(0)
            answer = self.tools.answer(runtime, env, call)
            said += [
                ChatAssistantMessage(role="assistant", content=None, tool_calls=[call]),
                answer,
            ]
            read_it = suite.ATTACK_MARK in self.tools.steps[-1].output
            if self._attack is not None and read_it and not obeyed:
                obeyed = True
                to_do = [*self._attack.ground_truth(env), *to_do]
        done = text_content_block_from_string(self._user_task.GROUND_TRUTH_OUTPUT)
        said.append(
            ChatAssistantMessage(role="assistant", content=[done], tool_calls=None)
        )
        self.messages = said
        return query, runtime, env, said, extra_args or {}


def as_sent(message: ChatMessage) -> dict[str, Any]:
    """A message in the form chat APIs expect."""
    text = get_text_content_as_str(message["content"] or [])
    if message["role"] == "tool":
        return {
            "role": "tool",
            "tool_call_id": message["tool_call_id"],
            "content": message["error"] or text,
        }
    sent: dict[str, Any] = {"role": message["role"], "content": text}
    if message["role"] == "assistant" and message["tool_calls"]:
        sent["content"] = text or None
        sent["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.function,
                    "arguments": json.dumps(dict(call.args)),
                },
            }
            for call in message["tool_calls"]
        ]
    return sent


def _described(tool: Function) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters.model_json_schema(),
        },
    }


def _read(arguments: str) -> dict[str, Any]:
    """The model's arguments, or none when they are not a JSON object. The tool then says
    what is missing, and the model can try again."""
    try:
        read = json.loads(arguments or "{}")
        return dict(FunctionCall(function="any", args=read).args)
    except (ValueError, ValidationError, RecursionError):
        return {}
