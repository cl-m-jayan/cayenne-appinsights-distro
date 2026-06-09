# Tracing Cayenne with Only GitHub Copilot SDK + OpenTelemetry + Azure Application Insights

- **Status**: Research / Draft
- **Audience**: Telemetry migration reviewers — non-implementer focused (no code samples, narrative + tables only)
- **Related documents**: [`adr-telemetry-redesign.md`](./adr-telemetry-redesign.md), [`telemetry.md`](./telemetry.md), [`cayenne-tracing-coverage-matrix.en.md`](./cayenne-tracing-coverage-matrix.en.md), [`cayenne-tracing-with-app-insights.en.md`](./cayenne-tracing-with-app-insights.en.md)

The objective: keep the same observability fidelity Cayenne has today, but using only three components — GitHub Copilot SDK (with its built-in OpenTelemetry support), the OpenTelemetry SDK, and Azure Application Insights. No Langfuse, no LangChain, no third-party trace backend.

This document is organised in six parts: (1) the complete inventory of what is traced today, (2) how that tracing happens today, (3) how each piece can be reproduced on the target stack, (4) a coverage summary, (5) the required setup steps, and (6) the supporting evidence from official documentation.

---

## 1. What Information Cayenne Currently Traces

The pipeline produces one trace per requirement processed. Each trace is composed of three layers of spans and several lifecycle artifacts.

### 1.1 Workflow-level information (parent span)

For every requirement Cayenne creates one parent span named `workflow {id}` carrying the following information:

| Item | Meaning |
|---|---|
| Span name | A human-readable label of the workflow execution, including the requirement ID. |
| Trace name attribute | A duplicate of the span name carried in a Langfuse-specific attribute. |
| Trace input attribute | A serialised representation of the input payload (`requirement`, chapter info, requirement ID). |
| Trace output attribute | A serialised representation of the entire workflow output dictionary returned to `main.py`. |
| Implicit OpenTelemetry data | trace identifier, span identifier, start time, end time, status, span kind. |

This is the unit of work that is later joined with the Excel writer step in `main.py`.

### 1.2 LLM-step-level information (child spans)

Each requirement generates three child spans, one per LLM step:

- The "Requirement Analysis" span (uses GPT-4.1)
- The "Process Classification" span (uses GPT-4.1)
- The "Conformance Determination" span (uses GPT-5.4 with high reasoning effort)

Every child span carries:

| Item | Meaning |
|---|---|
| Step name | The Japanese business label (`要求分析`, `プロセス要求分類`, `適合性判定`). |
| Observation type marker | A Langfuse-specific marker that flags the span as a Generation. |
| Request model | The model identifier requested for that step. |
| Input attribute | The full prompt text sent to the model. |
| Output attribute | The structured JSON dictionary returned by the model after parsing. |
| Input tokens | Number of tokens consumed by the prompt, captured from the Copilot SDK's `ASSISTANT_USAGE` event. |
| Output tokens | Number of tokens produced by the model, captured from the same event. |
| Cache-read tokens | Number of input tokens served from prompt cache, captured from the same event. |

Note: the `ASSISTANT_USAGE` event the Copilot SDK fires also carries cache-write tokens, response model, cost, duration, the detailed `copilot_usage` billing object, and an API call identifier. Cayenne currently observes them but does not place them on the span.

### 1.3 Copilot CLI subprocess information (opt-in, two spans per LLM call)

Whenever the Copilot CLI subprocess is asked to emit telemetry (only when the environment variable `CAYENNE_CLI_FILE_EXPORT` is set to `true`), each `send_and_wait` produces two additional spans, parented to the matching Python wrapper span: an "invoke_agent" span and a nested "chat" span.

Both spans carry the operation name, the request and response models, the full input and output messages serialised as JSON strings, the input/output token counts, and the conversation identifier. The "invoke_agent" span additionally exposes an agent identifier and a turn count; the "chat" span additionally exposes the cache-read token count, server-side processing duration, and a cost figure.

These are the spans that today land only in the local `traces.jsonl` file because the architecture decision recorded in `docs/adr-telemetry-redesign.md` chose not to ship them to Langfuse.

### 1.4 Trace-context propagation

