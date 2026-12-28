## build-content-factories
- status: PUBLISHED
- title: How Omnigent Facilitates Building Agentic Content Factories
- summary: Use the content_factory example as a reference for building a factory on Omnigent primitives: a supervisor that delegates to sub-agents running on different harnesses, a custom stateful policy that gates irreversible actions behind human approval, tools auto-discovered from tools/python/, and a two-tier artifact layout separating free staging work from anything that ships outward.
- sources:
  - https://github.com/omnigent-ai/omnigent
  - https://github.com/dmatrix/omnigent_examples/tree/main/examples/content_factory

## mlflow-auto-issue-detection
- status: PUBLISHED
- title: How MLflow Auto Issue Detection Helps Developers Triage Large Volumes of Traces 
- summary: A common refrain among developers who are increasingly using coding agents is how to tackle large volume of traces? How can we unburden subject matter experts to plough through all the traces? The MLflow auto issue detection mitigates this by using agents to categorize issues and detect faulty patterns. Explain why this is important and how you can use MLflow to use it.
- sources:
  - https://mlflow.org/docs/latest/genai/eval-monitor/ai-insights/detect-issues/
  - https://docs.databricks.com/aws/en/mlflow3/genai/tracing/observe-with-traces/analyze-traces

## contextual-policies
- status: PUBLISHED
- title: How Omnigent's Contextual Policies Gate Data, Not Just Tools
- summary: Omnigent policies can evaluate runtime context and return ALLOW, ASK, or DENY decisions. This lets an agent distinguish safe work from actions that require a human decision.
- sources:
  - https://github.com/omnigent-ai/omnigent
  - https://omnigent.ai/docs/policies/overview

## cross-harness-delegation
- status: PUBLISHED
- title: One Supervisor, Multiple Harnesses: Omnigent Sub-Agent Delegation
- summary: An Omnigent supervisor can delegate focused work to sub-agents configured with different execution harnesses. The supervisor coordinates the workflow while each worker stays scoped to its assigned role.
- sources:
  - https://github.com/omnigent-ai/omnigent
  - https://github.com/dmatrix/omnigent_examples/tree/main/examples/cross_harness_coding

## slow-burn-guard
- status: PUBLISHED
- title: How Omnigent Guards Against a Slow-burn Attack
- summary: A slow-burn attack fragments a malicious goal into steps that each look harmless, so per-action checks miss them. Per-request guardrails are stateless — they can't see that a sequence of individually-benign actions adds up to data exfiltration. A session-based contextual policy can: it keeps state across the whole session and blocks the final egress step. This example demonstrates exactly one mechanism — the builtin risk_score accumulator — to keep the focus on the slow-burn pattern the blog describes.
- sources:
  - https://github.com/dmatrix/omnigent_examples/tree/main/examples/slow_burn_guard#readme
  - https://www.databricks.com/blog/blocking-slow-burn-attacks-contextual-policies-omnigent
  
## fanout-test-alpha
- status: APPROVED
- title: Fan-out Test Alpha: Delegating Across Harnesses
- summary: FAN-OUT TEST ENTRY, not for publication. Topic is real so the draft has something to cite: how an Omnigent supervisor delegates to sub-agents that each declare their own harness, using the cross_harness_coding example where Codex implements and Claude reviews inside one session.
- sources:
  - https://github.com/omnigent-ai/omnigent
  - https://github.com/dmatrix/omnigent_examples/tree/main/examples/cross_harness_coding

## fanout-test-bravo
- status: APPROVED
- title: Fan-out Test Bravo: Policies That Gate Tools
- summary: FAN-OUT TEST ENTRY, not for publication. Topic is real so the draft has something to cite: how Omnigent policies return ALLOW, ASK or DENY on a tool call, and how a guarded tool stops an irreversible action until a human answers.
- sources:
  - https://github.com/omnigent-ai/omnigent
  - https://omnigent.ai/docs/policies/overview

## fanout-test-charlie
- status: APPROVED
- title: Fan-out Test Charlie: Session State Against Slow-burn Attacks
- summary: FAN-OUT TEST ENTRY, not for publication. Topic is real so the draft has something to cite: why per-call guardrails miss an attack split across individually harmless steps, and how the builtin risk_score accumulator blocks the final egress once cumulative risk crosses a threshold.
- sources:
  - https://github.com/dmatrix/omnigent_examples/tree/main/examples/slow_burn_guard#readme
  - https://www.databricks.com/blog/blocking-slow-burn-attacks-contextual-policies-omnigent

## fanout-test-delta
- status: APPROVED
- title: Fan-out Test Delta: One Agent Config, Four Harnesses
- summary: FAN-OUT TEST ENTRY, not for publication. Topic is real so the draft has something to cite: running the same inspector agent across four different execution harnesses from one configuration, as the harness_portability example does.
- sources:
  - https://github.com/omnigent-ai/omnigent
  - https://github.com/dmatrix/omnigent_examples/tree/main/examples/harness_portability

