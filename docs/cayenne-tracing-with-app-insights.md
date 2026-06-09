# Cayenne を GitHub Copilot SDK + OpenTelemetry + Azure Application Insights のみでトレースする方法

- **ステータス**: Research / Draft
- **対象**: Cayenne (cayenne-github-workflow) のテレメトリ移行検討
- **関連ドキュメント**: [`adr-telemetry-redesign.md`](./adr-telemetry-redesign.md), [`telemetry.md`](./telemetry.md)

---

## 1. 調査の前提

### 1.1 現状 Cayenne がトレースしている情報（コードに基づく確認）

`src/cayenne_workflow/workflow.py` と `src/cayenne_workflow/telemetry.py` を読むと、Cayenne は要求 1 件あたり以下を OpenTelemetry で記録しています。

**親スパン（trace 単位）** — `run_workflow()` が `tracer.start_as_current_span(f"workflow {input_data['id']}")` で生成

| 属性 | 値 |
|---|---|
| `langfuse.trace.name` | `workflow {id}` |
| `langfuse.trace.input` | `{requirement, info, id}` の JSON |
| `langfuse.trace.output` | ワークフロー結果 JSON |

**子スパン（LLM ステップ）** — `_run_step()` が各 LLM ステップごとに生成

| 属性 | 値 |
|---|---|
| `langfuse.observation.type` | `"generation"` |
| `langfuse.observation.input` | プロンプト全文 |
| `langfuse.observation.output` | LLM 応答 JSON |
| `gen_ai.request.model` | `gpt-4.1` / `gpt-5.4` |
| `gen_ai.usage.input_tokens` | 入力トークン |
| `gen_ai.usage.output_tokens` | 出力トークン |
| `gen_ai.usage.cache_read.input_tokens` | キャッシュ読み取り |

**Copilot CLI 側スパン** — `CAYENNE_CLI_FILE_EXPORT=true` のときのみ有効

| 属性（CLI が自動付与） | 値 |
|---|---|
| `gen_ai.operation.name` | `invoke_agent` / `chat` |
| `gen_ai.input.messages` | 入力メッセージ全文（JSON 文字列） |
| `gen_ai.output.messages` | 出力メッセージ全文（JSON 文字列） |
| `gen_ai.usage.*` | トークン使用量 |
| `gen_ai.conversation.id` | セッション ID |
| `github.copilot.cost`, `github.copilot.server_duration` | コスト・処理時間 |

→ 出典: [`adr-telemetry-redesign.md`](./adr-telemetry-redesign.md) の「A. Copilot Client スパンの属性一覧」。

### 1.2 現状の課題（ADR より）

1. CLI が出す `gen_ai.input.messages` / `gen_ai.output.messages` を **ネイティブで Input/Output として描画するバックエンドが少ない**（Langfuse でも未マッピング）
2. そのため Cayenne は妥協として **`langfuse.observation.*` 独自属性**を使っている
3. ADR 自体が「Azure Application Insights + Foundry Portal の GenAI トレース機能が成熟した時点で移行を検討する」と明記している

---

## 2. 結論サマリー（実現可否）

**「GitHub Copilot SDK + OpenTelemetry + Azure Application Insights のみ」での Cayenne トレースは実現可能です。** ただし以下の制約があります。