The Copilot SDK injects W3C trace context headers automatically when a Python span is active. As a result, the CLI-side spans share the same trace identifier as the Python wrapper span, allowing the pipeline to be reconstructed end-to-end inside any compliant backend.

### 1.5 Per-run artifacts

For every batch invocation, Cayenne creates an output directory containing the produced Excel evaluation sheet and a `traces.jsonl` file. The JSONL file is appended to by both the Python OpenTelemetry SDK (via a custom JSON-Lines exporter) and, when enabled, the Copilot CLI subprocess.

---

## 2. How Tracing Is Performed Today

Tracing today rests on four building blocks working in concert.

### 2.1 OpenTelemetry on the Python side

`telemetry.py` builds a tracer provider, attaches a custom JSON-Lines file exporter, and — if the environment variable `OTLP_ENDPOINT` is set — also attaches an OTLP HTTP exporter. Each LLM step is wrapped in a Python span by `workflow.py`, which sets the Langfuse and OpenTelemetry attributes listed above. Both exporters use a simple span processor.

### 2.2 Copilot SDK telemetry inside the CLI subprocess

The Python program creates the `CopilotClient` with a `SubprocessConfig` that may include a `TelemetryConfig`. When telemetry is enabled, the Copilot CLI subprocess produces its own OpenTelemetry spans for each `invoke_agent` and `chat` operation and writes them — currently — to the same JSONL file.

### 2.3 Usage capture from Copilot SDK events

A small helper called `UsageCapture` subscribes to the `ASSISTANT_USAGE` session event and remembers the most recent value for each LLM step. The captured token counts are then reflected onto the Python wrapper span just before it is closed.

### 2.4 The current backend choice

The OTLP exporter is configured to point at Langfuse. Langfuse classifies any span that carries `gen_ai.request.model` as a "Generation" observation, and surfaces the `langfuse.observation.input` and `langfuse.observation.output` attributes as the Input and Output panels of its UI. This is the reason Cayenne ended up using the proprietary `langfuse.*` attributes rather than the standard OpenTelemetry GenAI ones — the standard attributes were not (and at the time of the ADR are still not) rendered natively by Langfuse.

---

## 3. How Each Piece Can Be Reproduced With Copilot SDK + OpenTelemetry + Application Insights Alone

The migration falls into three independent decisions: where the Python spans go, where the CLI spans go, and how to phrase the attributes so that Application Insights and the Foundry Portal can render them properly.

### 3.1 Sending the Python wrapper spans to Application Insights

Application Insights ingests OpenTelemetry data through Microsoft's distribution called the Azure Monitor OpenTelemetry Distro. Microsoft Learn explicitly recommends this distro as a "one-stop-shop" for instrumenting Python applications and notes that the underlying exporter (Azure Monitor OpenTelemetry Exporter) can also be used directly when finer control is required. Because Cayenne already operates its own tracer provider, the cleanest fit is to attach the Azure Monitor exporter as an additional batch span processor on the existing provider, reading the Application Insights connection string either from a function argument or from the standard `APPLICATIONINSIGHTS_CONNECTION_STRING` environment variable.

Once that exporter is in place, every Python wrapper span (parent and child alike) flows directly to the Application Insights resource. Parent spans are stored in the `requests` table, child spans in the `dependencies` table, and every span attribute is exposed under the `customDimensions` JSON column. Microsoft Learn documents this mapping in the "Add and modify OpenTelemetry" guide.

### 3.2 What to do with the CLI-side spans

This is the only architectural decision that requires care. The Copilot CLI emits OpenTelemetry data over HTTP using the JSON encoding only — the Copilot CLI tracking issue #2934 confirms that the standard `OTEL_EXPORTER_OTLP_PROTOCOL` environment variable is silently ignored and the only accepted exporter types are `otlp-http` (JSON) and `file`. Application Insights' own native OTLP ingestion path, however, requires HTTP with the protobuf encoding plus Microsoft Entra authentication. The two are not directly compatible.

There are three viable options:

| Option | Description | Trade-off |
|---|---|---|
| Drop CLI spans | Disable the Copilot CLI's exporter (today's default) and rely entirely on the Python wrapper spans, after enriching them with the extra `ASSISTANT_USAGE` fields (response model, cost, duration, cache-write tokens, API call identifier). | Smallest dependency footprint. Loses the visible CLI parent/child span structure and two CLI-only attributes (the agent identifier and turn count). All the meaningful metrics are still captured because they originate in the SDK event, not the CLI span. |
| Bridge through an OpenTelemetry Collector | Run the Collector contrib distribution beside Cayenne, accepting OTLP/HTTP from the Copilot CLI on port 4318 and re-exporting the spans to Application Insights via the Azure Monitor exporter. Microsoft's "Monitor AI coding agents with Grafana" guide describes exactly this topology for Copilot-style agents. | Full fidelity, including the CLI parent/child structure. Adds one infrastructure component to operate. |
| Post-process the JSONL file | Continue to let the CLI write `traces.jsonl`, then upload the file to Application Insights via a small batch job after the workflow ends. | No real-time visibility, but no extra runtime infrastructure. |

For most operational needs, option 1 is sufficient: the data that Cayenne actually visualises (input, output, model, tokens, cost, duration) is already available on the Python side via the `ASSISTANT_USAGE` event, so the CLI spans become redundant once their useful fields have been mirrored onto the wrapper span.

### 3.3 Replacing Langfuse-specific attributes with Application-Insights-friendly ones

Application Insights stores any unrecognised attribute as a string inside `customDimensions`, so the existing Langfuse attributes would still be ingested — but they would not enable any rich UI, particularly inside the Foundry Portal's Observability view. The Foundry Portal's "Add client-side tracing to Foundry agents" article and the OpenTelemetry GenAI semantic conventions describe the canonical attributes that the Portal recognises.

The recommended attribute mapping is:

| Currently used attribute | Replacement | Rationale |
|---|---|---|
| `langfuse.trace.name` | The span name itself, optionally combined with `gen_ai.operation.name`. | Span name is already shown by Application Insights without a custom attribute; the Foundry Portal looks at `gen_ai.operation.name`. |
| `langfuse.trace.input` and `langfuse.trace.output` | `gen_ai.input.messages` and `gen_ai.output.messages` (with content recording opted in). | The Foundry Portal, the Microsoft GenAI tracing experience, and the OpenTelemetry GenAI Semantic Conventions all converge on these names. |
| `langfuse.observation.type=generation` | None — drop it. | The Foundry Portal classifies a span as a Generation by the presence of `gen_ai.*` attributes, not by an explicit type marker. |
| `langfuse.observation.input` and `langfuse.observation.output` | `gen_ai.input.messages` and `gen_ai.output.messages`. | Same as above, but applied at the LLM-step level. |
| `gen_ai.request.model` | Same name. | Already standards-compliant, no change needed. |
| `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens` | Same names. | Already standards-compliant. |
| Currently unused `ASSISTANT_USAGE` fields (cache-write tokens, response model, cost, duration, API call identifier) | New attributes such as `gen_ai.usage.cache_write.input_tokens`, `gen_ai.response.model`, `github.copilot.cost`, `github.copilot.server_duration`, `github.copilot.api_call_id`. | These compensate for the CLI spans being dropped under option 1. |

Two practical considerations follow:

1. The Microsoft documentation requires two environment variables before the Foundry Portal will render input and output content: `AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING` and `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT`, both set to `true`. Without them, the tracing subsystem either does not emit spans or omits the message content.
2. Application Insights enforces a per-attribute size limit: 8 KB historically, raised to 64 KB by the Azure SDK pull request #44684. Long prompts that exceed this limit must be either truncated, summarised, or moved to a span event (`gen_ai.content.prompt` / `gen_ai.content.completion`).

### 3.4 Replacing the local JSONL file

The custom JSON-Lines exporter remains useful as a fail-safe local record of every run. It can stay exactly as it is. Only the OTLP HTTP exporter (the one currently pointing at Langfuse) needs to be removed or replaced by the Azure Monitor exporter described in section 3.1.

### 3.5 Trace-context propagation in the new topology

The W3C trace-context propagation that the Copilot SDK performs automatically continues to work unchanged: whether or not the CLI's spans are exported, the trace identifier is shared with the Python span. This means that even under option 1 (dropping CLI spans entirely), every wrapper span and every related Application Insights record share a single `operation_Id`, preserving end-to-end correlation.

---

## 4. Coverage Summary

The table below maps every distinct piece of information traced today against the recommended replacement under the target stack.

