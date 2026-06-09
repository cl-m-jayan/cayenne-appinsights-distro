# Tracing Cayenne with Only GitHub Copilot SDK + OpenTelemetry + Azure Application Insights

- **Status**: Research / Draft
- **Scope**: Telemetry migration study for Cayenne (cayenne-github-workflow)
- **Related documents**: [`adr-telemetry-redesign.md`](./adr-telemetry-redesign.md), [`telemetry.md`](./telemetry.md)

---

## 1. Background

### 1.1 What Cayenne Currently Traces (Verified Against Source)

Reading `src/cayenne_workflow/workflow.py` and `src/cayenne_workflow/telemetry.py`, Cayenne records the following per requirement via OpenTelemetry.

**Parent span (per trace)** — created in `run_workflow()` via `tracer.start_as_current_span(f"workflow {input_data['id']}")`:

| Attribute | Value |
|---|---|
| `langfuse.trace.name` | `workflow {id}` |
| `langfuse.trace.input` | JSON of `{requirement, info, id}` |
| `langfuse.trace.output` | Workflow result JSON |

**Child spans (one per LLM step)** — created in `_run_step()`:

| Attribute | Value |
|---|---|
| `langfuse.observation.type` | `"generation"` |
| `langfuse.observation.input` | Full prompt |
| `langfuse.observation.output` | LLM JSON response |
| `gen_ai.request.model` | `gpt-4.1` / `gpt-5.4` |
| `gen_ai.usage.input_tokens` | Input tokens |
| `gen_ai.usage.output_tokens` | Output tokens |
| `gen_ai.usage.cache_read.input_tokens` | Cache read tokens |

**Copilot CLI spans** — only when `CAYENNE_CLI_FILE_EXPORT=true`:

| Attribute (auto-emitted by CLI) | Value |
|---|---|
| `gen_ai.operation.name` | `invoke_agent` / `chat` |
| `gen_ai.input.messages` | Full request messages (JSON string) |
| `gen_ai.output.messages` | Full response messages (JSON string) |
| `gen_ai.usage.*` | Token usage |
| `gen_ai.conversation.id` | Session ID |
| `github.copilot.cost`, `github.copilot.server_duration` | Cost, server-side duration |

Source: see "A. Copilot Client スパンの属性一覧" in [`adr-telemetry-redesign.md`](./adr-telemetry-redesign.md).

### 1.2 Current Pain Points (per the ADR)

1. Most backends (including Langfuse) **do not natively render** the CLI's `gen_ai.input.messages` / `gen_ai.output.messages` as input/output.
2. As a workaround, Cayenne uses **`langfuse.observation.*` proprietary attributes**.
3. The ADR explicitly states migration to **Application Insights + Foundry Portal once GenAI tracing matures**.

---

## 2. Executive Summary (Feasibility)

**Tracing Cayenne with only "GitHub Copilot SDK + OpenTelemetry + Azure Application Insights" is feasible**, with the following caveats.

