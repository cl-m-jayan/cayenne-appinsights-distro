# Telemetry Notes

このドキュメントは、OpenTelemetry 連携まわりの現在の実装と、将来変更が入りやすいポイントをまとめたメモです。README には利用者向けの最小情報だけを残し、このファイルには実装者向けの前提を集約します。

## 現在の構成

- `main.py`
  - `prepare_run_artifacts()` でバッチ出力先を確定する
  - `setup_telemetry()` で Python 側の `TracerProvider` を初期化する
  - `build_subprocess_telemetry_config()` で Copilot CLI サブプロセス向け telemetry 設定を作る（デフォルト無効）
- `src/cayenne_workflow/telemetry.py`
  - `setup_telemetry(trace_path)` が `TracerProvider` を作成する
  - `JsonlFileExporter` を `SimpleSpanProcessor` に登録する（Python 側スパンのローカル記録）
  - `OTLP_ENDPOINT` が設定されていれば OTLP HTTP エクスポーターを追加する（Langfuse 等への送信）
  - `build_subprocess_telemetry_config(trace_path)` が CLI 側の file exporter 設定を返す（`CAYENNE_CLI_FILE_EXPORT=true` 時のみ有効）
- `src/cayenne_workflow/workflow.py`
  - `run_workflow()` が要求単位の親スパン（trace）を開始し、`langfuse.trace.*` 属性で入出力を記録する
  - `_run_step()` が各 LLM ステップを `langfuse.observation.*` 属性付きの子スパン（generation）として記録する
  - `UsageCapture` が `ASSISTANT_USAGE` イベント経由でトークン使用量をキャプチャする
- `src/cayenne_workflow/utils/jsonl_exporter.py`
  - Python 側スパンを CLI 互換の JSONL 形式で `traces.jsonl` に追記する

## データの流れ

1. `prepare_run_artifacts()` が `output/{timestamp}_{input_stem}/` を作成し、`trace_path` を決める。
2. `setup_telemetry(trace_path)` が Python 側のトレース出力先を初期化する。
3. `OTLP_ENDPOINT` が設定されていれば、Langfuse 等の OTLP エンドポイントにもスパンを送信する。
4. `workflow.py` の `tracer.start_as_current_span()` により、要求単位の親スパンと各ステップの子スパンが同一トレースにまとまる。
5. Python 側スパンは `traces.jsonl` に出力される。CLI 側は `CAYENNE_CLI_FILE_EXPORT=true` 時のみ同じファイルに出力。

## エクスポーター構成

| 送信先 | プロトコル | 用途 |
|---|---|---|
| `traces.jsonl` (Python) | JSONL file | ローカル記録（常時有効） |
| `traces.jsonl` (CLI) | JSONL file | ローカル記録（`CAYENNE_CLI_FILE_EXPORT=true` 時のみ） |
| Langfuse / OTLP 互換サーバー | OTLP HTTP | 可視化（`OTLP_ENDPOINT` 設定時のみ） |

## 記録している内容

### Trace レベル（`run_workflow` の親スパン）

- スパン名: `workflow {id}`
- `langfuse.trace.name`: トレース表示名
- `langfuse.trace.input`: 要求の入力データ（requirement, info, id）
- `langfuse.trace.output`: ワークフロー結果

### Generation レベル（`_run_step` の子スパン）

各 LLM ステップ（要求分析、プロセス要求分類、適合性判定）に対して:

- `langfuse.observation.type`: `"generation"`
- `langfuse.observation.input`: プロンプト全文
- `langfuse.observation.output`: LLM レスポンス（JSON）
- `gen_ai.request.model`: 使用モデル
- `gen_ai.usage.input_tokens`: 入力トークン数
- `gen_ai.usage.output_tokens`: 出力トークン数
- `gen_ai.usage.cache_read.input_tokens`: キャッシュ読み取りトークン数

## 環境変数

| 環境変数 | 用途 | デフォルト |
|---|---|---|
| `OTLP_ENDPOINT` | OTLP HTTP エンドポイント URL | 未設定（OTLP 無効） |
| `OTEL_EXPORTER_OTLP_HEADERS` | OTLP 認証ヘッダー（Langfuse: `Authorization=Basic <base64>` 等） | 未設定 |
| `CAYENNE_CLI_FILE_EXPORT` | CLI 側 file export の有効化 | `false`（無効） |
| `AZURE_OPENAI_ENDPOINT` | Azure OpenAI エンドポイント（BYOK 必須） | — |
| `AZURE_OPENAI_API_KEY` | Azure OpenAI API キー（BYOK 必須） | — |

### Langfuse 接続設定例

```
OTLP_ENDPOINT=https://cloud.langfuse.com/api/public/otel
OTEL_EXPORTER_OTLP_HEADERS=Authorization=Basic <base64(public_key:secret_key)>
```

## 変更が入りやすいポイント

### 1. OTLP 送信先の増減

送信先の追加や認証方式の変更は、まず `src/cayenne_workflow/telemetry.py` を変更対象として考える。

### 2. Copilot CLI 側 telemetry 設定

CLI 側の telemetry 設定は `build_subprocess_telemetry_config()` に集約している。

### 3. スパンに記録する attribute

Langfuse 属性や span 名を変える場合は `_run_step` と `run_workflow` 内の `set_attribute` 呼び出しが変更点になる。

### 4. ローカル出力スキーマ

`traces.jsonl` の JSON スキーマ互換は `src/cayenne_workflow/utils/jsonl_exporter.py` に依存する。

## 将来の Azure 移行メモ

現在は Langfuse を使用しているが、Azure Application Insights + Foundry Portal の GenAI トレース機能が成熟した時点で移行を検討する。移行時は `langfuse.*` 属性を Azure 互換の属性に変更する必要がある。変更箇所は `_run_step` と `run_workflow` 内の `set_attribute` 呼び出しに限定される。

## 更新ルール

- README には利用者向けの最小情報だけを残す
- telemetry の実装方針や変更ポイントはこのファイルに追記する
- 一時的な調査ログや障害対応メモはここに溜め込みすぎない
