# Project Overview: cayenne-github-workflow

## 1. What This Project Does

**`cayenne-github-workflow`** is a **batch requirement-analysis workflow** for the development of an automotive electric compressor (codename "Cayenne").

- **Input**: An RSP-style Excel file (a customer requirement specification with `ID / Item Type / Requirement` in columns A–C).
- **Processing**: Each `Requirement` row is analyzed by an LLM through a 5-step pipeline and cross-checked against an internal knowledge base.
- **Output**: An Excel file produced by writing the analysis results into the evaluation-sheet template (`評価シート_雛形.xlsx`).

In short, this tool **reads a customer's requirement spreadsheet row-by-row, has the AI compare each requirement against in-house specifications, design documents, and process documents, and automatically classifies the result as one of: satisfied / conflict / not_relevant / external_reference / undeterminable.** It is a re-implementation of the original Dify workflow (`STL_small_要求分析ワークフロー_V2`) on top of the GitHub Copilot SDK with Azure OpenAI BYOK.

---

## 2. Tech Stack

### Language & Runtime
- **Python 3.11+** (declared in `.python-version` and `pyproject.toml: requires-python = ">=3.11"`).
- **uv** (dependency resolution and task runner; `uv.lock` is committed).
- Build backend: **hatchling**.

### Key Libraries (`pyproject.toml`)

| Category | Library | Purpose |
|---|---|---|
| LLM invocation | `github-copilot-sdk[telemetry]>=0.2.0` | Spawns the Copilot CLI as a subprocess for LLM inference |
| LLM backend | **Azure OpenAI (BYOK, mandatory)** | Calls `gpt-4.1` / `gpt-5.4` through the Copilot SDK |
| Knowledge search | `azure-search-documents` | Hybrid search on Azure AI Search (BM25 + vector) |
| Observability | `opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http` | Sends traces to Langfuse / OTLP endpoints |
| Data processing | `pandas`, `openpyxl` | Excel I/O |
| Config & typing | `pyyaml`, `python-dotenv`, `pydantic>=2` | Configuration files and environment variables |

### External Services
- **GitHub Copilot CLI** — `copilot` must be on `PATH`; Business / Enterprise plans only.
- **Azure OpenAI** — BYOK via `AZURE_OPENAI_ENDPOINT` and `AZURE_OPENAI_API_KEY`.
- **Azure AI Search** — knowledge search; falls back to dummy data when not configured.
- **Langfuse** — optional, traces are pushed via OTLP HTTP.

### Security Policy
- To prevent external data leakage, **the Copilot Individual plan is forbidden.**
- BYOK (Azure OpenAI) is **validated at startup**; if the variables are missing, the program raises `ValueError` and aborts (`workflow.py: validate_byok_configuration`).

---

## 3. Directory Layout

```
cayenne-github-workflow-main/
├── main.py                        # Entry point
├── config.yaml                    # Input/output paths, column mapping
├── 評価シート_雛形.xlsx            # Output Excel template (evaluation sheet)
├── sample_input.json              # Single-shot sample input
├── pyproject.toml / uv.lock       # Dependency declarations
├── docs/
│   ├── telemetry.md               # OTel/Langfuse design notes
│   └── adr-telemetry-redesign.md  # ADR for trace redesign
└── src/cayenne_workflow/
    ├── workflow.py                # Core 5-step pipeline
    ├── config_loader.py           # YAML → Config dataclass
    ├── requirements_processor.py  # Excel reader + chapter annotation
    ├── excel_writer.py            # Writes results to the evaluation sheet
    ├── run_artifacts.py           # Prepares per-run output directory
    ├── telemetry.py               # OpenTelemetry setup
    ├── prompts/
    │   ├── requirement_analyzer.py   # Step 1: requirement decomposition (ISO/IEC/IEEE 29148)
    │   ├── process_classifier.py     # Step 2: process-requirement classification (True/False)
    │   └── determiner.py             # Step 5: conformance judgment
    ├── knowledge/
    │   ├── search.py              # Hybrid search on Azure AI Search
    │   └── dummy_data.py          # Fallback data when env vars are missing
    └── utils/
        ├── parser.py              # Extracts ```json ... ``` blocks
        ├── merger.py              # Merges and caps search results
        └── jsonl_exporter.py      # CLI-compatible OTel JSONL exporter
```

---

## 4. Core Workflow Logic

### Batch Execution Flow (`main.py`)

1. Load `.env` → enforce BYOK → load `config.yaml`.
2. Create `output/{timestamp}_{stem}/` and copy the evaluation-sheet template into it.
3. Initialize the OTel `TracerProvider` (always writes a local `traces.jsonl`; optionally pushes to OTLP).
4. Read the Excel file and keep only rows where `Item Type == "Requirement"`.
5. Start `CopilotClient` (a subprocess wrapper around the Copilot CLI).
6. Call `run_workflow()` once per requirement and accumulate the results.
7. After all requirements are processed, write everything to the evaluation sheet via `write_results_to_excel()`.

### 5-Step Pipeline (`workflow.py`)

```mermaid
flowchart LR
  A[Step 1: Requirement Analysis<br/>gpt-4.1] --> B[Step 2: Process Classification<br/>gpt-4.1]
  B --> C[Step 3: Knowledge Search<br/>Azure AI Search]
  C --> D[Step 4: Result Merging]
  D --> E[Step 5: Determination<br/>gpt-5.4 reasoning=high]
```

