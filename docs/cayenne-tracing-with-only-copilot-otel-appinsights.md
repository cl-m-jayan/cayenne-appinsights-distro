# Cayenne を GitHub Copilot SDK + OpenTelemetry + Azure Application Insights のみでトレースする方法（コードなし要約版）

- **ステータス**: Research / Draft
- **対象読者**: テレメトリ移行のレビュアー（実装者向けではないため、コードサンプルは含めず散文と表のみで構成）
- **関連ドキュメント**: [`adr-telemetry-redesign.md`](./adr-telemetry-redesign.md), [`telemetry.md`](./telemetry.md), [`cayenne-tracing-coverage-matrix.md`](./cayenne-tracing-coverage-matrix.md), [`cayenne-tracing-with-app-insights.md`](./cayenne-tracing-with-app-insights.md)

目的: Cayenne が現在持っているのと同じ可観測性を保ちつつ、使用するコンポーネントを **GitHub Copilot SDK（OpenTelemetry サポート内蔵）、OpenTelemetry SDK、Azure Application Insights** の 3 つだけに絞る。Langfuse、LangChain、その他のサードパーティ製トレースバックエンドは使わない。

本書は 6 章構成:
1. 現在トレースしている情報の完全リスト
2. 現在のトレース実現方法
3. 各情報を移行先スタックでどう再現するか
4. カバレッジ・サマリー
5. 必要なセットアップ手順
6. 公式ドキュメントのエビデンス

---

## 1. 現在 Cayenne がトレースしている情報

パイプラインは要求 1 件処理ごとに 1 トレースを生成する。各トレースは 3 層のスパンと、いくつかのライフサイクル成果物で構成される。

### 1.1 ワークフロー単位の情報（親スパン）

要求ごとに `workflow {id}` という親スパンを 1 個生成し、以下を保持する。

| 項目 | 意味 |
|---|---|
| span 名 | 要求 ID を含む人間可読のラベル |
| Trace name 属性 | span 名と重複した Langfuse 専用属性 |
| Trace input 属性 | 入力ペイロード（要求文、章立て情報、要求 ID）のシリアライズ |
| Trace output 属性 | `main.py` に返されるワークフロー結果 dict 全体のシリアライズ |
| 暗黙の OpenTelemetry データ | trace 識別子、span 識別子、開始/終了時刻、status、span kind |

このスパンが `main.py` の Excel 書き込みステップと結合される実行単位となる。

### 1.2 LLM ステップ単位の情報（子スパン）

要求ごとに 3 個の子スパンが生成される:

- 「要求分析」スパン（GPT-4.1）
- 「プロセス要求分類」スパン（GPT-4.1）
- 「適合性判定」スパン（GPT-5.4、reasoning effort = high）

各子スパンが持つ属性:

| 項目 | 意味 |
|---|---|
| ステップ名 | 業務上の日本語ラベル（`要求分析` / `プロセス要求分類` / `適合性判定`） |
| Observation type マーカー | Generation であることを示す Langfuse 専用マーカー |
| Request model | そのステップで使用するモデル ID |
| Input 属性 | モデルに送信したプロンプト全文 |
| Output 属性 | モデル応答をパース後の構造化 JSON dict |
| Input tokens | プロンプトの入力トークン数（Copilot SDK の `ASSISTANT_USAGE` イベントから取得） |
| Output tokens | 出力トークン数（同上） |
| Cache-read tokens | プロンプトキャッシュからの読み取りトークン数（同上） |

備考: Copilot SDK の `ASSISTANT_USAGE` イベントは cache-write トークン、response model、コスト、duration、詳細課金オブジェクト `copilot_usage`、API 呼び出し ID も提供するが、Cayenne は現状これらを span に乗せていない。

### 1.3 Copilot CLI サブプロセスの情報（オプトイン、LLM 呼び出し 1 回あたり 2 スパン）

