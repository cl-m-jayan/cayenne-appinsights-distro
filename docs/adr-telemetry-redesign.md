# ADR: テレメトリ再設計 — Copilot SDK ワークフローのトレース方式

- **ステータス**: Accepted
- **日付**: 2026-04-03
- **関連ドキュメント**: [`telemetry-redesign-plan.md`](./telemetry-redesign-plan.md)

---

## コンテキスト

### 課題

cayenne-github-workflow は Copilot SDK 経由で LLM を呼び出す6ステップのパイプラインを実行する。
Dify ワークフロー時代は Langfuse 上で各ステップが **Generation**（model・トークン数・Input/Output 付き）として可視化されていたが、Copilot SDK 移行後はこの品質を再現できていない。

### Dify 時代のトレース構造（参照）

`trace-055e32b8-2e43-44a2-8859-5926356c4748.json` より:

```
Trace: workflow
  ├── 開始              (SPAN)
  ├── LLM翻訳器          (GENERATION, model=anthropic claude, 498 tokens)
  ├── LLM 要求分析        (GENERATION, model=anthropic claude, 2648 tokens)
  ├── LLM プロセス要求分類  (GENERATION, model=anthropic claude, 1450 tokens)
  ├── LLM クエリ生成       (GENERATION, model=anthropic claude, 1067 tokens)
  ├── クエリパース         (SPAN)
  ├── 知識検索 ...         (SPAN)
  ├── LLM 判定           (GENERATION, model=gpt-5.2, 36720 tokens)
  └── 終了              (SPAN)
```

特徴: フラット構造、日本語名、LLM ステップは GENERATION 型で Input/Output が Langfuse UI 上で見やすい。

### Copilot SDK が生成するスパンの問題

各 `send_and_wait` 呼び出しで CLI は2階層の OTel Span を生成する:

```
invoke_agent  (parent = Python側の親スパン)
└── chat {model}  (parent = invoke_agent)
```

これらのスパンは `gen_ai.request.model`、`gen_ai.usage.*` を持つが、Input/Output には `gen_ai.input.messages` / `gen_ai.output.messages`（OTel GenAI 新規約）を使用する。

**問題点:**

| 項目 | 詳細 |
|---|---|
| Input/Output が Langfuse で表示されない | `gen_ai.input.messages` / `gen_ai.output.messages` は Langfuse 未マッピング。`metadata.attributes` に埋没する |
| 1ステップに2つの Generation | `invoke_agent` と `chat` の両方が `gen_ai.request.model` を持ち、Langfuse が2つの GENERATION として認識 |
| ステップ名が汎用的 | `"invoke_agent"`, `"chat gpt-4.1"` のみ。業務上の意図が不明 |
| gRPC 非対応 | 現在の Python OTLP は gRPC だが、Langfuse は HTTP のみ対応 |

### OTel GenAI Semantic Conventions の成熟度

参照: https://opentelemetry.io/docs/specs/semconv/gen-ai/

Copilot SDK が使用する `gen_ai.input.messages` / `gen_ai.output.messages` を含む GenAI Semantic Conventions のステータスは **Development**（stable / experimental に到達していない）。

**`gen_ai.input.messages` / `gen_ai.output.messages` をネイティブに Input/Output として表示するツールは、調査範囲（Azure App Insights、Phoenix、Langfuse、Jaeger、Aspire Dashboard）では見つからなかった。** これは Langfuse 固有の問題ではなく、OTel GenAI エコシステム全体の課題。

### Langfuse の Observation 型

Langfuse は OTel Span を受信したとき、属性に基づき Observation 型を自動判定する:
- `gen_ai.request.model` が存在 → **GENERATION**（model・トークン数・コストの専用 UI）
- なければ → **SPAN**（汎用表示）

Copilot Client の各ステップで欲しいのは SPAN ではなく **GENERATION**。

### Langfuse OTLP Attribute Mapping

| Langfuse Field | マッピングされる OTel Attribute |
|---|---|
| `input` | `langfuse.observation.input` / `gen_ai.prompt` / `input.value` (OpenInference) |
| `output` | `langfuse.observation.output` / `gen_ai.completion` / `output.value` (OpenInference) |
| `model` | `gen_ai.request.model` |
| `usage` | `gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens` |

参照: https://langfuse.com/docs/integrations/opentelemetry

### Usage 情報の取得経路