| Step | Role | Model / Implementation |
|---|---|---|
| 1 | Decompose the requirement (per ISO/IEC/IEEE 29148) into `summary / modal / subject / action / object / condition / threshold / external_ref / domain / req_pattern / negation` | `gpt-4.1`, `prompts/requirement_analyzer.py` |
| 2 | Binary classification: process requirement or not (True/False) | `gpt-4.1`, `prompts/process_classifier.py` |
| 3 | Use each `summary` as a semantic_query and search per category (spec=5, design=3, process=3 hits) | `knowledge/search.py` (Azure AI Search, BM25 + `VectorizableTextQuery`) |
| 4 | Merge spec/design/process results via `merge_search_results` (max 14 items per category) | `utils/merger.py` |
| 5 | Compare the requirement against the assembled context and emit one of `satisfied / conflict / not_relevant / external_reference / undeterminable` | `gpt-5.4` with `reasoning_effort="high"`, `prompts/determiner.py` |

The determination prompt (`determiner.py`) branches on whether the requirement is a process requirement. For process requirements, **Reject-guideline checking** (refuse Automotive-SPICE assessment, refuse disclosure of detailed designs / source code, refuse blanket compliance with ISO 21434) is evaluated first, with the highest priority.

### Chapter Annotation of Excel Input (`requirements_processor.py`)

The reader handles three Item Types — `Heading`, `Information`, `Requirement` — and parses the heading hierarchy with the regex `HEADING_ID_PATTERN = ^\d+(\.\d+)*$`. Each `Requirement` row is then annotated with a `header_info` field (a concatenation of ancestor titles and their `Information` lines). This text is later passed to the LLM prompts as "background information."

### Tracing (`telemetry.py` + `utils/jsonl_exporter.py`)

- Parent span `workflow {id}` carries `langfuse.trace.input` / `langfuse.trace.output`.
- Child spans (one per LLM step) carry `langfuse.observation.type=generation`, `gen_ai.request.model`, and `gen_ai.usage.*`.
- A CLI-compatible `traces.jsonl` is always written locally; if `OTLP_ENDPOINT` is set, spans are also pushed via OTLP HTTP to e.g. Langfuse.
- The full design rationale lives in `docs/adr-telemetry-redesign.md`.

---

## 5. Output Format

The result is written to `output/{YYYYMMDDHHmm}_{input_stem}/{YYYYMMDDHHmm}_{input_stem}.xlsx`. Column numbers are configured by `column_mapping` in `config.yaml`.

| Key | Description |
|---|---|
| `id` | Requirement ID |
| `requirement` | Original requirement text |
| `info` | Chapter / context information |
| `translation` | Concatenation of every `summary` produced in Step 1 (a pseudo Japanese translation) |
| `process_requirement` | `True` / `False` |
| `determination` | `satisfied` / `conflict` / `not_relevant` / `external_reference` / `undeterminable` |
| `reference` | Source of evidence for the determination |
| `justification` | Rationale for the determination (2–3 sentences) |

A `traces.jsonl` file is also written into the same directory.

---

## 6. How to Run

### Setup
```bash
cd cayenne-github-workflow-main
uv sync
```

### Create `.env`
```bash
cp .env.example .env
```

Required (or strongly recommended) variables:
- `AZURE_SEARCH_SERVICE_ENDPOINT`, `AZURE_SEARCH_API_KEY`, `INDEX_NAME` — knowledge search.
- `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY` — BYOK; the program refuses to start if these are missing.
- Optional: `OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS` — push traces to Langfuse.

### Place the Input
- Drop the target Excel file into the `input/` folder (three columns: A=ID, B=Item Type, C=Requirement).
- Update `input_doc` in `config.yaml` to the file name.

### Run
```bash
uv run python main.py
# Or run with a different config file
uv run python main.py --config other_config.yaml
```

### Prerequisites
- GitHub Copilot CLI is installed and the `copilot` command is on `PATH`.
- **Copilot Business / Enterprise plan** (Individual is forbidden).
- Python 3.11+.

---

## 7. Design Highlights

1. **LLM calls go through the Copilot SDK.** `CopilotClient` launches the Copilot CLI as a subprocess, and `session.send_and_wait(prompt)` is used for synchronous request/response. `UsageCapture` subscribes to `ASSISTANT_USAGE` events to record token usage on the OTel span (`workflow.py:61-82`).
2. **BYOK is mandatory.** `_get_byok_provider()` checks `AZURE_OPENAI_*` on every call and raises if missing. This is an interim safeguard to keep customer requirements and internal knowledge from being sent to external Copilot servers.
3. **Retries on JSON parse failures.** `_send_and_parse()` retries up to 2 times and falls back to default values if all attempts fail (`workflow.py:85-108`).
4. **Dummy fallback when Azure AI Search isn't configured.** If `knowledge/search.py: _get_env()` returns `None`, the static dataset in `dummy_data.py` is used instead, which makes local development possible without provisioning Azure AI Search.
5. **Langfuse-compatible OTel attributes.** As documented in the ADR (`docs/adr-telemetry-redesign.md`), the `gen_ai.input.messages` attribute emitted by the Copilot SDK is not surfaced as input/output in Langfuse. The pipeline therefore writes `langfuse.observation.input` / `langfuse.observation.output` explicitly so each LLM step is recognized as a `GENERATION` observation.

---

## 8. Reference Files

- Entry point: `main.py`
- Pipeline: `src/cayenne_workflow/workflow.py`
- Config loading: `src/cayenne_workflow/config_loader.py`
- Input preprocessing: `src/cayenne_workflow/requirements_processor.py`
- Output: `src/cayenne_workflow/excel_writer.py`
- Knowledge search: `src/cayenne_workflow/knowledge/search.py`
- Prompts: `src/cayenne_workflow/prompts/` (three files)
- Telemetry details: `docs/telemetry.md`, `docs/adr-telemetry-redesign.md`
