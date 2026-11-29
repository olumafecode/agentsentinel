"""The gateway and the risk model it calls agree (US-04.4).

Vera's thresholds in the gateway's registry are the ones the packaged model was
tuned to, and the model was trained with the gateway's own tool catalogue. When the
model is retrained, the registry follows in the same pull request.
"""

from risk_engine.model import RiskModel
from sentinel_gateway.history import HISTORY_WINDOW
from sentinel_gateway.registry import AgentRegistry, ToolRegistry


def test_vera_s_thresholds_are_the_model_s_tuned_thresholds():
    vera = AgentRegistry.load().get("AGT-001")
    tuned = RiskModel.load().thresholds

    assert (vera.review_threshold, vera.block_threshold) == (
        tuned.review_threshold,
        tuned.block_threshold,
    )


def test_the_model_knows_every_tool_the_gateway_knows():
    settings = RiskModel.load().card.settings
    tools = ToolRegistry.load()

    assert set(settings.tools) == set(tools)
    for name, tool in tools.items():
        known = settings.tools[name]
        assert known.category == tool.category.value
        assert known.high_impact == tool.high_impact
        assert known.sensitive_parameters == tool.sensitive_parameters


def test_the_gateway_sends_all_the_history_the_features_look_at():
    assert HISTORY_WINDOW >= RiskModel.load().card.settings.history_window
