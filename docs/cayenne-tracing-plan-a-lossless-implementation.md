# Cayenne トレース移行 実装計画: 選択肢 A（Collector なし）で情報を一切失わない

- **ステータス**: Implementation Plan / Draft
- **対象**: Cayenne (cayenne-github-workflow) のトレース送信先を Langfuse から「Copilot SDK + OpenTelemetry + Azure Application Insights のみ」へ移行する具体的な実装手順
- **方針**: **選択肢 A のみ採用**（OpenTelemetry Collector を立てない）。ただし、選択肢 A で従来「失われる」とされていた `gen_ai.agent.id` 相当・`github.copilot.turn_count` 相当を含め、**現状トレースしている情報を一切失わない**ことを設計目標とする
- **本書の位置づけ**: 本書は **単体で完結する説明資料**。移行判断に必要な背景（現状のトレース構成・移行の選択肢・従来整理との差分）はすべて本書内（§1）にインライン展開しており、他ドキュメントを参照しなくても理解できる

---

## 0. この計画の要点（TL;DR）

1. **送信先を差し替えるだけ**で、業務ロジック（5 ステップのパイプライン）には一切手を入れない。
2. CLI サブプロセス側スパンは **送らない**（＝ Collector を立てない＝選択肢 A）。
3. その代わり、CLI スパンにしか乗っていなかった情報を **すべて Python ラッパースパン側に集約**する。`UsageCapture` が `ASSISTANT_USAGE` イベントから受け取りながら現状捨てている `cost` / `duration` / `cache_write_tokens` / `model` / `copilot_usage` / `api_call_id` を span 属性化する。
4. 従来「選択肢 A では失われる」とされていた **`gen_ai.agent.id` と `github.copilot.turn_count` を、Python 側で意味的に等価な値を生成して付与**することで、情報欠落をゼロにする（本計画の最大のポイント。§5 参照）。
5. `langfuse.*` 属性は全廃し、OTel GenAI Semantic Conventions の `gen_ai.*` 属性へ統一する。

> **結論**: 選択肢 A は「CLI の物理スパンの親子構造（`invoke_agent` → `chat`）」だけを諦め、**意味的な情報（観測可能なメトリクス・ID・ターン数）はすべて保持する**。

---

## 1. 前提: 現状のトレース構成と移行の選択肢（背景）

> 本章は他ドキュメントを読まなくても本計画を理解できるよう、必要な背景を本書内にまとめたもの。

### 1.1 現状 Cayenne がトレースしている 3 レイヤー

Cayenne のテレメトリは **3 レイヤー** で構成され、要求 1 件処理ごとに 1 トレースを生成する。

**(A) Python ラッパースパン（親）— 1 要求につき 1 個**

`run_workflow()` 内で生成する `workflow {req_id}` スパン。

| 項目 | 値 |
|---|---|
| span 名 | `workflow {req_id}` |
| `langfuse.trace.name` | `workflow {req_id}`（span 名と重複した Langfuse 専用属性） |
| `langfuse.trace.input` | `{requirement, info, id}` の JSON 文字列 |
| `langfuse.trace.output` | ワークフロー結果 dict 全体の JSON |
| 暗黙属性 | trace_id / span_id / start_time / end_time / status（OTel SDK が付与） |

**(B) Python ラッパースパン（子）— 1 要求につき 3 個**

`_run_step()` 内で LLM ステップごとに生成する。

| span 名 | model | プロンプトソース |
|---|---|---|
| `要求分析` | `gpt-4.1` | `prompts/requirement_analyzer.py` |
| `プロセス要求分類` | `gpt-4.1` | `prompts/process_classifier.py` |
| `適合性判定` | `gpt-5.4`（`reasoning_effort="high"`） | `prompts/determiner.py` |

各子スパンの属性: `langfuse.observation.type="generation"` / `gen_ai.request.model` / `langfuse.observation.input`（プロンプト全文）/ `langfuse.observation.output`（応答 JSON）/ `gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens` / `gen_ai.usage.cache_read.input_tokens`。

> `UsageCapture` は `ASSISTANT_USAGE` イベントから `cost` / `duration` / `cache_write_tokens` / `model` / `copilot_usage` / `api_call_id` も受け取っているが、**現状は span に乗せていない**（本計画で回収する。§3・§5）。

**(C) Copilot CLI サブプロセス側スパン — オプトイン**