環境変数 `CAYENNE_CLI_FILE_EXPORT=true` の場合のみ、各 `send_and_wait` で CLI 側がさらに 2 スパン（`invoke_agent` の親と `chat` の子）を生成し、Python ラッパースパンの下にぶら下がる。

両スパンは operation name、request/response model、入出力メッセージ全文（JSON 文字列）、入出力トークン数、conversation ID を持つ。`invoke_agent` には agent ID と turn count が追加され、`chat` には cache-read トークン数、サーバー側 duration、コストが追加される。

これらは ADR (`docs/adr-telemetry-redesign.md`) の判断により Langfuse に送られず、現状はローカルの `traces.jsonl` にしか残っていない。

### 1.4 トレースコンテキスト伝搬

Python 側でスパンがアクティブな間、Copilot SDK は W3C トレースコンテキストヘッダーを自動注入する。CLI 側スパンは Python ラッパースパンと同じ trace ID を共有し、互換バックエンドであればパイプライン全体を end-to-end で再構成できる。

### 1.5 実行ごとの成果物

各バッチ実行は output ディレクトリを作成し、評価シート Excel と `traces.jsonl` を残す。JSONL には Python OpenTelemetry SDK（自作 JsonlFileExporter）と、有効なら CLI サブプロセスが追記する。

---

## 2. 現在のトレース実現方法

現状のトレースは、4 つの構成要素が連動して動いている。

### 2.1 Python 側の OpenTelemetry

`telemetry.py` が tracer provider を組み立て、自作 JSON Lines exporter を取り付け、環境変数 `OTLP_ENDPOINT` がセットされていれば OTLP HTTP exporter も追加する。各 LLM ステップは `workflow.py` で Python スパンに包まれ、上記の Langfuse 属性および OpenTelemetry 属性が付与される。両 exporter とも simple span processor を使用している。

### 2.2 CLI サブプロセスでの Copilot SDK テレメトリ

`CopilotClient` を `SubprocessConfig` 経由で起動する際、`TelemetryConfig` を渡せる。テレメトリが有効な場合、CLI サブプロセスは `invoke_agent` と `chat` 操作ごとに自身の OpenTelemetry スパンを生成し、現状は同じ JSONL ファイルに書き込む。

### 2.3 Copilot SDK イベント経由の Usage キャプチャ

`UsageCapture` という小さなヘルパーが `ASSISTANT_USAGE` セッションイベントを購読し、各 LLM ステップで最後に到着した値を保持する。キャプチャしたトークン数は、Python ラッパースパンを閉じる直前にスパンへ反映される。

### 2.4 現在のバックエンド選定

OTLP exporter は Langfuse を向いている。Langfuse は `gen_ai.request.model` を持つスパンを「Generation」observation として分類し、`langfuse.observation.input` / `langfuse.observation.output` 属性を UI の Input / Output パネルに表示する。Cayenne が標準の OpenTelemetry GenAI 属性ではなく独自の `langfuse.*` 属性を採用しているのはこのためで、ADR 時点（および現在）でも Langfuse は標準属性をネイティブにレンダリングしないという理由による。

---

## 3. Copilot SDK + OpenTelemetry + Application Insights のみで再現する方法

移行は 3 つの独立した判断に分解できる: Python スパンをどこに送るか、CLI スパンをどこに送るか、Application Insights と Foundry Portal が正しく描画できるよう属性をどう言い換えるか。

### 3.1 Python ラッパースパンを Application Insights に送る

Application Insights が OpenTelemetry データを取り込む正式経路は **Azure Monitor OpenTelemetry Distro**（Microsoft 配布版）である。Microsoft Learn は Python 用の「one-stop-shop」としてこの distro を推奨し、より細かい制御が必要な場合は基盤の **Azure Monitor OpenTelemetry Exporter** を直接使う方法も案内している。Cayenne は既に独自の tracer provider を持つため、もっとも素直な実装は **Azure Monitor exporter を既存の provider に追加の batch span processor として取り付ける** ことであり、接続文字列は引数で渡すか、標準環境変数 `APPLICATIONINSIGHTS_CONNECTION_STRING` から自動取得させる。

