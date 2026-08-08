"""Stable identifiers for the Slice 2 OFFLINE_REPLAY portfolio runtime.

These identifiers are intentionally separate from the accepted Slice 1
``RUNTIME_PROBE`` identifiers. Temporal persists every name in Workflow
history, so changing one requires a contract migration and replay evidence.
"""

PORTFOLIO_OFFLINE_REPLAY_WORKFLOW_V1 = "showra.growth.portfolio_team_run.offline_replay.v1"

ADMIT_PORTFOLIO_RUN_ACTIVITY_V1 = "showra.growth.portfolio_run.admit.v1"
PERSIST_PORTFOLIO_ARTIFACT_ACTIVITY_V1 = "showra.growth.portfolio_run.persist_artifact.v1"

PORTFOLIO_STRATEGIST_AGENT_V1 = "showra_growth_portfolio_strategist_v1"
MARKET_RESEARCHER_AGENT_V1 = "showra_growth_market_researcher_v1"
RISK_REVIEWER_AGENT_V1 = "showra_growth_risk_reviewer_v1"
GROWTH_LEAD_AGENT_V1 = "showra_growth_growth_lead_v1"

PORTFOLIO_STRATEGIST_MODEL_ACTIVITY_V1 = f"agent__{PORTFOLIO_STRATEGIST_AGENT_V1}__model_request"
MARKET_RESEARCHER_MODEL_ACTIVITY_V1 = f"agent__{MARKET_RESEARCHER_AGENT_V1}__model_request"
RISK_REVIEWER_MODEL_ACTIVITY_V1 = f"agent__{RISK_REVIEWER_AGENT_V1}__model_request"
GROWTH_LEAD_MODEL_ACTIVITY_V1 = f"agent__{GROWTH_LEAD_AGENT_V1}__model_request"

PORTFOLIO_RUN_INPUT_SCHEMA_V1 = "showra.growth.portfolio-run-input.v1"
PORTFOLIO_RUN_ADMISSION_SCHEMA_V1 = "showra.growth.portfolio-run-admission.v1"
PORTFOLIO_ARTIFACT_WRITE_SCHEMA_V1 = "showra.growth.portfolio-artifact-write.v1"
PORTFOLIO_ARTIFACT_REF_SCHEMA_V1 = "showra.growth.portfolio-artifact-ref.v1"
PORTFOLIO_RUN_RESULT_SCHEMA_V1 = "showra.growth.portfolio-run-result.v1"

PORTFOLIO_STRATEGIST_OUTPUT_SCHEMA_V1 = "showra.growth.portfolio-strategist-output.v1"
MARKET_RESEARCH_OUTPUT_SCHEMA_V1 = "showra.growth.market-research-output.v1"
RISK_REVIEW_OUTPUT_SCHEMA_V1 = "showra.growth.risk-review-output.v1"
GROWTH_LEAD_OUTPUT_SCHEMA_V1 = "showra.growth.growth-lead-output.v1"

PORTFOLIO_OFFLINE_REPLAY_TASK_QUEUE_V1 = "showra-growth-portfolio-offline-replay-v1"
PORTFOLIO_OFFLINE_REPLAY_DEPLOYMENT_NAME_V1 = "showra-growth-portfolio-offline-replay"
PORTFOLIO_OFFLINE_REPLAY_BUILD_ID_FALLBACK_V1 = "slice2-portfolio-offline-replay-v1"