環境変数 `CAYENNE_CLI_FILE_EXPORT=true` のときだけ有効（デフォルト無効）。各 `send_and_wait` で CLI が 2 スパン（`invoke_agent` → `chat`）を生成し、Python 側の親（`要求分析` 等）にぶら下がる。これらが持つ属性:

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

> これらの CLI スパン情報は、現状ローカルの `traces.jsonl` でしか可視化されていない（Langfuse には送っていない）。

**エクスポーター（送信先）**

| 経路 | エクスポーター | デフォルト |
|---|---|---|
| ① Python → ファイル | `JsonlFileExporter`（自作）→ `output/{batch}/traces.jsonl` | 常時有効 |
| ② Python → OTLP HTTP | `OTLPSpanExporter`（Langfuse 等、`OTLP_ENDPOINT` 設定時） | オプション |
| ③ CLI → ファイル | Copilot SDK 内蔵 file exporter（同じ `traces.jsonl` に追記） | `CAYENNE_CLI_FILE_EXPORT=true` のみ |

### 1.2 移行の 3 選択肢（A / B / C）

Copilot CLI は OpenTelemetry データを **HTTP/JSON でしか送れない**（`OTEL_EXPORTER_OTLP_PROTOCOL` は無視される）。一方 Application Insights のネイティブ OTLP 取り込みは **HTTP/Protobuf + Microsoft Entra 認証** を要求するため、CLI スパンを **AppInsights に直送できない**。これを踏まえた選択肢は 3 つ:

| 選択肢 | 内容 | 追加コンポーネント | トレードオフ |
|---|---|---|---|
| **A. CLI スパンを送らない** | CLI exporter を無効のままにし、Python ラッパースパンに集約。CLI 固有情報は `ASSISTANT_USAGE` 由来で Python 側に補完 | なし | 最短・最小依存。CLI の物理的な親子構造は失う |
| B. OTel Collector で中継 | Collector contrib を立て、CLI の OTLP/HTTP を受けて AppInsights へ再エクスポート | Collector 1 個 | CLI の親子構造まで完全再現。インフラが 1 個増える |
| C. JSONL を後処理でアップロード | CLI には JSONL を書かせ、後処理バッチで AppInsights へ転送 | 小規模スクリプト | リアルタイム性なし |

### 1.3 本計画の立場

**選択肢 A を採用**する。ただし「CLI スパンを単に捨てる」のではなく、**CLI スパンに乗っていた情報を Python ラッパースパン側へ意味的に集約する**ことで、後述（§3〜§5）のとおり情報欠落をゼロにする。

---

## 2. 現状の実装（コード上の事実確認）

`src/cayenne_workflow/` の現コードに基づく。

### 2.1 `telemetry.py` — 送信先の構成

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

- ① `JsonlFileExporter`（常時有効、ローカル `traces.jsonl`）
- ② `OTLPSpanExporter`（`OTLP_ENDPOINT` 設定時のみ、Langfuse 向け）

### 2.2 `workflow.py` — span 属性付けと Usage キャプチャ

現状、`UsageCapture` は `ASSISTANT_USAGE` から 4 フィールドのみ取得している:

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

子スパンの属性付けは `langfuse.*` 中心:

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

親スパンも `langfuse.trace.*` 中心:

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

## 3. 「情報を一切失わない」ための設計マトリクス

選択肢 A で従来欠落するとされた 2 項目を含め、現状トレースしている全項目を Python 側に集約する。