この exporter が動き始めると、Python ラッパースパン（親・子の両方）はそのまま Application Insights リソースに送信される。親スパンは `requests` テーブル、子スパンは `dependencies` テーブルに格納され、すべての span attribute は `customDimensions` JSON 列に展開される。Microsoft Learn の「Add and modify OpenTelemetry」ガイドにこのマッピングが明記されている。

### 3.2 CLI 側スパンの取り扱い

ここが唯一注意が必要なアーキテクチャ判断となる。Copilot CLI は OpenTelemetry データを **HTTP / JSON エンコーディングのみ** で送信する。Copilot CLI のトラッキング Issue #2934 が「標準環境変数 `OTEL_EXPORTER_OTLP_PROTOCOL` は黙って無視される」「受け付ける exporter type は `otlp-http`（JSON）か `file` のみ」と明記している。一方、Application Insights のネイティブ OTLP 取り込みは **HTTP / Protobuf + Microsoft Entra 認証** を要求する。両者は直接互換性がない。

実用的な選択肢は 3 つ:

| 選択肢 | 内容 | トレードオフ |
|---|---|---|
| CLI スパンを送らない | Copilot CLI の exporter を無効のまま（現状デフォルト）にし、Python ラッパースパンに依存する。代わりに `ASSISTANT_USAGE` の未使用フィールド（response model、コスト、duration、cache-write トークン、API 呼び出し ID）を Python span に追加する | 依存関係が最小。CLI スパンの親子構造と CLI 専用属性 2 種（agent ID、turn count）が失われる。意味のあるメトリクスはすべて SDK イベント由来なので維持される |
| OpenTelemetry Collector で中継 | OpenTelemetry Collector の contrib distribution を Cayenne の隣で動かし、Copilot CLI からポート 4318 で OTLP/HTTP を受信、Azure Monitor exporter で Application Insights へ再エクスポートする。Microsoft の「Monitor AI coding agents with Grafana」ガイドが Copilot 系エージェントに対してまさにこの構成を文書化している | フルフィデリティ。CLI の親子構造まで含めて完全再現。インフラコンポーネントが 1 つ増える |
| JSONL を後処理でアップロード | CLI には引き続き `traces.jsonl` を書かせ、ワークフロー終了後に小規模なバッチジョブで Application Insights にアップロードする | リアルタイム可視性は得られないが、追加の常時稼働インフラは不要 |

業務上の用途では、選択肢 1 で十分。Cayenne が実際に可視化したいデータ（input / output / model / トークン / コスト / duration）は `ASSISTANT_USAGE` イベント経由で Python 側に揃っているため、有用なフィールドをラッパースパンへミラーした時点で CLI スパンは冗長になる。

### 3.3 Langfuse 専用属性を Application Insights 向け属性に置き換える

Application Insights は未知の属性を `customDimensions` の文字列として保存するので、Langfuse 属性のままでも取り込みはされる。しかし Foundry Portal の Observability ビュー等のリッチ UI は機能しない。Foundry Portal の「Add client-side tracing to Foundry agents」記事および OpenTelemetry GenAI Semantic Conventions が認識する正式属性に揃えるのが推奨。

属性置換マッピング:

