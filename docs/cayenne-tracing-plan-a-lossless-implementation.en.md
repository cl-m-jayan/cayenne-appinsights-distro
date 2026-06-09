# Cayenne Tracing Migration Implementation Plan: Option A (No Collector) with Zero Information Loss

- **Status**: Implementation Plan / Draft
- **Scope**: Concrete implementation steps to migrate Cayenne (cayenne-github-workflow) tracing destination from Langfuse to "Copilot SDK + OpenTelemetry + Azure Application Insights only"
- **Approach**: **Option A only** (do not stand up an OpenTelemetry Collector). The design goal is to **lose none of the currently traced information**, including the `gen_ai.agent.id` and `github.copilot.turn_count` equivalents that were previously considered "lost" under Option A.
- **Status of this document**: This document is **self-contained**. All background needed to evaluate the migration (the current tracing setup, the migration options, and the delta vs. the prior analysis) is inlined here (§1), so you do not need to read any other document to understand it.

---

## 0. TL;DR

1. **Only the export destination changes.** The business logic (5-step pipeline) is untouched.
2. CLI subprocess spans are **not sent** (= no Collector = Option A).
3. Instead, all information that previously lived only on CLI spans is **consolidated onto the Python wrapper spans**. The `cost` / `duration` / `cache_write_tokens` / `model` / `copilot_usage` / `api_call_id` fields that `UsageCapture` already receives from the `ASSISTANT_USAGE` event but currently discards are turned into span attributes.
4. The `gen_ai.agent.id` and `github.copilot.turn_count` that were previously deemed "lost under Option A" are **reproduced on the Python side as semantically equivalent values**, bringing information loss to zero (the key point of this plan; see §5).
5. All `langfuse.*` attributes are removed and unified to the OTel GenAI Semantic Conventions `gen_ai.*` attributes.

> **Conclusion**: Option A gives up only the "physical parent-child topology of CLI spans (`invoke_agent` → `chat`)". **All semantic information (observable metrics, IDs, turn counts) is preserved.**

---

## 1. Background: Current Tracing Setup and Migration Options

> This chapter inlines the background needed to understand the plan without reading any other document.

### 1.1 The Three Layers Cayenne Currently Traces

Cayenne's telemetry consists of **three layers** and produces one trace per processed requirement.

**(A) Python wrapper span (parent) — one per requirement**

The `workflow {req_id}` span created in `run_workflow()`.

| Item | Value |
|---|---|
| span name | `workflow {req_id}` |
| `langfuse.trace.name` | `workflow {req_id}` (Langfuse-only attribute, duplicates the span name) |
| `langfuse.trace.input` | JSON string of `{requirement, info, id}` |
| `langfuse.trace.output` | Whole workflow result dict as JSON |
| Implicit attributes | trace_id / span_id / start_time / end_time / status (set by the OTel SDK) |

**(B) Python wrapper spans (children) — three per requirement**

Created per LLM step in `_run_step()`.

| span name | model | prompt source |
|---|---|---|
| `要求分析` (Requirement analysis) | `gpt-4.1` | `prompts/requirement_analyzer.py` |
| `プロセス要求分類` (Process classification) | `gpt-4.1` | `prompts/process_classifier.py` |
| `適合性判定` (Conformance determination) | `gpt-5.4` (`reasoning_effort="high"`) | `prompts/determiner.py` |

Attributes per child span: `langfuse.observation.type="generation"` / `gen_ai.request.model` / `langfuse.observation.input` (full prompt) / `langfuse.observation.output` (response JSON) / `gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens` / `gen_ai.usage.cache_read.input_tokens`.

> `UsageCapture` also receives `cost` / `duration` / `cache_write_tokens` / `model` / `copilot_usage` / `api_call_id` from the `ASSISTANT_USAGE` event, but **none of these are currently put on the span** (this plan recovers them; §3 / §5).

**(C) Copilot CLI subprocess spans — opt-in**

Only enabled when the environment variable `CAYENNE_CLI_FILE_EXPORT=true` (disabled by default). For each `send_and_wait`, the CLI generates two spans (`invoke_agent` → `chat`) attached to the active Python parent (e.g., `要求分析`). Their attributes:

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