Copilot SDK（`copilot` v0.2.0）の `session_events.py` を調査した結果:
- `send_and_wait()` は最後の `ASSISTANT_MESSAGE` イベントを返す（usage なし）
- Usage は **`ASSISTANT_USAGE`** イベント（`SessionEventType.ASSISTANT_USAGE`）として別途配信
- `session.on()` でキャプチャ可能: `input_tokens`, `output_tokens`, `cache_read_tokens`, `model`, `cost`, `duration`

### セッション共有時のトークン蓄積

Steps 1-3 で `session_analysis` を共有した場合の実測:

| ステップ | input_tokens | 会話蓄積量 |
|---|---|---|
| Step 1 (翻訳) | 10,608 | ベース |
| Step 2 (要求分析) | 12,114 | +1,506 |
| Step 3 (プロセス分類) | 13,529 | +2,921 |

各ステップは独立タスクのため不要な蓄積。プロバイダレベルの prompt caching はクロスセッションで機能する（実測で確認済み）。

---

## 検討した選択肢

### 属性名の選択

| 選択肢 | ツール中立性 | Langfuse での可読性 |
|---|---|---|
| **A. `langfuse.observation.*`** | △ Langfuse 固有 | ◎ 構造化 Input/Output |
| B. `gen_ai.prompt` / `gen_ai.completion`（旧規約） | ○ 広くサポート | ○ マッピング対応済み |
| C. `gen_ai.input.messages` / `gen_ai.output.messages`（新規約） | ◎ 最新標準 | ✗ 未マッピング |
| D. 抽象化レイヤーで切り替え | ◎ | ◎ 実装コスト増 |

### 全体方式

| 選択肢 | ツール中立性 | 表示品質 | 実装コスト | リアルタイム性 |
|---|---|---|---|---|
| **A. OTLP + `langfuse.*` 属性** | △ | ◎ | ○ | ◎ |
| B. OTLP + 標準属性のみ | ◎ | △ | ○ | ◎ |
| C. Langfuse SDK adapter | △ | ◎ | △ | ◎ |
| D. ポスト処理 (JSONL → Langfuse API) | △ | ◎ | △ | ✗ |

### トレースツール

| 選択肢 | GenAI 専用 UI | `gen_ai.input/output.messages` 対応 | Azure サポート | セルフホスト |
|---|---|---|---|---|
| **Langfuse（当面）** | ◎ | ✗（`langfuse.*` で代替） | ✗ | ○ |
| Azure App Insights + Foundry Portal | △ 未成熟 | △ 要検証 | ◎ | ✗ |
| Arize Phoenix | ◎ | △ 変換必要 | ✗ | ◎ |

### セッション分割

| 選択肢 | トレース可読性 | トークン効率 | レイテンシ |
|---|---|---|---|
| 現状維持（2セッション） | △ 会話履歴混入 | △ 蓄積あり | ○ |
| **ステップ単位（4セッション）** | ◎ 各ステップ独立 | ◎ 蓄積なし | △ +400-1000ms (全体の1-3%) |

---

## 決定

### 論点 1: CLI スパンは Langfuse に送らない

CLI が生成する `invoke_agent` / `chat` スパンを Langfuse に送ると、Input/Output が空の GENERATION が1ステップにつき2つ表示される。Python 側の wrapper span のみ送信する。

### 論点 2: `langfuse.observation.*` 属性を使用する

表示品質を優先し、`langfuse.observation.input` / `langfuse.observation.output` で Generation の Input/Output を設定する。`gen_ai.request.model` と `gen_ai.usage.*` は OTel 標準属性を使用する。

**却下した選択肢と理由:**
- `gen_ai.prompt` / `gen_ai.completion`（旧規約）: フォーマット互換性の検証コストがかかる。Langfuse に残るならメリットが薄い
- `gen_ai.input.messages` / `gen_ai.output.messages`（新規約）: どのツールもネイティブにマッピングしない
- 抽象化レイヤー: 当面 Langfuse で固定するため、過剰な設計

### 論点 3: ステップ単位にセッションを分割する（4セッション）

各 LLM ステップで独立したセッションを作成し、会話履歴の蓄積を排除する。プロバイダレベルの prompt caching はクロスセッションで機能するため、キャッシュの恩恵は維持される。レイテンシ増（+400-1000ms）はワークフロー全体（~30秒）の1-3%で許容範囲。

### 論点 4: `ASSISTANT_USAGE` イベント経由で usage を取得する

`session.on()` で `ASSISTANT_USAGE` イベントをキャプチャし、wrapper span に `gen_ai.usage.*` を設定する。実機検証で配信タイミングを確認する必要がある。