| 現状トレースしている情報 | 出所 | 選択肢 A での再現方法（本計画） | 欠落？ |
|---|---|---|---|
| 親スパン名 `workflow {id}` | span 名 | そのまま | なし |
| 親スパンの入力 | `langfuse.trace.input` | `gen_ai.input.messages` に置換 | なし |
| 親スパンの出力 | `langfuse.trace.output` | `gen_ai.output.messages` に置換 | なし |
| 子スパン名（`要求分析` 等） | span 名 | そのまま | なし |
| Generation マーカー | `langfuse.observation.type` | 削除（`gen_ai.*` の有無で判定） | なし（不要） |
| リクエストモデル | `gen_ai.request.model` | そのまま | なし |
| 子スパン入力プロンプト | `langfuse.observation.input` | `gen_ai.input.messages` に置換 | なし |
| 子スパン出力 JSON | `langfuse.observation.output` | `gen_ai.output.messages` に置換 | なし |
| input/output/cache_read トークン | `ASSISTANT_USAGE` | `gen_ai.usage.*`（現状維持） | なし |
| **cache_write トークン** | `ASSISTANT_USAGE` | `gen_ai.usage.cache_write.input_tokens` を **新規付与** | なし（新規回収） |
| **response model** | `ASSISTANT_USAGE.model` | `gen_ai.response.model` を **新規付与** | なし（新規回収） |
| **cost** | `ASSISTANT_USAGE.cost` | `github.copilot.cost` を **新規付与** | なし（新規回収） |
| **duration** | `ASSISTANT_USAGE.duration` | `github.copilot.server_duration` を **新規付与** | なし（新規回収） |
| **api_call_id** | `ASSISTANT_USAGE.api_call_id` | `github.copilot.api_call_id` を **新規付与** | なし（新規回収） |
| **copilot_usage（詳細課金）** | `ASSISTANT_USAGE.copilot_usage` | `github.copilot.usage_detail`（JSON 文字列）を **新規付与** | なし（新規回収） |
| `gen_ai.conversation.id` | CLI span のみ | `session.id` を `gen_ai.conversation.id` として **新規付与** | なし（§5.1） |
| **`gen_ai.agent.id`** | CLI span のみ | Python 側で安定 agent ID を生成し付与（§5.2） | **なし（本計画で解消）** |
| **`github.copilot.turn_count`** | CLI span のみ | Python 側で conversation 単位のターン番号を採番し付与（§5.3） | **なし（本計画で解消）** |
| CLI 物理スパンの親子構造（`invoke_agent`→`chat`） | CLI span | 単一ラッパースパンに集約（物理構造のみ非保持） | 物理構造のみ（情報は保持） |
| ローカル `traces.jsonl` | `JsonlFileExporter` | そのまま保持 | なし |
| W3C trace context 相関 | Copilot SDK 自動伝搬 | そのまま（同一 `operation_Id`） | なし |

> 物理的に保持されないのは「CLI が内部で作る 2 階層スパンというトポロジーそのもの」だけで、**そこに乗っていた観測値・ID・ターン数はすべて Python ラッパースパンに移すため、情報量としての欠落はゼロ**になる。

---

## 4. 従来整理との差分（agent.id / turn_count を「失う」としていた件）

従来のカバレッジ分析では、選択肢 A は `gen_ai.agent.id` と `github.copilot.turn_count` を「失われる（業務影響は低い）」と整理していた。本計画はそこを **上書き**し、以下の技術的根拠で **両者を Python 側で等価生成**する。

- `gen_ai.agent.id` は Application Insights の **Agents (Preview) / Agent details** で **エージェント識別子**として扱える。標準の自動収集ではなく、アプリ側で安定 ID を送る設計にすればよい。
- `github.copilot.turn_count` に厳密相当する標準フィールドは AppInsights に存在しないが、**アプリ側で increment する turn index** を `customDimensions` に入れれば、`agent_id + conversation_id + turn_no` の組で実用上等価に追跡できる。
- 参考: <https://learn.microsoft.com/en-us/azure/azure-monitor/app/agents-view>

→ つまり「失う」のではなく「**自前で意味的に同じ値を作って載せる**」のが本計画の立場。

---

## 5. 「失われる」とされた情報の補完設計

### 5.1 `gen_ai.conversation.id`（会話 ID）

- 取得元: `client.create_session()` が返す `session.id`。
- 付与先: 各子スパンに `gen_ai.conversation.id = session.id`。
- 効果: CLI スパンが持っていた会話 ID と等価。AppInsights の Agent details / KQL で会話単位の相関が取れる。

### 5.2 `gen_ai.agent.id`（エージェント ID）

Copilot CLI 側の「agent」概念は Python 側に直接の対応物がないが、AppInsights の Agent details では「エージェントを識別する安定 ID」であれば十分機能する。本ワークフローでは **ステップ＝論理エージェント** とみなして安定 ID を割り当てる。

採番ルール（決定論的・再現可能）:

- `gen_ai.agent.id = "cayenne." + {step slug}`
  - 例: `要求分析` → `cayenne.requirement_analysis`、`プロセス要求分類` → `cayenne.process_classification`、`適合性判定` → `cayenne.conformance_determination`
- 親スパンには `gen_ai.agent.id = "cayenne.workflow"`。

これにより Agent details 上で「どの論理エージェント（ステップ）の実行か」を一意に追える。CLI が振る不透明な agent ID よりむしろ解析しやすい。

### 5.3 `github.copilot.turn_count`（ターン数）

