# Cayenne トレース項目カバレッジマトリクス: 現状 → Copilot SDK + OpenTelemetry + Application Insights のみ

- **ステータス**: Research / Draft
- **対象**: Cayenne (cayenne-github-workflow) 現状トレース項目の AppInsights 移行可否分析
- **関連ドキュメント**: [`adr-telemetry-redesign.md`](./adr-telemetry-redesign.md), [`telemetry.md`](./telemetry.md), [`cayenne-tracing-with-app-insights.md`](./cayenne-tracing-with-app-insights.md)

---

## 1. 現状 Cayenne がトレースしている情報（完全一覧）

実装上、Cayenne のテレメトリは **3 つのレイヤー** から成ります。

### 1.1 Python ラッパースパン（`workflow.py`）

#### (A) 親スパン: `workflow {id}` — 1 要求につき 1 個

`run_workflow()` 内で `tracer.start_as_current_span()` で生成。

| 項目 | 値 | 出典 |
|---|---|---|
| span 名 | `workflow {req_id}` | `src/cayenne_workflow/workflow.py:196` |
| `langfuse.trace.name` | `workflow {req_id}` | `src/cayenne_workflow/workflow.py:197` |
| `langfuse.trace.input` | `{requirement, info, id}` の JSON 文字列 | `src/cayenne_workflow/workflow.py:198-208` |
| `langfuse.trace.output` | ワークフロー結果 dict 全体の JSON | `src/cayenne_workflow/workflow.py:216-219` |
| 暗黙 | trace_id / span_id / start_time / end_time / status | OTel SDK が付与 |

#### (B) 子スパン: 各 LLM ステップ — 1 要求につき 3 個

`_run_step()` 内で生成。`workflow.py` 内で 3 回呼ばれる:

| span 名 | model | プロンプトソース |
|---|---|---|
| `要求分析` | `gpt-4.1` | `prompts/requirement_analyzer.py: build_analyzer_prompt` |
| `プロセス要求分類` | `gpt-4.1` | `prompts/process_classifier.py: build_classifier_prompt` |
| `適合性判定` | `gpt-5.4` (`reasoning_effort="high"`) | `prompts/determiner.py: build_determiner_prompt` |

各子スパンが持つ属性:

| 属性 | 値 | ソース |
|---|---|---|
| `langfuse.observation.type` | `"generation"` | `workflow.py:135` ハードコード |
| `gen_ai.request.model` | モデル名 | `workflow.py:136` |
| `langfuse.observation.input` | プロンプト全文 | `workflow.py:137` |
| `langfuse.observation.output` | LLM 応答 JSON（パース後） | `workflow.py:141-144` |
| `gen_ai.usage.input_tokens` | 入力トークン | `ASSISTANT_USAGE` イベント |
| `gen_ai.usage.output_tokens` | 出力トークン | `ASSISTANT_USAGE` イベント |
| `gen_ai.usage.cache_read.input_tokens` | キャッシュ読み取り | `ASSISTANT_USAGE` イベント |

`UsageCapture` は `ASSISTANT_USAGE` イベントから `cost`, `duration`, `cache_write_tokens`, `model`, `copilot_usage`, `api_call_id` も取得していますが、**現状は span に乗せていません**。

### 1.2 Copilot CLI サブプロセス側スパン

`CAYENNE_CLI_FILE_EXPORT=true` のときだけ有効化。デフォルトは無効。

CLI が出すスパン（`docs/adr-telemetry-redesign.md` §A、実機確認済み）:

各 `send_and_wait` で 2 スパン (`invoke_agent` → `chat`) を生成し、Python 側の親（`要求分析` など）にぶら下がります。