| 現状の属性 | 置換先 | 根拠 |
|---|---|---|
| `langfuse.trace.name` | span 名そのもの（必要に応じ `gen_ai.operation.name` も併用） | Application Insights は span 名をそのまま表示する。Foundry Portal は `gen_ai.operation.name` を参照する |
| `langfuse.trace.input` / `langfuse.trace.output` | `gen_ai.input.messages` / `gen_ai.output.messages`（コンテンツ記録の opt-in 必須） | Foundry Portal、Microsoft GenAI tracing experience、OpenTelemetry GenAI Semantic Conventions すべてがこの属性名で一致 |
| `langfuse.observation.type=generation` | 削除 | Foundry Portal は `gen_ai.*` 属性の有無で Generation を分類する。明示的な type マーカーは不要 |
| `langfuse.observation.input` / `langfuse.observation.output` | `gen_ai.input.messages` / `gen_ai.output.messages` | LLM ステップ単位でも上と同じ |
| `gen_ai.request.model` | 同名のまま | 既に標準準拠 |
| `gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens` / `gen_ai.usage.cache_read.input_tokens` | 同名のまま | 既に標準準拠 |
| 現状未使用の `ASSISTANT_USAGE` フィールド（cache-write トークン、response model、コスト、duration、API 呼び出し ID） | `gen_ai.usage.cache_write.input_tokens` / `gen_ai.response.model` / `github.copilot.cost` / `github.copilot.server_duration` / `github.copilot.api_call_id` のような新規属性 | 選択肢 1 で CLI スパンを落とす際の補完となる |

実務上の注意:

1. Microsoft ドキュメントによれば、Foundry Portal が input / output コンテンツを表示するには **2 つの環境変数** が必要: `AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true` および `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`。これらが無いとトレースサブシステムが span を出さなかったり、メッセージ内容が省略されたりする。
2. Application Insights は属性ごとにサイズ上限を持つ: 歴史的には 8 KB だったが、Azure SDK の Pull Request #44684 で **64 KB へ拡張済み**。これを超えるプロンプトはトランケート、要約、または span event（`gen_ai.content.prompt` / `gen_ai.content.completion`）への退避が必要。

### 3.4 ローカル JSONL ファイルの扱い

自作 JSON Lines exporter は実行ごとのフェイルセーフなローカル記録として依然有用。**そのまま残す**。置換が必要なのは Langfuse 向け OTLP HTTP exporter のみで、上記 3.1 の Azure Monitor exporter に差し替える。

### 3.5 新トポロジーでのトレースコンテキスト伝搬

Copilot SDK が自動で行う W3C トレースコンテキスト伝搬は、CLI のスパンを export するか否かに関わらず動作し続ける。trace ID は引き続き Python span と共有される。**したがって、選択肢 1（CLI スパン全廃）でもラッパースパンと関連 Application Insights レコードはすべて単一の `operation_Id` を共有し、end-to-end の相関が保たれる。**

---

## 4. カバレッジ・サマリー

現在トレースしている各情報を、移行先スタックでの再現可否と対応付けた総括表:

| 現状トレースしている情報 | 「Copilot SDK + OpenTelemetry + Application Insights のみ」でカバー可能か | Application Insights 上の格納先 |
|---|---|---|
| ワークフロー単位の span 名と timestamp | はい、同じ | `requests` テーブル |
| ワークフローの入出力ペイロード | はい、`gen_ai.input.messages` / `gen_ai.output.messages` 経由 | request の `customDimensions` |
| LLM ステップ単位の span 名と timestamp | はい、同じ | `dependencies` テーブル |
| LLM ステップのプロンプトと構造化応答 | はい、`gen_ai.input.messages` / `gen_ai.output.messages` 経由 | dependency の `customDimensions` |
| Request model | はい、`gen_ai.request.model` 経由 | `customDimensions` |
| 入力・出力・cache-read トークン数 | はい、標準 `gen_ai.usage.*` 属性のまま | `customDimensions` |
| Cache-write トークン、response model、コスト、duration、API 呼び出し ID | はい、未使用の `ASSISTANT_USAGE` フィールドをラッパースパンへ反映すれば取得可能 | `customDimensions` |
| CLI 親子スパン構造（`invoke_agent` → `chat`） | 選択肢 2（Collector 中継）の場合のみ。選択肢 1 では単一ラッパースパンに集約されるが、メトリクス自体は一切失われない | `dependencies` チェーン（選択肢 2 のみ） |
| CLI 専用の agent ID と turn count | 選択肢 1 では失われる。選択肢 2 では保持 | n/a または `customDimensions`（選択肢 2） |
| ローカル JSONL バックアップ | はい、変更なし | n/a — ディスクに書き出される |
| Python と CLI 間の end-to-end トレース相関 | はい、Copilot SDK が選択肢に関わらず W3C コンテキストを伝搬 | 同一 `operation_Id` を共有 |
| LLM の「思考プロセス」を表す JSON 内 `justification` フィールド | はい、JSON 出力全体が `gen_ai.output.messages` に保存されるため自動的にカバー | `customDimensions` |
| GPT-5.4 の reasoning トークン使用量 | `ASSISTANT_USAGE` イベントが返す場合は可能。OpenTelemetry GenAI 仕様も `gen_ai.usage.reasoning_tokens` を予約 | 追加すれば `customDimensions` |