| Aspect | Conclusion |
|---|---|
| Python-side spans (parent/wrapper) → Application Insights | **Direct path supported.** One line with `azure-monitor-opentelemetry`. |
| Copilot CLI spans → Application Insights | **No direct path.** The CLI emits OTLP HTTP/**JSON**, while AppInsights' native OTLP ingestion requires HTTP/**Protobuf** with Entra auth. An **OpenTelemetry Collector (contrib) is required as a bridge**. |
| Foundry Portal Traces view | **Supported.** Once Application Insights is linked to a Foundry project, Observability > Traces shows both server- and client-side spans. |
| Capturing prompts and completions | **Supported but requires opt-in:** `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` and `AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true`. |
| `langfuse.observation.*` attributes | **Not needed.** AppInsights stores them as plain `customDimensions` strings, ignored by Foundry Portal's GenAI UI. Switch to standard `gen_ai.*` attributes. |
| Attribute size | A single span attribute is capped at **64 KB** (recently raised from 8 KB). For long prompts use span events or split. |

---

## 3. Required Components and Their Roles

```
┌──────────────────────────────────────────────────────────────┐
│ Cayenne process                                              │
│                                                              │
│  ┌──────────────────────┐      ┌────────────────────────┐    │
│  │ Python side          │      │ Copilot CLI subprocess │    │
│  │ (workflow.py)        │      │ (emits gen_ai.* attrs) │    │
│  │                      │      │                        │    │
│  │ TracerProvider       │      │ Built-in OTLP HTTP/JSON│    │
│  │  ├ wrapper span      │      │ exporter               │    │
│  │  └ gen_ai.* attrs    │      │ (otlp-http or file)    │    │
│  └────────┬─────────────┘      └────────────┬───────────┘    │
│           │ ① Azure Monitor                 │ ② OTLP HTTP/JSON│
│           │ Exporter                        │                │
└───────────┼─────────────────────────────────┼────────────────┘
            │                                 │
            │                                 ▼
            │                  ┌────────────────────────┐
            │                  │ OpenTelemetry Collector │
            │                  │ (contrib)               │
            │                  │  receivers: otlp(http)  │
            │                  │  exporters: azuremonitor│
            │                  └────────────┬────────────┘
            │                                │
            ▼                                ▼
   ┌────────────────────────────────────────────────────┐
   │ Azure Application Insights (Azure Monitor)         │
   │  ├ requests / dependencies / traces tables         │
   │  └ customDimensions (gen_ai.* / etc.)              │
   └──────────────────┬─────────────────────────────────┘
                      │
                      ▼
              Azure AI Foundry Portal
              Observability > Traces
```

### 3.1 GitHub Copilot SDK

Official `TelemetryConfig` options that you pass via `SubprocessConfig.telemetry`:

| Python key | Value | Purpose |
|---|---|---|
| `exporter_type` | `"otlp-http"` or `"file"` | Exporter type |
| `otlp_endpoint` | e.g. `http://localhost:4318` | OTLP HTTP receiver of the Collector |
| `file_path` | Path | JSONL file output (fallback) |
| `source_name` | String | Instrumentation scope name |
| `capture_content` | bool | Capture `gen_ai.input.messages` etc. |

Sources:
- GitHub Copilot SDK OpenTelemetry guide: <https://docs.github.com/en/copilot/how-tos/copilot-sdk/observability/opentelemetry>
- Cross-language TelemetryConfig table: <https://github.com/github/copilot-sdk/blob/main/docs/observability/opentelemetry.md>
- **Important constraint**: CLI only emits OTLP HTTP/`application/json`; `OTEL_EXPORTER_OTLP_PROTOCOL` is ignored — see Issue #2934: <https://github.com/github/copilot-cli/issues/2934>

### 3.2 OpenTelemetry SDK (Python)

Cayenne already depends on `opentelemetry-sdk` and `opentelemetry-exporter-otlp-proto-http`. Add **one** of the following.

**Option A: Azure Monitor OpenTelemetry Distro (recommended quickest path)**

```bash
uv add azure-monitor-opentelemetry
```

- One call to `configure_azure_monitor(connection_string=...)` registers tracing, metrics, and log exporters.
- It overrides the global `TracerProvider`, so Cayenne's `setup_telemetry()` ordering needs adjustment.
- Docs: <https://learn.microsoft.com/en-us/python/api/overview/azure/monitor-opentelemetry-readme?view=azure-python>
- README: <https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/monitor/azure-monitor-opentelemetry/README.md>

**Option B: Azure Monitor OpenTelemetry Exporter (fine-grained control)**

```bash
uv add azure-monitor-opentelemetry-exporter
```

- Add `AzureMonitorTraceExporter(connection_string=...)` to Cayenne's existing `TracerProvider` as another `BatchSpanProcessor`.
- Coexists nicely with the JSONL exporter and any Langfuse OTLP exporter (best fit for Cayenne's current shape).
- README: <https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/monitor/azure-monitor-opentelemetry-exporter/README.md>

### 3.3 OpenTelemetry Collector (required to forward CLI spans)

Because Copilot CLI only speaks OTLP HTTP/JSON and AppInsights' native OTLP ingestion requires Protobuf + Entra auth, run a Collector (contrib) with the `azuremonitor` exporter as a bridge.

```yaml
# minimal otel-collector.yaml
receivers:
  otlp:
    protocols:
      http:
        endpoint: 0.0.0.0:4318  # for Copilot CLI

exporters:
  azuremonitor:
    connection_string: "InstrumentationKey=...;IngestionEndpoint=https://..."

service:
  pipelines:
    traces:
      receivers: [otlp]
      exporters: [azuremonitor]
```

References:
- Microsoft's reference architecture for AI coding agents (Copilot/Claude/OpenClaw) uses exactly this pattern: <https://learn.microsoft.com/en-us/azure/managed-grafana/grafana-opentelemetry-app-insights>
- Native OTLP ingestion (alternative): <https://learn.microsoft.com/en-us/azure/azure-monitor/containers/opentelemetry-protocol-ingestion>

### 3.4 Application Insights / Foundry Portal

| Setup | Requirement |
|---|---|
| Application Insights resource | Created in Azure Portal; copy connection string |
| Foundry project link | Connect Application Insights from Foundry's Observability > Tracing |
| Roles | Ingest: Contributor or higher on AppInsights. View: Log Analytics Reader on the linked workspace |
| Trace appearance latency | 2–5 minutes |

Source: <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-setup>

---

## 4. Step-by-Step Migration Procedure for Cayenne

### Step 1: Add the dependency

`pyproject.toml`:

```toml
dependencies = [
    # existing
    "github-copilot-sdk[telemetry]>=0.2.0",
    "opentelemetry-sdk>=1.0.0",
    "opentelemetry-exporter-otlp-proto-http>=1.0.0",
    # new (Option B recommended)
    "azure-monitor-opentelemetry-exporter>=1.0.0",
]
```

### Step 2: Add connection string to `.env`

```dotenv
APPLICATIONINSIGHTS_CONNECTION_STRING=InstrumentationKey=<key>;IngestionEndpoint=https://<region>.in.applicationinsights.azure.com/
AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true
OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true
```

> The connection string is auto-loaded from the `APPLICATIONINSIGHTS_CONNECTION_STRING` environment variable (per the official azure-monitor-opentelemetry README).

### Step 3: Update `src/cayenne_workflow/telemetry.py`

Today `setup_telemetry(trace_path)` registers a `JsonlFileExporter` and an optional OTLP HTTP exporter via `SimpleSpanProcessor`. Add the AppInsights exporter (pseudocode):

```python
def setup_telemetry(trace_path: Path) -> TracerProvider:
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(JsonlFileExporter(trace_path)))

    conn_str = os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING")
    if conn_str:
        from azure.monitor.opentelemetry.exporter import AzureMonitorTraceExporter
        provider.add_span_processor(
            BatchSpanProcessor(AzureMonitorTraceExporter(connection_string=conn_str))
        )

    trace.set_tracer_provider(provider)
    return provider
```

> Use **`BatchSpanProcessor`** for AppInsights to avoid blocking the request loop on every span. Keep the JSONL exporter on `SimpleSpanProcessor` for fail-safe local logging.

### Step 4: Switch attributes in `workflow.py` to Foundry-friendly conventions

Per the ADR, `langfuse.observation.*` attributes are not specially treated by AppInsights/Foundry Portal — they end up as opaque `customDimensions` strings. To get the Foundry GenAI Generation UI, switch to the **OTel GenAI Semantic Conventions** standard attributes.

| Today (Langfuse) | Recommended (AppInsights / Foundry) |
|---|---|
| `langfuse.trace.name` | `gen_ai.operation.name` (e.g., `workflow`) |
| `langfuse.trace.input` | span event `gen_ai.input.messages` or attribute |
| `langfuse.trace.output` | span event `gen_ai.output.messages` |
| `langfuse.observation.type=generation` | Span name `{operation} {model}` (e.g., `chat gpt-4.1`) |
| `langfuse.observation.input` | `gen_ai.input.messages` (requires `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`) |
| `langfuse.observation.output` | `gen_ai.output.messages` |
| `gen_ai.request.model` | Reuse as-is |
| `gen_ai.usage.*` | Reuse as-is |

Specs:
- GenAI spans: <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/>
- Capturing inputs/outputs is opt-in: see "Capturing instructions, inputs, and outputs" on the same page
- Foundry portal display conditions: <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-client-side>

> **Size considerations for `gen_ai.input.messages`**: AppInsights enforces a 64 KB cap per attribute (raised from 8 KB). For long prompts, use span events or store only a summary in attributes. Reference PR: <https://github.com/Azure/azure-sdk-for-python/pull/44684>

### Step 5 (optional): Forward Copilot CLI spans too

The CLI's `invoke_agent` / `chat` spans contain very rich data (full messages, cost, server-side duration). To send them to AppInsights:

**Method A: OpenTelemetry Collector bridge**

1. Run the Collector contrib locally (YAML above).
2. Modify `build_subprocess_telemetry_config()` to set `exporter_type="otlp-http"`, `otlp_endpoint="http://localhost:4318"`.
3. Introduce a new opt-in flag like `CAYENNE_CLI_OTLP_EXPORT` (replacing `CAYENNE_CLI_FILE_EXPORT`).

**Method B: Keep JSONL (status quo)**

- Continue with `CAYENNE_CLI_FILE_EXPORT=true` and post-process `traces.jsonl`.
- More flexible for batch jobs, but no real-time visibility.

### Step 6: Verify in the Foundry Portal

1. Link Application Insights from your Foundry project (Observability > Tracing → set the connection string).
2. Run `uv run python main.py`.
3. After 2–5 minutes, open **Observability > Traces** in the Foundry portal and confirm `workflow {id}` traces appear.
4. Click into an LLM step and verify `gen_ai.input.messages` / `gen_ai.output.messages` are rendered as input/output (provided content recording is enabled).

---

## 5. Official Documentation Evidence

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

---

## 6. Risks and Caveats

1. **Replacing `langfuse.*` attributes** matches the rejected option in ADR §2 (migration to `gen_ai.input.messages`). Foundry Portal *does* render those attributes, but Langfuse does not, so this approach assumes **you no longer ship traces to Langfuse in parallel**.
2. **Foundry Portal GenAI tracing is in Preview** (gated by `AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true`). Confirm GA / SLA status before production rollout.
3. **PII risk of content recording**: `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` ships full prompts to AppInsights. For production, consider redaction or sampling — consistent with the existing security guidance in `README.md`.
4. **`SimpleSpanProcessor` → `BatchSpanProcessor`**: Today the JSONL exporter uses Simple. Sending to AppInsights synchronously would hurt latency, so it must be batched. Keep JSONL on Simple for fail-safe local logging and use Batch only for the AppInsights pipeline.
