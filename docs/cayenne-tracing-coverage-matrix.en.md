# Cayenne Tracing Coverage Matrix: Current Setup vs Copilot SDK + OpenTelemetry + Application Insights Only

- **Status**: Research / Draft
- **Scope**: Coverage analysis for migrating every currently traced data point to an AppInsights-only stack
- **Related documents**: [`adr-telemetry-redesign.md`](./adr-telemetry-redesign.md), [`telemetry.md`](./telemetry.md), [`cayenne-tracing-with-app-insights.en.md`](./cayenne-tracing-with-app-insights.en.md)

---

## 1. Complete Inventory of Information Currently Traced in Cayenne

The telemetry pipeline today consists of **three layers**.

### 1.1 Python Wrapper Spans (`workflow.py`)

#### (A) Parent span: `workflow {id}` — one per requirement

Created in `run_workflow()` via `tracer.start_as_current_span()`.

| Item | Value | Reference |
|---|---|---|
| Span name | `workflow {req_id}` | `src/cayenne_workflow/workflow.py:196` |
| `langfuse.trace.name` | `workflow {req_id}` | `src/cayenne_workflow/workflow.py:197` |
| `langfuse.trace.input` | JSON of `{requirement, info, id}` | `src/cayenne_workflow/workflow.py:198-208` |
| `langfuse.trace.output` | Whole workflow result dict as JSON | `src/cayenne_workflow/workflow.py:216-219` |
| Implicit | trace_id / span_id / start_time / end_time / status | Set by OTel SDK |

#### (B) Child spans: one per LLM step — three per requirement

Created in `_run_step()`. `workflow.py` calls it three times:

| Span name | Model | Prompt source |
|---|---|---|
| `要求分析` (Requirement analysis) | `gpt-4.1` | `prompts/requirement_analyzer.py: build_analyzer_prompt` |
| `プロセス要求分類` (Process classification) | `gpt-4.1` | `prompts/process_classifier.py: build_classifier_prompt` |
| `適合性判定` (Conformance determination) | `gpt-5.4` (`reasoning_effort="high"`) | `prompts/determiner.py: build_determiner_prompt` |

Attributes per child span:

| Attribute | Value | Source |
|---|---|---|
| `langfuse.observation.type` | `"generation"` | hardcoded at `workflow.py:135` |
| `gen_ai.request.model` | Model name | `workflow.py:136` |
| `langfuse.observation.input` | Full prompt | `workflow.py:137` |
| `langfuse.observation.output` | LLM JSON response (parsed) | `workflow.py:141-144` |
| `gen_ai.usage.input_tokens` | Input tokens | `ASSISTANT_USAGE` event |
| `gen_ai.usage.output_tokens` | Output tokens | `ASSISTANT_USAGE` event |
| `gen_ai.usage.cache_read.input_tokens` | Cache read tokens | `ASSISTANT_USAGE` event |

`UsageCapture` also receives `cost`, `duration`, `cache_write_tokens`, `model`, `copilot_usage`, and `api_call_id` from the `ASSISTANT_USAGE` event, but **none of these are currently put on the span**.

### 1.2 Copilot CLI Subprocess Spans

Only emitted when `CAYENNE_CLI_FILE_EXPORT=true` (disabled by default).

For each `send_and_wait`, the CLI generates two spans (`invoke_agent` → `chat`) attached to the active Python parent (e.g., `要求分析`).

| Attribute | invoke_agent | chat | Description |
|---|---|---|---|
| `gen_ai.operation.name` | `"invoke_agent"` | `"chat"` | Operation type |
| `gen_ai.request.model` | yes | yes | Request model |
| `gen_ai.response.model` | yes | yes | Response model |
| `gen_ai.input.messages` | yes | yes | Full request messages (JSON string) |
| `gen_ai.output.messages` | yes | yes | Full response messages (JSON string) |
| `gen_ai.usage.input_tokens` | yes | yes | Input tokens |
| `gen_ai.usage.output_tokens` | yes | yes | Output tokens |
| `gen_ai.usage.cache_read.input_tokens` | – | yes | Cache read tokens |
| `gen_ai.conversation.id` | yes | yes | Session/conversation ID |
| `gen_ai.agent.id` | yes | – | Agent ID |
| `github.copilot.turn_count` | yes | – | Conversation turns |
| `github.copilot.server_duration` | – | yes | Server-side duration |
| `github.copilot.cost` | – | yes | Cost |