CLI の turn_count は「その会話内で何往復目か」を表す。本ワークフローは **1 ステップ＝1 セッション＝1 往復** なので、素直には常に `1` になる。しかし「情報を失わない」ため、より有用な 2 種類のターン指標を付与する。

1. `github.copilot.turn_count`: そのセッション内での `send_and_wait` 実行回数（リトライ含む）。`_send_and_parse` のリトライループでカウントすれば、CLI の turn_count と同じ「往復回数」を意味的に再現できる。
2. `cayenne.workflow.step_index`: ワークフロー内のステップ通し番号（1=要求分析, 2=プロセス要求分類, 3=適合性判定）。会話全体のターン進行を AppInsights だけで追える補助指標。

KQL での確認例:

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

## 6. コード改修（最小差分）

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

> `uv add azure-monitor-opentelemetry-exporter` で追加し、`uv.lock` を更新する。

### 6.2 `.env.example`

```diff
-OTLP_ENDPOINT="https://<your-langfuse-host>/api/public/otel"
-OTEL_EXPORTER_OTLP_HEADERS="Authorization=Basic <base64(public_key:secret_key)>"
+APPLICATIONINSIGHTS_CONNECTION_STRING="InstrumentationKey=<key>;IngestionEndpoint=https://<region>.in.applicationinsights.azure.com/"
+# Foundry Portal で input/output を表示したい場合のみ
+AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true
+OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true
```

### 6.3 `telemetry.py` — エクスポーター差し替え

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
-            logger.info("OTLP エクスポーター有効: %s", traces_endpoint)
-        except ImportError:
-            logger.warning("opentelemetry-exporter-otlp-proto-http が未インストール...")
+    conn_str = os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING")
+    if conn_str:
+        try:
+            from azure.monitor.opentelemetry.exporter import AzureMonitorTraceExporter
+            provider.add_span_processor(
+                BatchSpanProcessor(AzureMonitorTraceExporter(connection_string=conn_str))
+            )
+            logger.info("Application Insights エクスポーター有効")
+        except ImportError:
+            logger.warning(
+                "azure-monitor-opentelemetry-exporter が未インストールのため "
+                "Application Insights エクスポーターを有効化できません"
+            )

     trace.set_tracer_provider(provider)
     return provider
```

> 選択肢 A なので `build_subprocess_telemetry_config()` は **そのまま** でよい（デフォルト無効＝CLI スパンを送らない）。Collector を立てないため変更不要。

### 6.4 `workflow.py` — `UsageCapture` 拡張

`ASSISTANT_USAGE` の未使用フィールドをすべて回収する:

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

### 6.5 `workflow.py` — 属性マップ拡張

`int()` 化する数値系と、文字列系・JSON 系を分けて扱う:

```diff
 _USAGE_ATTR_MAP = {
     "input_tokens": "gen_ai.usage.input_tokens",
     "output_tokens": "gen_ai.usage.output_tokens",
     "cache_read_tokens": "gen_ai.usage.cache_read.input_tokens",
+    "cache_write_tokens": "gen_ai.usage.cache_write.input_tokens",
 }
+# 数値（float 可）でそのまま載せる属性
+_USAGE_FLOAT_ATTR_MAP = {
+    "cost": "github.copilot.cost",
+    "duration": "github.copilot.server_duration",
+}
+# 文字列で載せる属性
+_USAGE_STR_ATTR_MAP = {
+    "model": "gen_ai.response.model",
+    "api_call_id": "github.copilot.api_call_id",
+}
```

### 6.6 `workflow.py` — `_run_step` の属性付け（gen_ai 化 + 補完）

```diff
+    # ステップ名 → 論理エージェント ID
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

> `_send_and_parse` は `(result, turn_count)` を返すよう変更し、リトライループの試行回数を turn_count として返す（§5.3）。`_run_step` のシグネチャに `step_index: int | None = None` を追加し、`_run_workflow_steps` の各呼び出しで 1/2/3 を渡す。

### 6.7 `workflow.py` — 親スパンの gen_ai 化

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

## 7. AppInsights 上での見え方

| OTel 概念 | AppInsights テーブル / 列 |
|---|---|
| 親スパン（`workflow {id}`） | `requests` テーブル |
| 子スパン（`要求分析` 等） | `dependencies` テーブル |
| span 属性（`gen_ai.*` / `github.copilot.*` / `cayenne.*`） | `customDimensions`（JSON） |
| trace_id | `operation_Id` |
| 親子関係 | `operation_ParentId` |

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
  プロセス要求分類 (同上)
  適合性判定       (同上)