> Today this CLI span data is visible only in the local `traces.jsonl` (it is not sent to Langfuse).

**Exporters (destinations)**

| Path | Exporter | Default |
|---|---|---|
| ① Python → file | `JsonlFileExporter` (custom) → `output/{batch}/traces.jsonl` | Always on |
| ② Python → OTLP HTTP | `OTLPSpanExporter` (Langfuse etc., when `OTLP_ENDPOINT` is set) | Optional |
| ③ CLI → file | Built-in Copilot SDK file exporter (appends to the same `traces.jsonl`) | Only when `CAYENNE_CLI_FILE_EXPORT=true` |

### 1.2 The Three Migration Options (A / B / C)

The Copilot CLI can only export OpenTelemetry data over **HTTP/JSON** (`OTEL_EXPORTER_OTLP_PROTOCOL` is silently ignored). Application Insights native OTLP ingestion, on the other hand, requires **HTTP/Protobuf + Microsoft Entra auth**, so CLI spans **cannot be sent directly to AppInsights**. Given this, there are three options:

| Option | Content | Added component | Trade-off |
|---|---|---|---|
| **A. Do not send CLI spans** | Leave the CLI exporter disabled and consolidate onto the Python wrapper spans. CLI-specific info is backfilled on the Python side from `ASSISTANT_USAGE` | None | Shortest path, minimal dependency. Loses the CLI's physical parent-child structure |
| B. Relay via an OTel Collector | Stand up a Collector contrib that receives the CLI's OTLP/HTTP and re-exports to AppInsights | 1 Collector | Full fidelity, reproduces the CLI parent-child structure. One more infra component |
| C. Post-process the JSONL upload | Let the CLI write JSONL and upload to AppInsights with a post-run batch | Small script | No real-time visibility |

### 1.3 Stance of This Plan

**Option A is adopted.** But rather than "simply discarding the CLI spans", we **semantically consolidate the information they carried onto the Python wrapper spans**, achieving zero information loss as detailed in §3–§5.

---

## 2. Current Implementation (Facts from the Code)

Based on the current code in `src/cayenne_workflow/`.

### 2.1 `telemetry.py` — Export Destinations

```21:49:src/cayenne_workflow/telemetry.py
def setup_telemetry(trace_path: Path) -> TracerProvider:
    """OpenTelemetry TracerProvider を初期化する。

    Python 側スパンを CLI と同じ traces.jsonl に追記する。
    OTLP_ENDPOINT が設定されている場合はトレースサーバーにも送信する。
    """
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(JsonlFileExporter(trace_path)))

    otlp_endpoint = os.getenv("OTLP_ENDPOINT")
    if otlp_endpoint:
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )

            traces_endpoint = otlp_endpoint.rstrip("/") + "/v1/traces"
            provider.add_span_processor(
                SimpleSpanProcessor(OTLPSpanExporter(endpoint=traces_endpoint))
            )
            logger.info("OTLP エクスポーター有効: %s", traces_endpoint)
        except ImportError:
            logger.warning(
                "opentelemetry-exporter-otlp-proto-http が未インストールのため "
                "OTLP エクスポーターを有効化できません"
            )

    trace.set_tracer_provider(provider)
    return provider
```

- ① `JsonlFileExporter` (always on, local `traces.jsonl`)
- ② `OTLPSpanExporter` (only when `OTLP_ENDPOINT` is set, for Langfuse)

### 2.2 `workflow.py` — Span Attributes and Usage Capture

Today `UsageCapture` only takes 4 fields from `ASSISTANT_USAGE`:

```67:82:src/cayenne_workflow/workflow.py
    def _handler(self, event):
        if event.type == SessionEventType.ASSISTANT_USAGE:
            self._data = {
                "input_tokens": event.data.input_tokens,
                "output_tokens": event.data.output_tokens,
                "cache_read_tokens": event.data.cache_read_tokens,
                "model": event.data.model,
            }

    def finish(self) -> dict:
        self._unsubscribe()
        return self._data
```

Child span attributes are Langfuse-centric:

```134:149:src/cayenne_workflow/workflow.py
        with tracer.start_as_current_span(step_name) as span:
            span.set_attribute("langfuse.observation.type", "generation")
            span.set_attribute("gen_ai.request.model", model)
            span.set_attribute("langfuse.observation.input", prompt)

            result = await _send_and_parse(session, prompt, extract_key)

            span.set_attribute(
                "langfuse.observation.output",
                json.dumps(result, ensure_ascii=False),
            )

            usage_data = usage.finish()
            for key, attr_name in _USAGE_ATTR_MAP.items():
                if usage_data.get(key) is not None:
                    span.set_attribute(attr_name, int(usage_data[key]))
```

The parent span is also Langfuse-centric:

```196:220:src/cayenne_workflow/workflow.py
    with tracer.start_as_current_span(f"workflow {input_data['id']}") as span:
        span.set_attribute("langfuse.trace.name", f"workflow {input_data['id']}")
        span.set_attribute(
            "langfuse.trace.input",
            json.dumps(
                {
                    "requirement": input_data["requirement"],
                    "info": input_data["info"],
                    "id": input_data["id"],
                },
                ensure_ascii=False,
            ),
        )

        ctx = trace.get_current_span().get_span_context()
        if ctx.is_valid:
            logger.info("trace_id=%s", format(ctx.trace_id, "032x"))

        result = await _run_workflow_steps(client, input_data)

        span.set_attribute(
            "langfuse.trace.output",
            json.dumps(result, ensure_ascii=False),
        )
        return result
```

---

## 3. Design Matrix for "Zero Information Loss"

Including the 2 items previously considered lost under Option A, all currently traced items are consolidated onto the Python side.

| Currently traced information | Source | How Option A reproduces it (this plan) | Lost? |
|---|---|---|---|
| Parent span name `workflow {id}` | span name | As-is | No |
| Parent span input | `langfuse.trace.input` | Replace with `gen_ai.input.messages` | No |
| Parent span output | `langfuse.trace.output` | Replace with `gen_ai.output.messages` | No |
| Child span names (`要求分析`, etc.) | span name | As-is | No |
| Generation marker | `langfuse.observation.type` | Drop (inferred from `gen_ai.*`) | No (unneeded) |
| Request model | `gen_ai.request.model` | As-is | No |
| Child span input prompt | `langfuse.observation.input` | Replace with `gen_ai.input.messages` | No |
| Child span output JSON | `langfuse.observation.output` | Replace with `gen_ai.output.messages` | No |
| input/output/cache_read tokens | `ASSISTANT_USAGE` | `gen_ai.usage.*` (unchanged) | No |
| **cache_write tokens** | `ASSISTANT_USAGE` | **Newly added** as `gen_ai.usage.cache_write.input_tokens` | No (recovered) |
| **response model** | `ASSISTANT_USAGE.model` | **Newly added** as `gen_ai.response.model` | No (recovered) |
| **cost** | `ASSISTANT_USAGE.cost` | **Newly added** as `github.copilot.cost` | No (recovered) |
| **duration** | `ASSISTANT_USAGE.duration` | **Newly added** as `github.copilot.server_duration` | No (recovered) |
| **api_call_id** | `ASSISTANT_USAGE.api_call_id` | **Newly added** as `github.copilot.api_call_id` | No (recovered) |
| **copilot_usage (billing detail)** | `ASSISTANT_USAGE.copilot_usage` | **Newly added** as `github.copilot.usage_detail` (JSON string) | No (recovered) |
| `gen_ai.conversation.id` | CLI span only | **Newly added** from `session.id` | No (§5.1) |
| **`gen_ai.agent.id`** | CLI span only | Generate a stable agent ID on the Python side (§5.2) | **No (resolved here)** |
| **`github.copilot.turn_count`** | CLI span only | Assign a per-conversation turn number on the Python side (§5.3) | **No (resolved here)** |
| CLI physical parent-child topology (`invoke_agent`→`chat`) | CLI span | Consolidated into a single wrapper span (only physical structure dropped) | Physical structure only (info preserved) |
| Local `traces.jsonl` | `JsonlFileExporter` | Kept as-is | No |
| W3C trace context correlation | Copilot SDK auto-propagation | As-is (same `operation_Id`) | No |