結論ははっきりしている: **Cayenne が現在トレースしているすべての観測可能な情報は、Copilot SDK + OpenTelemetry + Application Insights スタックへ移植可能**。最も軽量な構成（Collector なし）でも本当に失われるのは CLI 内部の agent ID と turn count の 2 点だけで、いずれも Cayenne のワークフロー解析にとって運用上の価値は低い。

---

## 5. 必要なセットアップ手順

移行は以下の独立した作業から成る。業務ロジックの変更は不要。

1. **Application Insights のプロビジョニング**: Azure Portal で Application Insights リソースを作成し、接続文字列を取得する。Foundry Portal でワークフローを可視化したい場合は、Foundry プロジェクトの Observability タブから Application Insights をリンクする。Microsoft Learn の「Set up tracing in Microsoft Foundry」記事に両ステップが文書化されている。
2. **Microsoft の Python ディストリビューションのインストール**: `azure-monitor-opentelemetry`（ワンライナー distro）または `azure-monitor-opentelemetry-exporter`（低レベル exporter）のいずれかをプロジェクト依存に追加する。各パッケージの公式 README に接続パラメータ（最重要なのは接続文字列とオプションの `ApplicationInsightsSampler`）の説明がある。
3. **環境変数の設定**: 手順 1 で取得した値を `APPLICATIONINSIGHTS_CONNECTION_STRING` に設定。Foundry Portal で GenAI サーフェスを認識させるため `AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true` を設定。メッセージコンテンツを永続化したい場合のみ（PII レビュー前提で）`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` を設定する。
4. **Cayenne の tracer provider の調整**: `telemetry.py` の Langfuse 向け OTLP HTTP exporter を Azure Monitor exporter に置き換え、新 exporter の span processor を simple variant から batch variant に切り替える。Microsoft も OpenTelemetry SDK も、本番で HTTP exporter を使う際は batching を推奨している。
5. **Span 属性の言い換え**: `langfuse.trace.input` / `langfuse.trace.output` / `langfuse.observation.input` / `langfuse.observation.output` を `gen_ai.input.messages` / `gen_ai.output.messages` に置換し、明示的な `langfuse.observation.type=generation` フラグは削除。さらに未使用の `ASSISTANT_USAGE` フィールド（response model、cache-write トークン、コスト、duration、API 呼び出し ID）を、対応する `gen_ai.*` および `github.copilot.*` 属性名で追加する。正式な属性名は OpenTelemetry GenAI 仕様に従う。
6. **CLI スパンの方針決定**: (a) Copilot CLI exporter を無効のままにして Python 側スパンに依存する、(b) OpenTelemetry Collector contrib を稼働させて Copilot CLI から送信させる、(c) JSONL ファイルを残して後処理するの 3 択。(b) を選ぶ場合は Microsoft の「Monitor AI coding agents with Grafana」記事が end-to-end の Collector トポロジーを文書化している。
7. **Foundry Portal での確認**: ワークフロー実行後、文書化された 2〜5 分の取り込み遅延を待ってから、Observability → Traces で workflow span が表示されること、各 LLM ステップが Generation observation として描画されること、（コンテンツ記録が有効な場合は）input / output コンテンツが見えることを確認する。

---

## 6. 公式ドキュメントのエビデンス