```

---

## 8. 実装ステップ（作業順）

1. **依存追加**: `uv add azure-monitor-opentelemetry-exporter`、`opentelemetry-exporter-otlp-proto-http` を削除（§6.1）。
2. **`.env.example` 更新**（§6.2）。実環境の `.env` に接続文字列を設定。
3. **`telemetry.py` 改修**: Langfuse OTLP → Azure Monitor exporter（`BatchSpanProcessor`）に差し替え（§6.3）。
4. **`workflow.py` 改修**:
   - `UsageCapture` 拡張（§6.4）
   - 属性マップ拡張（§6.5）
   - `_send_and_parse` を `(result, turn_count)` 返却に変更（§5.3）
   - `_run_step` の属性付けを gen_ai 化＋補完（§6.6）、`step_index` 引数追加
   - `_run_workflow_steps` の 3 呼び出しに `step_index=1/2/3` を渡す
   - 親スパンの gen_ai 化（§6.7）
5. **動作確認**: 1 件処理して `output/{batch}/traces.jsonl` に `gen_ai.agent.id` / `github.copilot.turn_count` / 各 usage 属性が出ることを確認。
6. **AppInsights 確認**: 2〜5 分の取り込み遅延後、`requests` / `dependencies` / `customDimensions` に属性が届くこと、§5.3 の KQL が動くことを確認。
7. **Foundry Portal 確認（任意）**: input/output が Generation として描画されること。

---

## 9. カバレッジ・サマリー（選択肢 A・本計画）

| 現状トレース項目 | カバー可能か |
|---|---|
| 親スパン名 / 入出力 | はい（`gen_ai.*`） |
| 子スパン名 / モデル / 入出力 | はい（`gen_ai.*`） |
| トークン（input/output/cache_read） | はい（現状維持） |
| cache_write / cost / duration / response_model / api_call_id / copilot_usage | はい（`UsageCapture` 拡張で新規回収） |
| `gen_ai.conversation.id` | はい（`session.id` を付与） |
| `gen_ai.agent.id` | **はい（論理エージェント ID を生成）** |
| `github.copilot.turn_count` | **はい（往復回数を採番）** |
| CLI 物理スパンの親子構造 | いいえ（**物理トポロジーのみ**非保持。情報は Python 側に集約済み） |
| ローカル `traces.jsonl` | はい（保持） |
| W3C trace context 相関 | はい（同一 `operation_Id`） |

> **唯一保持しないのは「CLI が内部で生成する 2 階層スパンという物理構造」だけ**で、観測可能な情報（メトリクス・ID・ターン数）は 100% 保持する。これが「選択肢 A で情報を一切失わない」の意味である。

---

## 10. 結論

- 選択肢 A（Collector なし）に **CLI スパンの情報を Python 側へ集約する設計**を加えることで、`gen_ai.agent.id` 相当・`github.copilot.turn_count` 相当を含む現状の全トレース情報を **欠落ゼロ**で Application Insights に移行できる。
- 追加インフラは不要（Collector を立てない）。依存は `azure-monitor-opentelemetry-exporter` 1 個の追加と `langfuse.*` 属性の撤去のみ。
- 失うのは「CLI 内部スパンの物理的な親子トポロジー」だけで、業務・解析上の情報価値はない。完全な物理構造まで再現したい場合のみ選択肢 B（Collector 中継）を将来検討すればよいが、本計画の範囲外とする。

---

## 11. 公式ドキュメントエビデンス

| トピック | URL |
|---|---|
| Azure Monitor OpenTelemetry Exporter README | <https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/monitor/azure-monitor-opentelemetry-exporter/README.md> |
| OpenTelemetry スパン → AppInsights テーブルのマッピング | <https://learn.microsoft.com/en-us/azure/azure-monitor/app/opentelemetry-add-modify> |
| Application Insights Agents (Preview) / Agent details | <https://learn.microsoft.com/en-us/azure/azure-monitor/app/agents-view> |
| カスタム属性サイズ拡張 (8KB→64KB) | <https://github.com/Azure/azure-sdk-for-python/pull/44684> |
| Foundry クライアントサイドトレース | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-client-side> |
| OTel GenAI Semantic Conventions | <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/> |
| Copilot CLI のプロトコル制限 | <https://github.com/github/copilot-cli/issues/2934> |