| 属性 | invoke_agent | chat | 説明 |
|---|---|---|---|
| `gen_ai.operation.name` | `"invoke_agent"` | `"chat"` | 操作種別 |
| `gen_ai.request.model` | はい | はい | リクエストモデル |
| `gen_ai.response.model` | はい | はい | レスポンスモデル |
| `gen_ai.input.messages` | はい | はい | 入力メッセージ全文（JSON 文字列） |
| `gen_ai.output.messages` | はい | はい | 出力メッセージ全文（JSON 文字列） |
| `gen_ai.usage.input_tokens` | はい | はい | 入力トークン |
| `gen_ai.usage.output_tokens` | はい | はい | 出力トークン |
| `gen_ai.usage.cache_read.input_tokens` | – | はい | キャッシュ読み取り |
| `gen_ai.conversation.id` | はい | はい | セッション/会話 ID |
| `gen_ai.agent.id` | はい | – | エージェント ID |
| `github.copilot.turn_count` | はい | – | ターン数 |
| `github.copilot.server_duration` | – | はい | サーバー処理時間 |
| `github.copilot.cost` | – | はい | コスト |

**重要**: ADR 論点 1 で「CLI スパンは Langfuse に送らない」決定がされており、実質これらの情報は `traces.jsonl`（ローカル JSONL）でしか可視化されていません。

### 1.3 エクスポーター（送信先）

| 経路 | エクスポーター | 用途 | デフォルト |
|---|---|---|---|
| ① Python → ファイル | `JsonlFileExporter`（自作） | `output/{batch}/traces.jsonl` にローカル記録 | 常時有効 |
| ② Python → OTLP HTTP | `OTLPSpanExporter` | Langfuse など。`OTLP_ENDPOINT` + `OTEL_EXPORTER_OTLP_HEADERS` で接続 | `OTLP_ENDPOINT` 設定時のみ |
| ③ CLI → ファイル | Copilot SDK 内蔵 file exporter | 同じ `traces.jsonl` に追記 | `CAYENNE_CLI_FILE_EXPORT=true` のみ |

### 1.4 ライフサイクル管理

`prepare_run_artifacts()` が `output/{YYYYMMDDHHmm}_{stem}/traces.jsonl` を決定し、`provider.shutdown()` が pending span を flush します（`main.py:81`）。

---

## 2. 「Copilot SDK + OTel + Application Insights のみ」での実現マッピング

各項目を 1 対 1 で対応付けします。Langfuse / LangChain は使いません。

### 2.1 親スパン情報

| 現状属性 | 何を入れているか | AppInsights のみで再現する方法 | AppInsights 上での見え方 |
|---|---|---|---|
| span 名 `workflow {id}` | トレース表示名 | **そのまま使用可** | `requests` テーブルの `name` |
| `langfuse.trace.name` | Langfuse 専用 | **削除可**（span 名と重複） | – |
| `langfuse.trace.input` | `{requirement, info, id}` の JSON | **`gen_ai.input.messages` に置換**（OTel GenAI 標準）<br>または独自属性 `cayenne.workflow.input` | `customDimensions` に文字列として入る。Foundry Portal は `gen_ai.input.messages` を Input としてレンダリング |
| `langfuse.trace.output` | ワークフロー結果 dict | **`gen_ai.output.messages` に置換** | 同上 |
| `trace_id` / `span_id` 等 | OTel 標準 | **そのまま** | `requests.id` / `operation_Id` |

### 2.2 子スパン情報（LLM ステップ）

| 現状属性 | 何を入れているか | AppInsights のみで再現する方法 |
|---|---|---|
| span 名（例 `要求分析`） | 業務上のステップ名 | OTel 標準では `{operation} {model}`。業務名を残す場合は `gen_ai.operation.name` を `要求分析` のままにすれば span 名としても使える |
| `langfuse.observation.type=generation` | Langfuse 専用 | **削除可**。Foundry Portal は `gen_ai.*` 属性の有無で Generation を判定 |
| `gen_ai.request.model` | OTel 標準 | **そのまま使用可** |
| `langfuse.observation.input` | プロンプト全文 | **`gen_ai.input.messages` に置換**（要 `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`） |
| `langfuse.observation.output` | LLM 応答 JSON | **`gen_ai.output.messages` に置換** |
| `gen_ai.usage.input_tokens` | OTel 標準 | **そのまま** |
| `gen_ai.usage.output_tokens` | OTel 標準 | **そのまま** |
| `gen_ai.usage.cache_read.input_tokens` | OTel 標準 | **そのまま** |