> The only thing not physically preserved is "the topology of the 2-level spans the CLI creates internally". **Every observable value, ID, and turn count carried by those spans is moved to the Python wrapper span, so there is zero loss in terms of information content.**

---

## 4. Delta vs. the Prior Analysis (the "agent.id / turn_count are lost" claim)

The prior coverage analysis treated `gen_ai.agent.id` and `github.copilot.turn_count` as "lost (low business impact)" under Option A. This plan **overrides** that and **generates equivalents on the Python side** for both, on the following technical grounds.

- `gen_ai.agent.id` can be treated as the **agent identifier** shown in Application Insights Agents (Preview) / Agent details. It does not need standard auto-collection; the app just sends a stable ID.
- There is no AppInsights standard field that strictly corresponds to `github.copilot.turn_count`, but if the app puts an **incrementing turn index** into `customDimensions`, the combination of `agent_id + conversation_id + turn_no` is practically equivalent for tracking.
- Reference: <https://learn.microsoft.com/en-us/azure/azure-monitor/app/agents-view>

→ So the stance of this plan is not "lose it" but "**produce a semantically identical value ourselves and attach it**".

---

## 5. Backfill Design for the "Lost" Information

### 5.1 `gen_ai.conversation.id` (conversation ID)

- Source: the `session.id` returned by `client.create_session()`.
- Attached to: each child span as `gen_ai.conversation.id = session.id`.
- Effect: equivalent to the conversation ID the CLI spans carried. Enables per-conversation correlation in AppInsights Agent details / KQL.

### 5.2 `gen_ai.agent.id` (agent ID)

The CLI-side "agent" concept has no direct counterpart on the Python side, but for AppInsights Agent details a "stable ID identifying an agent" is sufficient. In this workflow we treat **each step as a logical agent** and assign a stable ID.

Assignment rule (deterministic and reproducible):

- `gen_ai.agent.id = "cayenne." + {step slug}`
  - e.g. `要求分析` → `cayenne.requirement_analysis`, `プロセス要求分類` → `cayenne.process_classification`, `適合性判定` → `cayenne.conformance_determination`
- The parent span gets `gen_ai.agent.id = "cayenne.workflow"`.

This makes it possible to uniquely follow "which logical agent (step) executed" in Agent details. It is arguably easier to analyze than the opaque agent ID the CLI assigns.

### 5.3 `github.copilot.turn_count` (turn count)

The CLI's turn_count means "which round-trip within the conversation". This workflow is **1 step = 1 session = 1 round-trip**, so naively it is always `1`. But to "lose no information", we attach two more useful turn metrics.

1. `github.copilot.turn_count`: the number of `send_and_wait` invocations within that session (including retries). Counting in the `_send_and_parse` retry loop semantically reproduces the CLI's "round-trip count".
2. `cayenne.workflow.step_index`: the sequential step number within the workflow (1=requirement analysis, 2=process classification, 3=conformance determination). A helper metric to follow conversation-wide turn progression from AppInsights alone.

KQL example:

```kusto
dependencies
| where timestamp > ago(24h)
| extend agent_id = tostring(customDimensions["gen_ai.agent.id"])
| extend conversation_id = tostring(customDimensions["gen_ai.conversation.id"])
| extend turn_count = toint(customDimensions["github.copilot.turn_count"])
| extend step_index = toint(customDimensions["cayenne.workflow.step_index"])
| summarize turns = sum(turn_count), max_step = max(step_index)
    by agent_id, conversation_id
```

---

## 6. Code Changes (Minimal Diff)

### 6.1 `pyproject.toml`

```diff
 dependencies = [
     "github-copilot-sdk[telemetry]>=0.2.0",
     "opentelemetry-sdk>=1.0.0",
-    "opentelemetry-exporter-otlp-proto-http>=1.0.0",
+    "azure-monitor-opentelemetry-exporter>=1.0.0",
     ...
 ]
```