### 論点 5: エクスポーター構成

| 経路 | 方式 | 備考 |
|---|---|---|
| Python → Langfuse | OTLP **HTTP**（gRPC から変更） | 主要なテレメトリ経路 |
| Python → file | JsonlFileExporter（維持） | ローカルデバッグ用 fallback |
| CLI → file | **デフォルト無効**（オプトインで有効化可能） | 不要になるが念のため機能を維持 |

### 論点 6: OTLP + `langfuse.*` 属性を採用（= 案A）

```
Python 側                                CLI 側
═══════════════════                      ═══════════════════
wrapper span ("翻訳" 等)                  invoke_agent
├ langfuse.observation.type                └── chat {model}
│   = "generation"                           ↓
├ langfuse.observation.input              traces.jsonl (オプション)
├ langfuse.observation.output
├ gen_ai.request.model
├ gen_ai.usage.*
│
├──→ OTLP HTTP ──→ Langfuse
└──→ JSONL ──→ traces.jsonl
```

### 論点 7: 当面 Langfuse を継続する

GenAI 専用 UI の成熟度で Langfuse が現時点で最も優位。Azure Application Insights + Foundry Portal の GenAI トレース機能が成熟した時点で移行を検討する。

---

## 結果

### 正の結果

- **Dify と同等の表示品質**: 各ステップが GENERATION として model・tokens・Input/Output 付きで表示される
- **ワークフローの可読性向上**: `_run_step` ヘルパーにより、セッション管理・トレース・usage キャプチャが集約され、ワークフロー本体はステップの並びだけになる
- **トークン効率の改善**: セッション分割により不要な会話蓄積が排除される
- **Usage データのリアルタイム取得**: `ASSISTANT_USAGE` イベントにより、CLI の JSONL をパースせずに取得可能

### 負の結果

- **Langfuse への属性依存**: `langfuse.*` 属性を使用するため、ツール移行時に属性名の変更が必要。変更箇所は `_run_step` と `run_workflow` の `set_attribute` 呼び出しに限定される
- **セッション作成のレイテンシ増**: +400-1000ms（全体の1-3%）。許容範囲と判断
- **`ASSISTANT_USAGE` の配信タイミング未検証**: 実機で確認が必要。未着時は usage なしで span を閉じる（graceful degradation）

### 将来の移行パス

Azure Application Insights + Foundry Portal への移行時:
1. `langfuse.observation.*` 属性を Azure 互換の属性（または成熟した `gen_ai.*` 標準属性）に置き換え
2. OTLP エンドポイントを Application Insights に変更
3. 変更箇所は `_run_step` / `run_workflow` 内の `set_attribute` と `telemetry.py` のエクスポーター設定に限定

---

## 調査の詳細

以降は本 ADR の判断を支える調査データ。

### A. Copilot Client スパンの属性一覧

`output/202604020854_sample_input/traces.jsonl` の分析結果。

| Attribute | 説明 | invoke_agent | chat |
|---|---|---|---|
| `gen_ai.operation.name` | 操作種別 | `"invoke_agent"` | `"chat"` |
| `gen_ai.request.model` | リクエストモデル | ✅ | ✅ |
| `gen_ai.response.model` | レスポンスモデル | ✅ | ✅ |
| `gen_ai.input.messages` | 入力メッセージ全文 (JSON文字列) | ✅ | ✅ |
| `gen_ai.output.messages` | 出力メッセージ全文 (JSON文字列) | ✅ | ✅ |
| `gen_ai.usage.input_tokens` | 入力トークン数 | ✅ | ✅ |
| `gen_ai.usage.output_tokens` | 出力トークン数 | ✅ | ✅ |
| `gen_ai.usage.cache_read.input_tokens` | キャッシュ読み取りトークン | - | ✅ |
| `gen_ai.conversation.id` | セッション/会話 ID | ✅ | ✅ |
| `gen_ai.agent.id` | エージェント ID | ✅ | - |
| `github.copilot.turn_count` | ターン数 | ✅ | - |
| `github.copilot.server_duration` | サーバー処理時間 | - | ✅ |
| `github.copilot.cost` | コスト | - | ✅ |

`invoke_agent` と `chat` は `gen_ai.input/output.messages` がほぼ同一内容で重複。W3C trace context 伝搬は自動で機能。

### B. Copilot SDK TelemetryConfig

参照: https://github.com/github/copilot-sdk/blob/main/docs/observability/opentelemetry.md