> **注意 1**: `gen_ai.input.messages` / `gen_ai.output.messages` は仕様上 JSON 配列の messages を期待されますが、AppInsights の `customDimensions` は文字列で受け取るので、JSON 文字列としてそのまま入ります。Foundry Portal はそれをパースしてレンダリングします。
>
> **注意 2**: 単一属性 64 KB（旧 8 KB）上限あり。プロンプトが大きい場合は span event（`gen_ai.content.prompt`）に逃がす必要あり。

### 2.3 CLI サブプロセス側スパン

ここが **唯一の難所** です。CLI は OTLP HTTP/JSON しか出さず、Application Insights のネイティブ OTLP 取り込みは Protobuf + Entra 認証が必要なので **直送できません**。3 つの選択肢があります。

| 選択肢 | 追加コンポーネント | 取得できる情報 | 推奨度 |
|---|---|---|---|
| **A. CLI スパンを送らない**（現状の Langfuse 運用と同じ） | なし | Python ラッパースパンに集約済みの情報のみ。CLI 固有の `github.copilot.cost` / `server_duration` / `agent.id` などは欠落 | 三ツ星 最短・最小依存 |
| **B. OpenTelemetry Collector を中継** | OTel Collector contrib 1 個 | CLI スパンの全属性が AppInsights に届く | 二ツ星 Collector が「OTel の一部」と捉えるなら制約に違反しない |
| **C. JSONL を後処理でアップロード** | 小規模スクリプト | バッチ処理時に CLI スパンも AppInsights に転送可能だがリアルタイム性なし | 一ツ星 Collector を立てたくない場合の代替 |

#### 選択肢 A で「失う」情報の評価

`UsageCapture` が `ASSISTANT_USAGE` イベントから取れる情報（CLI スパンに依存せずに Python 側で全部取れる）:

| フィールド | 型 | 説明 |
|---|---|---|
| `input_tokens` | float | 入力トークン数 |
| `output_tokens` | float | 出力トークン数 |
| `cache_read_tokens` | float | キャッシュ読み取りトークン |
| `cache_write_tokens` | float | キャッシュ書き込みトークン |
| `model` | str | モデル識別子 |
| `cost` | float | モデル乗数コスト |
| `duration` | float | API 呼び出し時間（ms） |
| `copilot_usage` | object | 詳細課金情報（token_details, total_nano_aiu） |
| `api_call_id` | str | API 呼び出し識別子 |

→ つまり、**選択肢 A でも以下を Python 側 wrapper span に追加すれば CLI スパンの主要情報をカバーできます**:

| CLI スパンの属性 | Python 側で同等情報を取得する方法 |
|---|---|
| `gen_ai.request.model` | `_run_step` 引数の `model` で既に持っている |
| `gen_ai.response.model` | `ASSISTANT_USAGE.model` を span 属性に追加 |
| `gen_ai.input.messages` | `_run_step` 引数の `prompt` |
| `gen_ai.output.messages` | `_send_and_parse` の戻り値 |
| `gen_ai.usage.*_tokens` | 既に取得済み |
| `gen_ai.conversation.id` | `session.id` を span 属性に追加 |
| `gen_ai.agent.id` | （ない。Copilot 側の概念のため代替なし） |
| `github.copilot.cost` | `ASSISTANT_USAGE.cost` を span 属性に追加 |
| `github.copilot.server_duration` | `ASSISTANT_USAGE.duration` を span 属性に追加 |
| `github.copilot.turn_count` | （セッションをステップ単位に分けているので常に 1） |
| `gen_ai.usage.cache_read.input_tokens` | 既に取得済み |

→ 結論: **選択肢 A で十分**。失うのは `gen_ai.agent.id` と `github.copilot.turn_count` のみで、いずれもワークフロー解析上は重要度低。

#### 選択肢 B（Collector 中継）で得られる追加価値