> Add via `uv add azure-monitor-opentelemetry-exporter` and update `uv.lock`.

### 6.2 `.env.example`

```diff
-OTLP_ENDPOINT="https://<your-langfuse-host>/api/public/otel"
-OTEL_EXPORTER_OTLP_HEADERS="Authorization=Basic <base64(public_key:secret_key)>"
+APPLICATIONINSIGHTS_CONNECTION_STRING="InstrumentationKey=<key>;IngestionEndpoint=https://<region>.in.applicationinsights.azure.com/"
+# Only if you want input/output shown in Foundry Portal
+AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true
+OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true
```

### 6.3 `telemetry.py` — Swap the Exporter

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
-            logger.info("OTLP exporter enabled: %s", traces_endpoint)
-        except ImportError:
-            logger.warning("opentelemetry-exporter-otlp-proto-http not installed...")
+    conn_str = os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING")
+    if conn_str:
+        try:
+            from azure.monitor.opentelemetry.exporter import AzureMonitorTraceExporter
+            provider.add_span_processor(
+                BatchSpanProcessor(AzureMonitorTraceExporter(connection_string=conn_str))
+            )
+            logger.info("Application Insights exporter enabled")
+        except ImportError:
+            logger.warning(
+                "azure-monitor-opentelemetry-exporter not installed; "
+                "cannot enable the Application Insights exporter"
+            )

     trace.set_tracer_provider(provider)
     return provider
```

> Because this is Option A, `build_subprocess_telemetry_config()` stays **as-is** (default disabled = CLI spans not sent). No Collector means no change needed here.

### 6.4 `workflow.py` — Extend `UsageCapture`

Recover all unused fields from `ASSISTANT_USAGE`:

```diff
     def _handler(self, event):
         if event.type == SessionEventType.ASSISTANT_USAGE:
             self._data = {
                 "input_tokens": event.data.input_tokens,
                 "output_tokens": event.data.output_tokens,
                 "cache_read_tokens": event.data.cache_read_tokens,
                 "model": event.data.model,
+                "cache_write_tokens": getattr(event.data, "cache_write_tokens", None),
+                "cost": getattr(event.data, "cost", None),
+                "duration": getattr(event.data, "duration", None),
+                "api_call_id": getattr(event.data, "api_call_id", None),
+                "copilot_usage": getattr(event.data, "copilot_usage", None),
             }
```

### 6.5 `workflow.py` — Extend Attribute Maps

Separate integer, float, and string/JSON attributes:

```diff
 _USAGE_ATTR_MAP = {
     "input_tokens": "gen_ai.usage.input_tokens",
     "output_tokens": "gen_ai.usage.output_tokens",
     "cache_read_tokens": "gen_ai.usage.cache_read.input_tokens",
+    "cache_write_tokens": "gen_ai.usage.cache_write.input_tokens",
 }
+# Attributes set as numeric (float-capable) values
+_USAGE_FLOAT_ATTR_MAP = {
+    "cost": "github.copilot.cost",
+    "duration": "github.copilot.server_duration",
+}
+# Attributes set as strings
+_USAGE_STR_ATTR_MAP = {
+    "model": "gen_ai.response.model",
+    "api_call_id": "github.copilot.api_call_id",
+}
```

### 6.6 `workflow.py` — `_run_step` Attributes (gen_ai + backfill)

```diff
+    # step name -> logical agent ID
+    _AGENT_ID_BY_STEP = {
+        "要求分析": "cayenne.requirement_analysis",
+        "プロセス要求分類": "cayenne.process_classification",
+        "適合性判定": "cayenne.conformance_determination",
+    }
+
     with tracer.start_as_current_span(step_name) as span:
-        span.set_attribute("langfuse.observation.type", "generation")
+        span.set_attribute("gen_ai.operation.name", step_name)
+        span.set_attribute("gen_ai.system", "azure.openai")
         span.set_attribute("gen_ai.request.model", model)