| 観点 | 結論 |
|---|---|
| Python 側スパン（親・wrapper）→ Application Insights | **直送可**。`azure-monitor-opentelemetry` Distro を使えば 1 行で接続できる |
| Copilot CLI 側スパン → Application Insights | **直送不可**。CLI は OTLP HTTP/**JSON** しか出さず、AppInsights ネイティブ OTLP 取り込みは HTTP/**Protobuf** + Entra 認証が必須。**OpenTelemetry Collector (contrib) を中継**する必要あり |
| Foundry Portal の Traces ビューでの可視化 | **可能**。Application Insights を Foundry プロジェクトにリンクするとサーバーサイド／クライアントサイドのトレースが Observability > Traces で閲覧できる |
| プロンプト・補完テキストの保存 | **可能だが要 opt-in**。`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` と `AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true` が必要 |
| `langfuse.observation.*` 属性 | **不要**。Application Insights 側では `customDimensions` に展開されるだけで Foundry Portal の専用 UI では使われない。代わりに `gen_ai.*` 標準属性に寄せる |
| 属性サイズ | プロンプト全文を span attribute に入れる場合は **64 KB 上限**（旧 8 KB から最近拡張）に注意。超過分は span event に逃がすか分割する |

---

## 3. 必要なコンポーネントと役割

```
┌──────────────────────────────────────────────────────────────┐
│ Cayenne プロセス                                              │
│                                                              │
│  ┌──────────────────────┐      ┌────────────────────────┐    │
│  │ Python 側            │      │ Copilot CLI サブプロセス │    │
│  │ (workflow.py)        │      │ (gen_ai.* 属性を出す)   │    │
│  │                      │      │                        │    │
│  │ TracerProvider       │      │ CLI 内蔵 OTLP HTTP/JSON│    │
│  │  ├ wrapper span      │      │ exporter               │    │
│  │  └ gen_ai.* attrs    │      │ (otlp-http or file)    │    │
│  └────────┬─────────────┘      └────────────┬───────────┘    │
│           │ ①Azure Monitor                  │ ②OTLP HTTP/JSON │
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
   │  └ customDimensions (gen_ai.* / langfuse.* etc.)   │
   └──────────────────┬─────────────────────────────────┘
                      │
                      ▼
              Azure AI Foundry Portal
              Observability > Traces
```

### 3.1 GitHub Copilot SDK 側

`SubprocessConfig.telemetry` に渡せる `TelemetryConfig` のオプション（公式仕様）:

| Python キー | 値 | 用途 |
|---|---|---|
| `exporter_type` | `"otlp-http"` または `"file"` | エクスポーター種別 |
| `otlp_endpoint` | 例 `http://localhost:4318` | Collector の OTLP HTTP 受信ポート |
| `file_path` | パス | JSONL ファイル出力（fallback） |
| `source_name` | 文字列 | instrumentation scope 名 |
| `capture_content` | bool | `gen_ai.input.messages` 等のメッセージ内容キャプチャ |

公式ドキュメント:
- GitHub Copilot SDK の OpenTelemetry 実装: <https://docs.github.com/en/copilot/how-tos/copilot-sdk/observability/opentelemetry>
- TelemetryConfig オプション一覧（言語横断）: <https://github.com/github/copilot-sdk/blob/main/docs/observability/opentelemetry.md>
- **重要な制約**: CLI は OTLP HTTP/`application/json` のみ。`OTEL_EXPORTER_OTLP_PROTOCOL` は無視される（Issue #2934: <https://github.com/github/copilot-cli/issues/2934>）

### 3.2 OpenTelemetry SDK 側（Python）

Cayenne は既に `opentelemetry-sdk` と `opentelemetry-exporter-otlp-proto-http` を使用しています。Application Insights 連携には次のいずれかを **追加** で導入します。

**選択肢 A: Azure Monitor OpenTelemetry Distro（推奨・最短経路）**

```bash
uv add azure-monitor-opentelemetry
```

- 1 行 `configure_azure_monitor(connection_string=...)` でトレース・メトリクス・ログのエクスポーターを一括登録
- 既存の `TracerProvider` を上書きするため、Cayenne の `setup_telemetry()` の処理順を調整する必要あり
- 公式: <https://learn.microsoft.com/en-us/python/api/overview/azure/monitor-opentelemetry-readme?view=azure-python>
- README: <https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/monitor/azure-monitor-opentelemetry/README.md>

**選択肢 B: Azure Monitor OpenTelemetry Exporter（細かく制御したい場合）**

```bash
uv add azure-monitor-opentelemetry-exporter
```

- `AzureMonitorTraceExporter(connection_string=...)` を Cayenne の `BatchSpanProcessor` に追加するだけ
- 既存の JSONL ファイル exporter や Langfuse OTLP exporter とサイドバイサイドで共存可能（Cayenne の現行構造との親和性が最も高い）
- README: <https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/monitor/azure-monitor-opentelemetry-exporter/README.md>

### 3.3 OpenTelemetry Collector 側（CLI スパンを送るなら必須）

Copilot CLI は OTLP HTTP/JSON しか出さず、Application Insights のネイティブ OTLP 取り込みは Protobuf + Entra 認証必須なので、Collector contrib の `azuremonitor` exporter を中継させます。

```yaml
# otel-collector.yaml の最小例
receivers:
  otlp:
    protocols:
      http:
        endpoint: 0.0.0.0:4318  # Copilot CLI 用

exporters:
  azuremonitor:
    connection_string: "InstrumentationKey=...;IngestionEndpoint=https://..."

service:
  pipelines:
    traces:
      receivers: [otlp]
      exporters: [azuremonitor]
```

公式ガイド:
- Microsoft Foundry の AI コーディングエージェント（Copilot/Claude/OpenClaw）の標準パターンとして同じ構成が示されている: <https://learn.microsoft.com/en-us/azure/managed-grafana/grafana-opentelemetry-app-insights>
- Native OTLP 取り込みの代替: <https://learn.microsoft.com/en-us/azure/azure-monitor/containers/opentelemetry-protocol-ingestion>

### 3.4 Application Insights / Foundry Portal 側

| 設定 | 必要なもの |
|---|---|
| Application Insights リソースの作成 | Azure Portal で作成 → 接続文字列を取得 |
| Foundry プロジェクトとのリンク | Foundry プロジェクトに Application Insights を接続（Observability > Tracing） |
| ロール | 取り込み: Application Insights への Contributor 以上、参照: Log Analytics Reader（同じ Workspace） |
| 表示までの遅延 | 通常 2〜5 分 |

公式: <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-setup>

---

## 4. 手順（Cayenne を改修する具体ステップ）

### Step 1: 依存関係を追加

`pyproject.toml`:

```toml
dependencies = [
    # 既存
    "github-copilot-sdk[telemetry]>=0.2.0",
    "opentelemetry-sdk>=1.0.0",
    "opentelemetry-exporter-otlp-proto-http>=1.0.0",
    # 追加（選択肢 B 推奨）
    "azure-monitor-opentelemetry-exporter>=1.0.0",
]
```

### Step 2: `.env` に接続文字列を追加

```dotenv
APPLICATIONINSIGHTS_CONNECTION_STRING=InstrumentationKey=<key>;IngestionEndpoint=https://<region>.in.applicationinsights.azure.com/
AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true
OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true
```

> 接続文字列は環境変数 `APPLICATIONINSIGHTS_CONNECTION_STRING` から自動的に読み込まれます（公式: azure-monitor-opentelemetry README）。

### Step 3: `src/cayenne_workflow/telemetry.py` の改修

現状の `setup_telemetry(trace_path)` は `JsonlFileExporter` と任意の OTLP HTTP exporter を `SimpleSpanProcessor` で登録しています。次のように Application Insights exporter を追加します（疑似コード）。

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

> Azure Monitor exporter は **`BatchSpanProcessor` を推奨**（高頻度送信時のスループット改善）。`SimpleSpanProcessor` のままだと AppInsights 送信のレイテンシが各ステップに乗ります。

### Step 4: `workflow.py` の属性を Foundry Portal 互換に切り替え

ADR にあるとおり、`langfuse.observation.*` は Application Insights / Foundry Portal では特別扱いされず、`customDimensions` の文字列として表示されるだけです。Foundry Portal の GenAI 専用ビューで Generation として認識させるには、OTel **GenAI Semantic Conventions の標準属性**に揃えます。

| 現状（Langfuse 向け） | 推奨（AppInsights / Foundry 向け） |
|---|---|
| `langfuse.trace.name` | `gen_ai.operation.name`（例: `workflow`） |
| `langfuse.trace.input` | span event `gen_ai.input.messages` または attribute |
| `langfuse.trace.output` | span event `gen_ai.output.messages` |
| `langfuse.observation.type=generation` | span 名を `{operation} {model}` にする（例: `chat gpt-4.1`） |
| `langfuse.observation.input` | `gen_ai.input.messages`（要 `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`）|
| `langfuse.observation.output` | `gen_ai.output.messages` |
| `gen_ai.request.model` | そのまま使用可能 |
| `gen_ai.usage.*` | そのまま使用可能 |

公式仕様:
- GenAI spans: <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/>
- Capture content の opt-in: 同上「Capturing instructions, inputs, and outputs」
- Foundry portal でメッセージ内容を表示する条件: <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-client-side>

> **`gen_ai.input.messages` のサイズ問題**: プロンプトが大きい場合は span attribute の 64 KB 上限（旧 8 KB から拡張）に注意。長文は span event に逃がすか、要約のみ attribute に置く方法を検討してください（PR #44684: <https://github.com/Azure/azure-sdk-for-python/pull/44684> ）。

### Step 5（任意）: Copilot CLI のスパンも収集する

CLI が出す `invoke_agent` / `chat` スパンには非常に詳細な情報（messages、コスト、サーバー処理時間）が含まれます。これも AppInsights に流すなら次のいずれか。

**方式 A: OpenTelemetry Collector を中継**

1. ローカルで Collector contrib を起動（前述 YAML）
2. `build_subprocess_telemetry_config()` を変更し `exporter_type="otlp-http"`, `otlp_endpoint="http://localhost:4318"` を渡す
3. `CAYENNE_CLI_FILE_EXPORT` ではなく `CAYENNE_CLI_OTLP_EXPORT` のような新フラグでオプトイン制御

**方式 B: 引き続き JSONL 経由（現状維持）**

- `CAYENNE_CLI_FILE_EXPORT=true` で `traces.jsonl` に書き出し、後処理でアップロード
- バッチ処理の柔軟性は高いが、リアルタイム性なし

### Step 6: Foundry Portal で確認

1. Application Insights を Foundry プロジェクトにリンク（Observability > Tracing で接続文字列を設定）
2. `uv run python main.py` を実行
3. 2〜5 分後に Foundry portal の **Observability > Traces** で `workflow {id}` トレースが表示されることを確認
4. 各 LLM ステップの span をクリックすると、`gen_ai.input.messages` / `gen_ai.output.messages` が input/output として描画される（コンテンツ録画が有効な場合）

---

## 5. 公式ドキュメントエビデンス一覧

| トピック | URL | 引用ポイント |
|---|---|---|
| GitHub Copilot SDK Telemetry 仕様 | <https://docs.github.com/en/copilot/how-tos/copilot-sdk/observability/opentelemetry> | `TelemetryConfig` の全オプション、`exporter_type` と `otlp_endpoint` の Python キー名 |
| Copilot SDK OTel 言語横断仕様 | <https://github.com/github/copilot-sdk/blob/main/docs/observability/opentelemetry.md> | Python では `pip install copilot-sdk[telemetry]` |
| Copilot CLI のプロトコル制限 | <https://github.com/github/copilot-cli/issues/2934> | 「only exports OTLP over HTTP as `application/json`」「`OTEL_EXPORTER_OTLP_PROTOCOL` env var is silently ignored」 |
| Azure Monitor OpenTelemetry Distro (Python) | <https://learn.microsoft.com/en-us/python/api/overview/azure/monitor-opentelemetry-readme?view=azure-python> | `configure_azure_monitor(connection_string=...)`、env var `APPLICATIONINSIGHTS_CONNECTION_STRING` で自動取得 |
| Azure Monitor OpenTelemetry Exporter README | <https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/monitor/azure-monitor-opentelemetry-exporter/README.md> | `AzureMonitorTraceExporter`、`ApplicationInsightsSampler` |
| Application Insights カスタム属性 | <https://learn.microsoft.com/en-us/azure/azure-monitor/app/opentelemetry-add-modify> | span attribute は `customDimensions` に格納される |
| カスタム属性サイズ拡張 (8KB→64KB) | <https://github.com/Azure/azure-sdk-for-python/pull/44684> | 「Increase size of custom properties for Span/LogRecords to 64kb」 |
| Foundry クライアントサイドトレース | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-client-side> | `AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true`、`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` |
| Foundry トレース開始ガイド | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-setup> | Application Insights リンク方法、表示遅延 2〜5 分、Log Analytics Reader ロール |
| OTel GenAI Semantic Conventions | <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/> | `{gen_ai.operation.name} {gen_ai.request.model}` のスパン命名、Capturing inputs/outputs はデフォルト OFF |
| Azure AI Inference 拡張 | <https://opentelemetry.io/docs/specs/semconv/gen-ai/azure-ai-inference/> | `gen_ai.provider.name = "azure.ai.inference"` |
| Application Insights ネイティブ OTLP 取り込み | <https://learn.microsoft.com/en-us/azure/azure-monitor/containers/opentelemetry-protocol-ingestion> | OTel Collector contrib + `otlphttp/azuremonitor` exporter + `azureauth` |
| Grafana から AI コーディングエージェントを監視 | <https://learn.microsoft.com/en-us/azure/managed-grafana/grafana-opentelemetry-app-insights> | Copilot/Claude/OpenClaw → Collector → AppInsights の参考アーキテクチャ |

---

## 6. 想定される懸念点

1. **`langfuse.*` 属性の置き換え**は ADR の論点 2 で「却下した選択肢」として議論されている `gen_ai.input.messages` への移行と同じ判断になります。`gen_ai.input.messages` は Foundry Portal では描画される（オフィシャル対応）が、Langfuse では描画されないため、**Langfuse を併用しないことが前提**になります。
2. **Foundry Portal の GenAI トレースは Preview 機能**（`AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true` が必要）。本番運用前に SLA・GA 状況を再確認してください。
3. **コンテンツ記録の PII リスク**: `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` はプロンプト全文を AppInsights に送るため、本番では機微情報のマスキングや Sampler の検討が必要（既存の `README.md`「セキュリティに関する注意事項」と整合）。
4. **`SimpleSpanProcessor` → `BatchSpanProcessor` の切り替え**: 現状の `JsonlFileExporter` は `SimpleSpanProcessor` ですが、AppInsights 送信は同期 IO だとレイテンシが増えるため Batch 化が必要。fail-safe 的に JSONL は Simple のまま残し、AppInsights だけ Batch にするのが安全です。