| オプション | Python キー | 説明 |
|---|---|---|
| OTLP endpoint | `otlp_endpoint` | OTLP HTTP エンドポイント URL |
| File path | `file_path` | JSONL ファイル出力パス |
| Exporter type | `exporter_type` | `"otlp-http"` or `"file"` |
| Source name | `source_name` | instrumentation scope 名 |
| Capture content | `capture_content` | メッセージ内容のキャプチャ有無 |

Python では `tracer.start_as_current_span()` で W3C trace context が CLI に自動伝搬される。

### C. `ASSISTANT_USAGE` イベントの Data フィールド

| フィールド | 型 | 説明 |
|---|---|---|
| `input_tokens` | `float \| None` | 入力トークン数 |
| `output_tokens` | `float \| None` | 出力トークン数 |
| `cache_read_tokens` | `float \| None` | キャッシュ読み取りトークン |
| `cache_write_tokens` | `float \| None` | キャッシュ書き込みトークン |
| `model` | `str \| None` | モデル識別子 |
| `cost` | `float \| None` | モデル乗数コスト |
| `duration` | `float \| None` | API 呼び出し時間（ms） |
| `copilot_usage` | `CopilotUsage \| None` | 詳細課金情報（token_details, total_nano_aiu） |
| `api_call_id` | `str \| None` | API 呼び出し識別子 |

### D. Langfuse で利用可能な属性名

| 用途 | 属性名 |
|---|---|
| Observation type | `langfuse.observation.type`: `"span"` / `"generation"` / `"event"` |
| Observation input | `langfuse.observation.input`: `(JSON) string` |
| Observation output | `langfuse.observation.output`: `(JSON) string` |
| Model name | `langfuse.observation.model.name` or `gen_ai.request.model` |
| Usage | `gen_ai.usage.*` |
| Trace name | `langfuse.trace.name`: `string` |
| Trace input | `langfuse.trace.input`: `string` |
| Trace output | `langfuse.trace.output`: `string` |
| User ID | `langfuse.user.id`: `string` |
| Session ID | `langfuse.session.id`: `string` |
| Tags | `langfuse.trace.tags`: `string[]` |

### E. セッション共有時のトークン蓄積（詳細データ）

#### Request 1 (traceId: 74e707...)

| ステップ | input_tokens | cache_read | cache率 | 会話蓄積量 |
|---|---|---|---|---|
| Step 1 (翻訳) | 10,608 | 0 | 0% | ベース |
| Step 2 (要求分析) | 12,114 | 10,752 | 89% | +1,506 |
| Step 3 (プロセス分類) | 13,529 | 12,288 | 91% | +2,921 |
| Step 6 (判定, 別セッション) | 48,428 | 0 | 0% | 別セッション |

#### Request 2 (traceId: e6e566...)

| ステップ | input_tokens | cache_read | cache率 | 備考 |
|---|---|---|---|---|
| Step 1 (翻訳) | 10,601 | 4,736 | 45% | クロスリクエストキャッシュ |
| Step 2 (要求分析) | 12,104 | 0 | 0% | キャッシュミス |
| Step 3 (プロセス分類) | 13,536 | 12,288 | 91% | - |

### F. ツール比較（詳細）

| ツール | `gen_ai.input/output.messages` 対応 | GenAI 専用 UI | セルフホスト | Azure サポート | 備考 |
|---|---|---|---|---|---|
| **Azure App Insights + Foundry Portal** | △ 同じ MS エコシステムだが UI 成熟度は要検証 | △ あるが未成熟 | ✗ Azure のみ | ◎ 公式 | `opentelemetry-instrumentation-openai-v2` と同じ `gen_ai.*` 属性体系 |
| **Arize Phoenix** | △ ネイティブは OpenInference。変換レイヤーあり | ◎ 最も成熟 | ◎ Docker 1コンテナ | ✗ | LLM observability で最もメジャーな OSS |
| **Langfuse** | ✗ 未マッピング（`gen_ai.prompt`/`gen_ai.completion` は対応） | ◎ | ○ Docker Compose | ✗ | OTLP 受信対応、GENERATION 自動認識あり |
| **Jaeger / Grafana Tempo** | △ attribute として表示のみ | ✗ | ◎ | △ ホスト可能 | 汎用 OTel ビューア |
| **Aspire Dashboard** | △ attribute として表示のみ | ✗ | ◎ 超軽量 | ○ MS 製 | VS Code AI Toolkit のローカルトレースにも利用 |