-        span.set_attribute("langfuse.observation.input", prompt)
+        span.set_attribute("gen_ai.input.messages", prompt)
+        span.set_attribute("gen_ai.conversation.id", session.id)
+        span.set_attribute("gen_ai.agent.id", _AGENT_ID_BY_STEP.get(step_name, "cayenne.unknown"))
+        if step_index is not None:
+            span.set_attribute("cayenne.workflow.step_index", step_index)

-        result = await _send_and_parse(session, prompt, extract_key)
+        result, turn_count = await _send_and_parse(session, prompt, extract_key)

         span.set_attribute(
-            "langfuse.observation.output",
+            "gen_ai.output.messages",
             json.dumps(result, ensure_ascii=False),
         )
+        span.set_attribute("github.copilot.turn_count", turn_count)

         usage_data = usage.finish()
         for key, attr_name in _USAGE_ATTR_MAP.items():
             if usage_data.get(key) is not None:
                 span.set_attribute(attr_name, int(usage_data[key]))
+        for key, attr_name in _USAGE_FLOAT_ATTR_MAP.items():
+            if usage_data.get(key) is not None:
+                span.set_attribute(attr_name, float(usage_data[key]))
+        for key, attr_name in _USAGE_STR_ATTR_MAP.items():
+            if usage_data.get(key) is not None:
+                span.set_attribute(attr_name, str(usage_data[key]))
+        if usage_data.get("copilot_usage") is not None:
+            span.set_attribute(
+                "github.copilot.usage_detail",
+                json.dumps(usage_data["copilot_usage"], ensure_ascii=False, default=str),
+            )
```

> Change `_send_and_parse` to return `(result, turn_count)`, returning the number of attempts from the retry loop as turn_count (§5.3). Add `step_index: int | None = None` to `_run_step`'s signature and pass 1/2/3 from each call in `_run_workflow_steps`.

### 6.7 `workflow.py` — gen_ai-ify the Parent Span

```diff
     with tracer.start_as_current_span(f"workflow {input_data['id']}") as span:
-        span.set_attribute("langfuse.trace.name", f"workflow {input_data['id']}")
-        span.set_attribute(
-            "langfuse.trace.input",
-            json.dumps({...}, ensure_ascii=False),
-        )
+        span.set_attribute("gen_ai.operation.name", "workflow")
+        span.set_attribute("gen_ai.agent.id", "cayenne.workflow")
+        span.set_attribute(
+            "gen_ai.input.messages",
+            json.dumps({...}, ensure_ascii=False),
+        )
         ...
-        span.set_attribute("langfuse.trace.output", json.dumps(result, ensure_ascii=False))
+        span.set_attribute("gen_ai.output.messages", json.dumps(result, ensure_ascii=False))
```

---

## 7. How It Appears in AppInsights

| OTel concept | AppInsights table / column |
|---|---|
| Parent span (`workflow {id}`) | `requests` table |
| Child spans (`要求分析`, etc.) | `dependencies` table |
| span attributes (`gen_ai.*` / `github.copilot.*` / `cayenne.*`) | `customDimensions` (JSON) |
| trace_id | `operation_Id` |
| parent-child relationship | `operation_ParentId` |

```
requests:
  workflow REQ-001
    └ customDimensions:
        gen_ai.operation.name = "workflow"
        gen_ai.agent.id       = "cayenne.workflow"
        gen_ai.input.messages = "{...}"
        gen_ai.output.messages= "{...}"

dependencies:
  要求分析
    └ operation_ParentId = workflow REQ-001
    └ customDimensions:
        gen_ai.request.model              = "gpt-4.1"
        gen_ai.response.model             = "gpt-4.1-2025-..."
        gen_ai.conversation.id            = "<session.id>"
        gen_ai.agent.id                   = "cayenne.requirement_analysis"
        gen_ai.input.messages             = "<prompt>"
        gen_ai.output.messages            = "<json>"
        gen_ai.usage.input_tokens         = 12345
        gen_ai.usage.output_tokens        = 678
        gen_ai.usage.cache_read.input_tokens  = 100
        gen_ai.usage.cache_write.input_tokens = 50
        github.copilot.cost               = 0.0123
        github.copilot.server_duration    = 842.0
        github.copilot.api_call_id        = "<id>"
        github.copilot.turn_count         = 1
        github.copilot.usage_detail       = "{...}"
        cayenne.workflow.step_index       = 1
  プロセス要求分類 (same shape)
  適合性判定       (same shape)