| トピック | 出典 | 確認できる内容 |
|---|---|---|
| Copilot SDK のテレメトリオプション | <https://docs.github.com/en/copilot/how-tos/copilot-sdk/observability/opentelemetry> および <https://github.com/github/copilot-sdk/blob/main/docs/observability/opentelemetry.md> | `TelemetryConfig` の全フィールド（exporter type、OTLP endpoint、file path、source name、capture-content フラグ）と W3C トレースコンテキスト伝搬の挙動 |
| Copilot CLI のプロトコル制限 | <https://github.com/github/copilot-cli/issues/2934> | "Copilot CLI's OpenTelemetry support … only exports OTLP over HTTP as `application/json`. The standard `OTEL_EXPORTER_OTLP_PROTOCOL` env var is silently ignored." |
| Azure Monitor OpenTelemetry Distro for Python | <https://learn.microsoft.com/en-us/python/api/overview/azure/monitor-opentelemetry-readme?view=azure-python> および <https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/monitor/azure-monitor-opentelemetry/README.md> | 推奨されるワンライナーセットアップ、接続文字列の扱い、`APPLICATIONINSIGHTS_CONNECTION_STRING` 環境変数からの自動取得 |
| Azure Monitor OpenTelemetry Exporter（低レベル） | <https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/monitor/azure-monitor-opentelemetry-exporter/README.md> | trace exporter の直接利用と `ApplicationInsightsSampler` の推奨 |
| OpenTelemetry スパンと Application Insights テーブルのマッピング | <https://learn.microsoft.com/en-us/azure/azure-monitor/app/opentelemetry-add-modify> | span 属性が `customDimensions` に流れること、属性の追加・変更方法 |
| カスタムプロパティのサイズ拡張（8 KB → 64 KB） | <https://github.com/Azure/azure-sdk-for-python/pull/44684> | "Increase size of custom properties for Span/LogRecords to 64kb" |
| Foundry Portal クライアントサイドトレース | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-client-side> | `AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true` と `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` の両方が必須。トラブルシューティング欄でメッセージ内容欠落・スパン欠落の解決法を明記 |
| Foundry Portal トレースセットアップ | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-setup> | Foundry プロジェクトから Application Insights をリンクする方法、2〜5 分の取り込み遅延、ロール要件 |
| OpenTelemetry GenAI Semantic Conventions | <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/> | 正式な span 名 `{gen_ai.operation.name} {gen_ai.request.model}`、message-content の opt-in ポリシー、reasoning トークン属性の予約 |
| OpenTelemetry GenAI Azure AI Inference 拡張 | <https://opentelemetry.io/docs/specs/semconv/gen-ai/azure-ai-inference/> | `gen_ai.provider.name = azure.ai.inference` の定義と Azure 固有のオーバーライド |
| Azure Monitor へのネイティブ OTLP 取り込み | <https://learn.microsoft.com/en-us/azure/azure-monitor/containers/opentelemetry-protocol-ingestion> | ネイティブ OTLP 取り込みは HTTP/Protobuf + Microsoft Entra 認証必須。Copilot CLI の HTTP/JSON exporter には Collector ブリッジが必要な根拠 |
| Application Insights 経由で AI コーディングエージェントを Grafana から監視 | <https://learn.microsoft.com/en-us/azure/managed-grafana/grafana-opentelemetry-app-insights> | Copilot/Claude/OpenClaw → OpenTelemetry Collector → Azure Monitor exporter → Application Insights という参照アーキテクチャと、contrib distribution を使う根拠 |
| Langfuse OpenTelemetry マッピング（現状の構成と比較するための文脈） | <https://langfuse.com/docs/integrations/opentelemetry> | Langfuse が `gen_ai.request.model` から Generation observation type を選ぶこと、`langfuse.observation.input` / `langfuse.observation.output` から input/output ペインをレンダリングすることを確認。Cayenne で独自属性が使われている理由の説明 |

これらの出典は、上記で示したアーキテクチャ判断および設定値のすべてを集約的に裏付けている。
