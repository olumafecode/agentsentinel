"""Training for the risk engine's model (US-04.1, US-04.2).

The feature rows come from the risk engine's own pipeline (risk_engine.features), so
the model learns from exactly what the service computes. The run is described in
ml/training/README.md, and ``py -m ml.training.risk --help`` lists the commands.
"""