```

---

## 8. Implementation Steps (Work Order)

1. **Add dependency**: `uv add azure-monitor-opentelemetry-exporter`; remove `opentelemetry-exporter-otlp-proto-http` (§6.1).
2. **Update `.env.example`** (§6.2). Set the connection string in the real `.env`.
3. **Modify `telemetry.py`**: swap Langfuse OTLP → Azure Monitor exporter (`BatchSpanProcessor`) (§6.3).
4. **Modify `workflow.py`**:
   - Extend `UsageCapture` (§6.4)
   - Extend attribute maps (§6.5)
   - Change `_send_and_parse` to return `(result, turn_count)` (§5.3)
   - gen_ai-ify + backfill `_run_step` attributes (§6.6), add `step_index` parameter
   - Pass `step_index=1/2/3` to the 3 calls in `_run_workflow_steps`
   - gen_ai-ify the parent span (§6.7)
5. **Local verification**: process one record and confirm `gen_ai.agent.id` / `github.copilot.turn_count` / all usage attributes appear in `output/{batch}/traces.jsonl`.
6. **AppInsights verification**: after the 2-5 minute ingestion delay, confirm attributes reach `requests` / `dependencies` / `customDimensions` and that the §5.3 KQL runs.
7. **Foundry Portal verification (optional)**: confirm input/output render as Generation.

---

## 9. Coverage Summary (Option A, This Plan)

| Current trace item | Covered? |
|---|---|
| Parent span name / I/O | Yes (`gen_ai.*`) |
| Child span name / model / I/O | Yes (`gen_ai.*`) |
| Tokens (input/output/cache_read) | Yes (unchanged) |
| cache_write / cost / duration / response_model / api_call_id / copilot_usage | Yes (recovered via extended `UsageCapture`) |
| `gen_ai.conversation.id` | Yes (set from `session.id`) |
| `gen_ai.agent.id` | **Yes (logical agent ID generated)** |
| `github.copilot.turn_count` | **Yes (round-trip count assigned)** |
| CLI physical parent-child topology | No (**physical topology only** not preserved; info already consolidated on the Python side) |
| Local `traces.jsonl` | Yes (kept) |
| W3C trace context correlation | Yes (same `operation_Id`) |

> **The only thing not preserved is "the physical structure of the 2-level spans the CLI generates internally"**; all observable information (metrics, IDs, turn counts) is preserved 100%. That is the meaning of "Option A with zero information loss".

---

## 10. Conclusion

- By adding a design that **consolidates CLI span information onto the Python side** to Option A (no Collector), the full set of current trace information — including the `gen_ai.agent.id` and `github.copilot.turn_count` equivalents — can be migrated to Application Insights with **zero loss**.
- No additional infrastructure is required (no Collector). The only dependency change is adding `azure-monitor-opentelemetry-exporter` and removing the `langfuse.*` attributes.
- The only thing lost is "the physical parent-child topology of the CLI's internal spans", which has no business/analytical information value. If full physical structure must be reproduced, Option B (Collector relay) can be considered in the future, but it is out of scope for this plan.

---

## 11. Official Documentation Evidence

| Topic | URL |
|---|---|
| Azure Monitor OpenTelemetry Exporter README | <https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/monitor/azure-monitor-opentelemetry-exporter/README.md> |
| OpenTelemetry span → AppInsights table mapping | <https://learn.microsoft.com/en-us/azure/azure-monitor/app/opentelemetry-add-modify> |
| Application Insights Agents (Preview) / Agent details | <https://learn.microsoft.com/en-us/azure/azure-monitor/app/agents-view> |
| Custom attribute size increase (8KB→64KB) | <https://github.com/Azure/azure-sdk-for-python/pull/44684> |
| Foundry client-side tracing | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-client-side> |
| OTel GenAI Semantic Conventions | <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/> |
| Copilot CLI protocol limitation | <https://github.com/github/copilot-cli/issues/2934> |