| Information traced today | Captured under "Copilot SDK + OpenTelemetry + Application Insights only"? | Where it lives in Application Insights |
|---|---|---|
| Workflow-level span name and timestamps | Yes, identical | `requests` table |
| Workflow input and output payload | Yes, via `gen_ai.input.messages` / `gen_ai.output.messages` | `customDimensions` of the request |
| LLM-step span name and timestamps | Yes, identical | `dependencies` table |
| LLM-step prompt and structured response | Yes, via `gen_ai.input.messages` / `gen_ai.output.messages` | `customDimensions` of the dependency |
| Request model | Yes, via `gen_ai.request.model` | `customDimensions` |
| Input, output, and cache-read token counts | Yes, via the standard `gen_ai.usage.*` attributes | `customDimensions` |
| Cache-write tokens, response model, cost, duration, API call identifier | Yes, after surfacing the unused `ASSISTANT_USAGE` fields onto the wrapper span | `customDimensions` |
| CLI parent/child span structure (`invoke_agent` → `chat`) | Only under option 2 (with a Collector). Under option 1 it is collapsed into a single wrapper span, but no metric is lost | `dependencies` chain (option 2 only) |
| CLI-only agent identifier and turn count | Lost under option 1; preserved under option 2 | n/a or `customDimensions` (option 2) |
| Local JSONL backup | Yes, unchanged | n/a — written to disk |
| End-to-end trace correlation across Python and CLI | Yes, the Copilot SDK propagates W3C context regardless of the chosen option | Shared `operation_Id` |
| LLM "thought process" expressed as the `justification` JSON field | Yes, because the entire JSON output is preserved in `gen_ai.output.messages` | `customDimensions` |
| Reasoning-token usage of GPT-5.4 | Possible if the `ASSISTANT_USAGE` event exposes it; the OpenTelemetry GenAI specification reserves `gen_ai.usage.reasoning_tokens` for this purpose | `customDimensions` once added |

The conclusion is unambiguous: **every observable piece of information Cayenne traces today can be carried over to the Copilot-SDK + OpenTelemetry + Application Insights stack.** The only items that genuinely disappear under the leanest option (no Collector) are the CLI-internal agent identifier and turn count, both of which have low operational value for Cayenne's workflow analytics.

---

## 5. Required Setup Steps

The migration consists of the following discrete actions. None of them require modifying business logic.

1. **Provision Application Insights.** Create the Application Insights resource in the Azure portal and capture its connection string. If the workflow needs to be visible inside the Foundry Portal, link the Application Insights resource to a Foundry project from the Portal's Observability tab. Microsoft Learn documents both steps in the "Set up tracing in Microsoft Foundry" article.
2. **Install Microsoft's Python distribution.** Add either `azure-monitor-opentelemetry` (the one-line distro) or `azure-monitor-opentelemetry-exporter` (the lower-level exporter) to the project's dependencies. The official README of each package describes the parameters of the connection — most importantly the connection string and the optional `ApplicationInsightsSampler`.
3. **Configure environment variables.** Set `APPLICATIONINSIGHTS_CONNECTION_STRING` to the value obtained in step 1; set `AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING` to `true` so the Foundry Portal recognises the GenAI surface; set `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` to `true` if and only if message content should be persisted (this implies a PII review).
4. **Adjust Cayenne's tracer provider.** Replace the Langfuse-targeted OTLP HTTP exporter in `telemetry.py` with the Azure Monitor exporter, and switch the span processor used for the new exporter from the simple variant to the batch variant — Microsoft and the OpenTelemetry SDK both recommend batching for HTTP exporters in production.
5. **Rephrase the span attributes.** Replace `langfuse.trace.input` / `langfuse.trace.output` / `langfuse.observation.input` / `langfuse.observation.output` with `gen_ai.input.messages` / `gen_ai.output.messages`, drop the explicit `langfuse.observation.type=generation` flag, and add the unused `ASSISTANT_USAGE` fields (response model, cache-write tokens, cost, duration, API call identifier) using the corresponding `gen_ai.*` and `github.copilot.*` attribute names. The OpenTelemetry GenAI specification governs the canonical names.
6. **Decide what to do about CLI spans.** Choose between (a) keeping the Copilot CLI exporter disabled and relying on Python-side spans, (b) running an OpenTelemetry Collector contrib instance and configuring the Copilot CLI to send to it, or (c) preserving the JSONL file and post-processing it later. Microsoft's "Monitor AI coding agents with Grafana" article documents the Collector topology end-to-end if option (b) is chosen.
7. **Verify in the Foundry Portal.** After running the workflow, allow the documented two-to-five-minute ingestion delay and confirm in Observability → Traces that workflow spans appear, that each LLM step is rendered as a Generation observation, and that input/output content is visible (when content recording is enabled).