- CLI 内部で `invoke_agent` → `chat` の 2 階層の親子関係を保ったまま AppInsights に届く
- レイテンシ分析で「CLI 起動時間」「サーバー処理時間」を切り分けたいときに有効
- 公式リファレンスアーキテクチャと同じ構成

### 2.4 エクスポーター（送信先）の置き換え

| 現状 | AppInsights のみ |
|---|---|
| ① `JsonlFileExporter`（常時） | **保持** ローカルデバッグ用 fail-safe として残すのが安全 |
| ② Langfuse 向け `OTLPSpanExporter`（オプション） | **削除** または `AzureMonitorTraceExporter` に置換 |
| ③ CLI 内蔵 file exporter（オプトイン） | 選択肢 A: 削除可 / 選択肢 B: `exporter_type="otlp-http"` + `otlp_endpoint=Collector` |

具体的な置換:

| 旧 | 新 |
|---|---|
| `from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter` | `from azure.monitor.opentelemetry.exporter import AzureMonitorTraceExporter` |
| `OTLPSpanExporter(endpoint=...)` | `AzureMonitorTraceExporter(connection_string=os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING"))` |
| `SimpleSpanProcessor` | `BatchSpanProcessor`（高頻度送信なので推奨） |

---

## 3. AppInsights テーブル上での実際の見え方

OTel スパンが AppInsights に届くと、以下のテーブルにマップされます。

| OTel 概念 | AppInsights テーブル / 列 |
|---|---|
| Span (kind=SERVER/CONSUMER/INTERNAL の親) | `requests` テーブル |
| Span (kind=CLIENT/PRODUCER/INTERNAL の子) | `dependencies` テーブル |
| Span attribute（`gen_ai.*` など） | `customDimensions`（JSON） |
| Span event | `traces` テーブル |
| trace_id | `operation_Id` |
| parent span | `operation_ParentId` |

公式: <https://learn.microsoft.com/en-us/azure/azure-monitor/app/opentelemetry-add-modify>

### Cayenne のスパン構造での見え方

```
requests テーブル:
  workflow REQ-001                     (親スパン)
    └ customDimensions:
        gen_ai.operation.name = "workflow"
        gen_ai.input.messages = "{...}"
        gen_ai.output.messages = "{...}"

dependencies テーブル:
  要求分析                              (子スパン)
    └ operation_ParentId = workflow REQ-001 の id
    └ customDimensions:
        gen_ai.request.model = "gpt-4.1"
        gen_ai.input.messages = "<プロンプト>"
        gen_ai.output.messages = "<JSON応答>"
        gen_ai.usage.input_tokens = 12345
        gen_ai.usage.output_tokens = 678
  プロセス要求分類                      (同上)
  適合性判定                            (同上)
```

### KQL クエリ例

```kusto
// 過去 24h のワークフロー実行をトークン使用量と一緒に表示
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

## 4. 必要な改修の最小セット（コード差分）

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
+# Foundry Portal で input/output を表示したい場合のみ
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
+        logger.info("Application Insights エクスポーター有効")

     trace.set_tracer_provider(provider)
     return provider
```

### `src/cayenne_workflow/workflow.py`

`_run_step()` の属性付けを置換:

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

`run_workflow()` の親スパンも同様に:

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

`UsageCapture` で取れているが span に乗せていない情報を追加（CLI スパンを送らない選択肢 A の補完）:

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

## 5. カバレッジ・サマリー

### 選択肢 A（Collector なし）

| 現状トレース項目 | カバー可能か |
|---|---|
| 親スパン名 / 入出力 | はい `gen_ai.*` 属性で完全にカバー |
| 子スパン名 / モデル / 入出力 | はい `gen_ai.*` 属性で完全にカバー |
| トークン使用量（input/output/cache_read） | はい そのまま使用可 |
| キャッシュ書き込み・コスト・duration | はい `_USAGE_ATTR_MAP` 拡張でカバー |
| CLI 階層スパン（`invoke_agent` → `chat` 親子関係） | いいえ 失われる（情報自体は Python 側 wrapper に集約可能） |
| `gen_ai.agent.id` / `github.copilot.turn_count` | いいえ 失われる（業務影響は低い） |
| ローカル `traces.jsonl` バックアップ | はい そのまま保持 |
| W3C trace context（CLI と Python の同一トレース化） | はい Copilot SDK が自動伝搬（仕様に変更なし） |