**Important**: ADR Decision 1 ("do not send CLI spans to Langfuse") means this rich data is currently visible only in the local `traces.jsonl`.

### 1.3 Exporters (Destinations)

| Path | Exporter | Purpose | Default |
|---|---|---|---|
| ① Python → file | `JsonlFileExporter` (custom) | Local record at `output/{batch}/traces.jsonl` | Always on |
| ② Python → OTLP HTTP | `OTLPSpanExporter` | Langfuse, etc. via `OTLP_ENDPOINT` + `OTEL_EXPORTER_OTLP_HEADERS` | Only when `OTLP_ENDPOINT` is set |
| ③ CLI → file | Built-in Copilot SDK file exporter | Appends to the same `traces.jsonl` | Only when `CAYENNE_CLI_FILE_EXPORT=true` |

### 1.4 Lifecycle

`prepare_run_artifacts()` decides `output/{YYYYMMDDHHmm}_{stem}/traces.jsonl`, and `provider.shutdown()` flushes pending spans (`main.py:81`).

---

## 2. One-to-One Mapping for "Copilot SDK + OTel + Application Insights Only"

No Langfuse, no LangChain.

### 2.1 Parent Span Information

| Today's attribute | What it carries | AppInsights-only replacement | How it appears in AppInsights |
|---|---|---|---|
| Span name `workflow {id}` | Trace display name | **Reuse as-is** | `requests` table → `name` column |
| `langfuse.trace.name` | Langfuse-only | **Drop** (duplicates the span name) | – |
| `langfuse.trace.input` | JSON of `{requirement, info, id}` | **Replace with `gen_ai.input.messages`** (OTel GenAI standard) or a custom attribute like `cayenne.workflow.input` | Stored as a string in `customDimensions`. Foundry Portal renders `gen_ai.input.messages` as Input |
| `langfuse.trace.output` | Workflow result dict | **Replace with `gen_ai.output.messages`** | Same as above |
| `trace_id` / `span_id` etc. | OTel standard | **Reuse** | `requests.id` / `operation_Id` |

### 2.2 Child Span Information (LLM Steps)

| Today's attribute | What it carries | AppInsights-only replacement |
|---|---|---|
| Span name (e.g., `要求分析`) | Business step name | OTel canonical form is `{operation} {model}`. To keep the business name, set `gen_ai.operation.name="要求分析"` and use it as the span name |
| `langfuse.observation.type=generation` | Langfuse-only | **Drop**. Foundry Portal recognizes Generation by the presence of `gen_ai.*` attributes |
| `gen_ai.request.model` | OTel standard | **Reuse** |
| `langfuse.observation.input` | Full prompt | **Replace with `gen_ai.input.messages`** (requires `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`) |
| `langfuse.observation.output` | LLM JSON response | **Replace with `gen_ai.output.messages`** |
| `gen_ai.usage.input_tokens` | OTel standard | **Reuse** |
| `gen_ai.usage.output_tokens` | OTel standard | **Reuse** |
| `gen_ai.usage.cache_read.input_tokens` | OTel standard | **Reuse** |

> **Note 1**: The spec for `gen_ai.input.messages` / `gen_ai.output.messages` expects a JSON array of messages, but `customDimensions` stores values as strings, so a JSON string works fine. Foundry Portal parses it for rendering.
>
> **Note 2**: A single attribute is capped at 64 KB (raised from 8 KB). For very long prompts, use a span event (`gen_ai.content.prompt`).

### 2.3 CLI Subprocess Spans

This is the **only tricky part**. The CLI emits OTLP HTTP/JSON, but AppInsights' native OTLP ingestion requires Protobuf + Entra auth, so **direct delivery is impossible**. Three options:

| Option | Extra component | Information captured | Recommendation |
|---|---|---|---|
| **A. Drop CLI spans** (mirrors today's Langfuse setup) | None | Only what is on the Python wrapper spans. CLI-specific `github.copilot.cost` / `server_duration` / `agent.id` are lost | **Best — minimal dependencies** |
| **B. Bridge via OpenTelemetry Collector** | One OTel Collector contrib (Docker / sidecar) | Every CLI span attribute reaches AppInsights | OK if Collector counts as part of "OpenTelemetry" in your scope |
| **C. Post-process JSONL** | Small script | Forwards CLI spans after the batch finishes (no real-time visibility) | Fallback when you cannot run a Collector |

#### What you "lose" with Option A

`UsageCapture` already receives the following fields from `ASSISTANT_USAGE` (so they can be obtained on the Python side without CLI spans):

| Field | Type | Description |
|---|---|---|
| `input_tokens` | float | Input tokens |
| `output_tokens` | float | Output tokens |
| `cache_read_tokens` | float | Cache read tokens |
| `cache_write_tokens` | float | Cache write tokens |
| `model` | str | Model identifier |
| `cost` | float | Model multiplier cost |
| `duration` | float | API call duration (ms) |
| `copilot_usage` | object | Detailed billing (token_details, total_nano_aiu) |
| `api_call_id` | str | API call identifier |

→ With Option A, the following equivalences hold once you copy these values onto the Python wrapper span:

| CLI span attribute | How to get the equivalent on Python side |
|---|---|
| `gen_ai.request.model` | Already known via `_run_step` argument `model` |
| `gen_ai.response.model` | Add `ASSISTANT_USAGE.model` to the span |
| `gen_ai.input.messages` | The `prompt` passed to `_run_step` |
| `gen_ai.output.messages` | Return value of `_send_and_parse` |
| `gen_ai.usage.*_tokens` | Already captured |
| `gen_ai.conversation.id` | Add `session.id` to the span |
| `gen_ai.agent.id` | (Not available outside the CLI; no equivalent) |
| `github.copilot.cost` | Add `ASSISTANT_USAGE.cost` to the span |
| `github.copilot.server_duration` | Add `ASSISTANT_USAGE.duration` to the span |
| `github.copilot.turn_count` | Always 1 because sessions are split per step |
| `gen_ai.usage.cache_read.input_tokens` | Already captured |

→ Conclusion: **Option A is sufficient.** The only items lost are `gen_ai.agent.id` and `github.copilot.turn_count`, both of which are low-value for workflow analysis.

#### What Option B (Collector bridge) buys you on top

- Preserves the `invoke_agent` → `chat` parent/child relationship inside the CLI when shipped to AppInsights
- Useful when you want to separate "CLI startup time" from "server processing time" in latency analysis
- Matches the Microsoft reference architecture for AI coding agents

### 2.4 Replacing Exporters (Destinations)

| Today | AppInsights-only |
|---|---|
| ① `JsonlFileExporter` (always on) | **Keep** as a fail-safe local backup |
| ② Langfuse `OTLPSpanExporter` (optional) | **Drop** or replace with `AzureMonitorTraceExporter` |
| ③ CLI built-in file exporter (opt-in) | Option A: drop / Option B: `exporter_type="otlp-http"` + `otlp_endpoint=Collector` |

Concrete swap:

| Old | New |
|---|---|
| `from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter` | `from azure.monitor.opentelemetry.exporter import AzureMonitorTraceExporter` |
| `OTLPSpanExporter(endpoint=...)` | `AzureMonitorTraceExporter(connection_string=os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING"))` |
| `SimpleSpanProcessor` | `BatchSpanProcessor` (recommended for high-volume traffic) |

---

## 3. How It Looks in Application Insights

OTel spans are mapped to AppInsights tables as follows.

| OTel concept | AppInsights table / column |
|---|---|
| Span (kind=SERVER/CONSUMER/INTERNAL parents) | `requests` table |
| Span (kind=CLIENT/PRODUCER/INTERNAL children) | `dependencies` table |
| Span attribute (`gen_ai.*`, etc.) | `customDimensions` (JSON) |
| Span event | `traces` table |
| trace_id | `operation_Id` |
| Parent span | `operation_ParentId` |

Source: <https://learn.microsoft.com/en-us/azure/azure-monitor/app/opentelemetry-add-modify>

### Cayenne Span Layout in AppInsights

```
requests table:
  workflow REQ-001                     (parent span)
    └ customDimensions:
        gen_ai.operation.name = "workflow"
        gen_ai.input.messages = "{...}"
        gen_ai.output.messages = "{...}"

dependencies table:
  要求分析                              (child span)
    └ operation_ParentId = id of workflow REQ-001
    └ customDimensions:
        gen_ai.request.model = "gpt-4.1"
        gen_ai.input.messages = "<prompt>"
        gen_ai.output.messages = "<JSON response>"
        gen_ai.usage.input_tokens = 12345
        gen_ai.usage.output_tokens = 678
  プロセス要求分類                      (same shape)
  適合性判定                            (same shape)
```

### KQL Query Example

```kusto
// Workflow runs in the last 24 hours with token usage
dependencies
| where timestamp > ago(24h)
| where name in ("要求分析", "プロセス要求分類", "適合性判定")
| extend model = tostring(customDimensions["gen_ai.request.model"])
| extend in_tokens = toint(customDimensions["gen_ai.usage.input_tokens"])
| extend out_tokens = toint(customDimensions["gen_ai.usage.output_tokens"])
| project timestamp, operation_Id, name, model, in_tokens, out_tokens, duration
| summarize total_in=sum(in_tokens), total_out=sum(out_tokens), runs=count()
    by name, model
```

---

## 4. Minimal Code Changes Required

### `pyproject.toml`

```diff
 dependencies = [
     "github-copilot-sdk[telemetry]>=0.2.0",
     "opentelemetry-sdk>=1.0.0",
-    "opentelemetry-exporter-otlp-proto-http>=1.0.0",
+    "azure-monitor-opentelemetry-exporter>=1.0.0",
     ...
 ]
```

### `.env.example`

```diff
-OTLP_ENDPOINT="https://<your-langfuse-host>/api/public/otel"
-OTEL_EXPORTER_OTLP_HEADERS="Authorization=Basic <base64(public_key:secret_key)>"
+APPLICATIONINSIGHTS_CONNECTION_STRING="InstrumentationKey=<key>;IngestionEndpoint=https://<region>.in.applicationinsights.azure.com/"
+# Only required to render input/output in the Foundry Portal
+AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true
+OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true
```

### `src/cayenne_workflow/telemetry.py`

```diff
-from opentelemetry.sdk.trace.export import SimpleSpanProcessor
+from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

 def setup_telemetry(trace_path: Path) -> TracerProvider:
     provider = TracerProvider()
     provider.add_span_processor(SimpleSpanProcessor(JsonlFileExporter(trace_path)))

-    otlp_endpoint = os.getenv("OTLP_ENDPOINT")
-    if otlp_endpoint:
-        try:
-            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
-            traces_endpoint = otlp_endpoint.rstrip("/") + "/v1/traces"
-            provider.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter(endpoint=traces_endpoint)))
+    conn_str = os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING")
+    if conn_str:
+        from azure.monitor.opentelemetry.exporter import AzureMonitorTraceExporter
+        provider.add_span_processor(
+            BatchSpanProcessor(AzureMonitorTraceExporter(connection_string=conn_str))
+        )
+        logger.info("Application Insights exporter enabled")

     trace.set_tracer_provider(provider)
     return provider
```

### `src/cayenne_workflow/workflow.py`

Replace the attribute assignments inside `_run_step()`:

```diff
 with tracer.start_as_current_span(step_name) as span:
-    span.set_attribute("langfuse.observation.type", "generation")
+    span.set_attribute("gen_ai.operation.name", step_name)
+    span.set_attribute("gen_ai.system", "azure.openai")
     span.set_attribute("gen_ai.request.model", model)
-    span.set_attribute("langfuse.observation.input", prompt)
+    span.set_attribute("gen_ai.input.messages", prompt)

     result = await _send_and_parse(session, prompt, extract_key)

     span.set_attribute(
-        "langfuse.observation.output",
+        "gen_ai.output.messages",
         json.dumps(result, ensure_ascii=False),
     )
```

Apply the same idea to the parent span in `run_workflow()`:

```diff
 with tracer.start_as_current_span(f"workflow {input_data['id']}") as span:
-    span.set_attribute("langfuse.trace.name", f"workflow {input_data['id']}")
-    span.set_attribute("langfuse.trace.input", json.dumps({...}))
+    span.set_attribute("gen_ai.operation.name", "workflow")
+    span.set_attribute("gen_ai.input.messages", json.dumps({...}))
     ...
-    span.set_attribute("langfuse.trace.output", json.dumps(result, ensure_ascii=False))
+    span.set_attribute("gen_ai.output.messages", json.dumps(result, ensure_ascii=False))
```

Surface fields that `UsageCapture` already receives but the span never exposes (Option A compensation):

```diff
 _USAGE_ATTR_MAP = {
     "input_tokens": "gen_ai.usage.input_tokens",
     "output_tokens": "gen_ai.usage.output_tokens",
     "cache_read_tokens": "gen_ai.usage.cache_read.input_tokens",
+    "cache_write_tokens": "gen_ai.usage.cache_write.input_tokens",
+    "model": "gen_ai.response.model",
+    "cost": "github.copilot.cost",
+    "duration": "github.copilot.server_duration",
+    "api_call_id": "github.copilot.api_call_id",
 }
```

---

## 5. Coverage Summary

### Option A (no Collector)

| Item currently traced | Covered? |
|---|---|
| Parent span name / input / output | yes — fully covered with `gen_ai.*` attributes |
| Child span name / model / input / output | yes — fully covered with `gen_ai.*` attributes |
| Token usage (input / output / cache_read) | yes — reused as-is |
| Cache write / cost / duration | yes — covered by extending `_USAGE_ATTR_MAP` |
| CLI span hierarchy (`invoke_agent` → `chat`) | no — lost (information itself can be aggregated on the Python wrapper span) |
| `gen_ai.agent.id` / `github.copilot.turn_count` | no — lost (low business impact) |
| Local `traces.jsonl` backup | yes — preserved |
| W3C trace context (CLI ↔ Python correlation) | yes — propagated automatically by Copilot SDK |

### Option B (with Collector)

| Item currently traced | Covered? |
|---|---|
| **All of the above** | yes — including the CLI parent/child structure |

---

## 6. Conclusion

**Yes, Cayenne can ship today's traced information using only Copilot SDK + OpenTelemetry + Azure Application Insights.**

- **Option A (no Collector)** is the recommended minimum-dependency setup. The only losses are `gen_ai.agent.id` and `github.copilot.turn_count`; copying the unused `UsageCapture` fields onto the wrapper span actually increases the captured information density.
- **Option B (with Collector)** is appropriate only when the CLI parent/child structure must be preserved verbatim. It buys total fidelity in exchange for one extra infrastructure component.
- All `langfuse.*` attributes can be removed in either option.

---

## 7. Official Documentation Evidence

| Topic | URL | Relevant statement |
|---|---|---|
| GitHub Copilot SDK telemetry spec | <https://docs.github.com/en/copilot/how-tos/copilot-sdk/observability/opentelemetry> | All `TelemetryConfig` options; Python keys for `exporter_type` and `otlp_endpoint` |
| Copilot SDK OTel cross-language spec | <https://github.com/github/copilot-sdk/blob/main/docs/observability/opentelemetry.md> | Python install: `pip install copilot-sdk[telemetry]` |
| Copilot CLI protocol limitation | <https://github.com/github/copilot-cli/issues/2934> | "only exports OTLP over HTTP as `application/json`"; "`OTEL_EXPORTER_OTLP_PROTOCOL` env var is silently ignored" |
| Azure Monitor OpenTelemetry Distro (Python) | <https://learn.microsoft.com/en-us/python/api/overview/azure/monitor-opentelemetry-readme?view=azure-python> | `configure_azure_monitor(connection_string=...)`; auto-pickup from `APPLICATIONINSIGHTS_CONNECTION_STRING` |
| Azure Monitor OpenTelemetry Exporter README | <https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/monitor/azure-monitor-opentelemetry-exporter/README.md> | `AzureMonitorTraceExporter`; `ApplicationInsightsSampler` |
| Application Insights custom attributes | <https://learn.microsoft.com/en-us/azure/azure-monitor/app/opentelemetry-add-modify> | Span attributes flow into `customDimensions` |
| Custom property size raised to 64 KB | <https://github.com/Azure/azure-sdk-for-python/pull/44684> | "Increase size of custom properties for Span/LogRecords to 64kb" |
| Foundry client-side tracing | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-client-side> | Requires `AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true` and `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` |
| Foundry tracing setup | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-setup> | Linking Application Insights; 2–5 minute display delay; Log Analytics Reader role |
| OTel GenAI Semantic Conventions | <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/> | Span name `{gen_ai.operation.name} {gen_ai.request.model}`; capturing inputs/outputs is opt-in by default |
| Azure AI Inference extension | <https://opentelemetry.io/docs/specs/semconv/gen-ai/azure-ai-inference/> | `gen_ai.provider.name = "azure.ai.inference"` |
| Application Insights native OTLP ingestion | <https://learn.microsoft.com/en-us/azure/azure-monitor/containers/opentelemetry-protocol-ingestion> | OTel Collector contrib + `otlphttp/azuremonitor` exporter + `azureauth` |
| Monitoring AI coding agents from Grafana | <https://learn.microsoft.com/en-us/azure/managed-grafana/grafana-opentelemetry-app-insights> | Reference architecture: Copilot/Claude/OpenClaw → Collector → AppInsights |