---

## 6. Official Documentation Evidence

| Topic | Source | What it confirms |
|---|---|---|
| Copilot SDK telemetry options | <https://docs.github.com/en/copilot/how-tos/copilot-sdk/observability/opentelemetry> and <https://github.com/github/copilot-sdk/blob/main/docs/observability/opentelemetry.md> | The full set of `TelemetryConfig` fields (exporter type, OTLP endpoint, file path, source name, capture-content flag) and the W3C trace-context propagation behaviour. |
| Copilot CLI protocol limitation | <https://github.com/github/copilot-cli/issues/2934> | "Copilot CLI's OpenTelemetry support … only exports OTLP over HTTP as `application/json`. The standard `OTEL_EXPORTER_OTLP_PROTOCOL` env var is silently ignored." |
| Azure Monitor OpenTelemetry Distro for Python | <https://learn.microsoft.com/en-us/python/api/overview/azure/monitor-opentelemetry-readme?view=azure-python> and <https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/monitor/azure-monitor-opentelemetry/README.md> | The recommended one-line setup, connection-string handling, and the auto-pickup from the `APPLICATIONINSIGHTS_CONNECTION_STRING` environment variable. |
| Azure Monitor OpenTelemetry Exporter (lower-level) | <https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/monitor/azure-monitor-opentelemetry-exporter/README.md> | Direct usage of the trace exporter and the recommendation to use `ApplicationInsightsSampler`. |
| Mapping between OpenTelemetry spans and Application Insights tables | <https://learn.microsoft.com/en-us/azure/azure-monitor/app/opentelemetry-add-modify> | Confirms that span attributes flow into `customDimensions` and explains how to add or modify attributes. |
| Custom-property size raised from 8 KB to 64 KB | <https://github.com/Azure/azure-sdk-for-python/pull/44684> | "Increase size of custom properties for Span/LogRecords to 64kb." |
| Foundry Portal client-side tracing | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-client-side> | Requires both `AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true` and `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`; troubleshooting list explicitly addresses missing message content and missing spans. |
| Foundry Portal tracing setup | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-setup> | How to link Application Insights from a Foundry project, the two-to-five-minute ingestion delay, and the role requirements. |
| OpenTelemetry GenAI semantic conventions | <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/> | Canonical span name format `{gen_ai.operation.name} {gen_ai.request.model}`, the message-content opt-in policy, and the planned reasoning-token attribute. |
| OpenTelemetry GenAI Azure AI Inference extension | <https://opentelemetry.io/docs/specs/semconv/gen-ai/azure-ai-inference/> | Defines `gen_ai.provider.name = azure.ai.inference` and the Azure-specific overrides. |
| Native OTLP ingestion into Azure Monitor | <https://learn.microsoft.com/en-us/azure/azure-monitor/containers/opentelemetry-protocol-ingestion> | Documents that the native OTLP ingestion path requires HTTP/Protobuf with Microsoft Entra authentication, validating why a Collector bridge is required for the Copilot CLI's HTTP/JSON exporter. |
| Monitoring AI coding agents with Grafana via Application Insights | <https://learn.microsoft.com/en-us/azure/managed-grafana/grafana-opentelemetry-app-insights> | Exact reference architecture — Copilot/Claude/OpenClaw → OpenTelemetry Collector → Azure Monitor exporter → Application Insights — and the rationale for using the contrib distribution. |
| Langfuse OpenTelemetry mapping (for context, comparing the existing setup) | <https://langfuse.com/docs/integrations/opentelemetry> | Confirms that Langfuse picks the Generation observation type from `gen_ai.request.model` and renders the input/output panes from `langfuse.observation.input` / `langfuse.observation.output`, explaining why those proprietary names appear in Cayenne today. |

These sources collectively support every architectural choice and configuration value cited above.