### 選択肢 B（Collector あり）

| 現状トレース項目 | カバー可能か |
|---|---|
| **すべて** | はい CLI の親子スパン構造ごと AppInsights に届く |

---

## 6. 結論

**「Copilot SDK + OpenTelemetry + Azure Application Insights のみ」で現状 Cayenne がトレースしている情報は実用上すべてカバーできます。**

- **選択肢 A（Collector なし）** が最小依存・推奨。失う情報は `gen_ai.agent.id` と `github.copilot.turn_count` の 2 つのみで、`UsageCapture` の未使用フィールドを span に乗せれば情報量はむしろ増える
- **選択肢 B（Collector あり）** は CLI の階層スパンまで完全に保ちたい場合のみ。インフラ 1 個増える代わりに完璧な再現
- どちらの選択肢でも `langfuse.*` 属性は **すべて削除可能**

---

## 7. 公式ドキュメントエビデンス

| トピック | URL | 引用ポイント |
|---|---|---|
| GitHub Copilot SDK Telemetry 仕様 | <https://docs.github.com/en/copilot/how-tos/copilot-sdk/observability/opentelemetry> | `TelemetryConfig` の全オプション、`exporter_type` と `otlp_endpoint` の Python キー名 |
| Copilot SDK OTel 言語横断仕様 | <https://github.com/github/copilot-sdk/blob/main/docs/observability/opentelemetry.md> | Python では `pip install copilot-sdk[telemetry]` |
| Copilot CLI のプロトコル制限 | <https://github.com/github/copilot-cli/issues/2934> | "only exports OTLP over HTTP as `application/json`"、"`OTEL_EXPORTER_OTLP_PROTOCOL` env var is silently ignored" |
| Azure Monitor OpenTelemetry Distro (Python) | <https://learn.microsoft.com/en-us/python/api/overview/azure/monitor-opentelemetry-readme?view=azure-python> | `configure_azure_monitor(connection_string=...)`、env var `APPLICATIONINSIGHTS_CONNECTION_STRING` で自動取得 |
| Azure Monitor OpenTelemetry Exporter README | <https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/monitor/azure-monitor-opentelemetry-exporter/README.md> | `AzureMonitorTraceExporter`、`ApplicationInsightsSampler` |
| Application Insights カスタム属性 | <https://learn.microsoft.com/en-us/azure/azure-monitor/app/opentelemetry-add-modify> | span attribute は `customDimensions` に格納される |
| カスタム属性サイズ拡張 (8KB→64KB) | <https://github.com/Azure/azure-sdk-for-python/pull/44684> | "Increase size of custom properties for Span/LogRecords to 64kb" |
| Foundry クライアントサイドトレース | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-client-side> | `AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true`、`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` |
| Foundry トレース開始ガイド | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-setup> | Application Insights リンク方法、表示遅延 2〜5 分、Log Analytics Reader ロール |
| OTel GenAI Semantic Conventions | <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/> | `{gen_ai.operation.name} {gen_ai.request.model}` のスパン命名、Capturing inputs/outputs はデフォルト OFF |
| Azure AI Inference 拡張 | <https://opentelemetry.io/docs/specs/semconv/gen-ai/azure-ai-inference/> | `gen_ai.provider.name = "azure.ai.inference"` |
| Application Insights ネイティブ OTLP 取り込み | <https://learn.microsoft.com/en-us/azure/azure-monitor/containers/opentelemetry-protocol-ingestion> | OTel Collector contrib + `otlphttp/azuremonitor` exporter + `azureauth` |
| Grafana から AI コーディングエージェントを監視 | <https://learn.microsoft.com/en-us/azure/managed-grafana/grafana-opentelemetry-app-insights> | Copilot/Claude/OpenClaw → Collector → AppInsights の参考アーキテクチャ |
