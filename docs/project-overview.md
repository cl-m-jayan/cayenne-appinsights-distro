# プロジェクト概要: cayenne-github-workflow

## 1. プロジェクトの目的（何をするツールか）

**`cayenne-github-workflow`** は、車載電動コンプレッサ開発（Cayenne）向けの **要求分析バッチワークフロー** です。

- **入力**: RSP 形式の Excel ファイル（A〜C 列に `ID / Item Type / Requirement` を持つ顧客要求仕様書）
- **処理**: 各 Requirement 行を LLM で 5 ステップに分けて分析し、社内ナレッジベースと照合
- **出力**: 評価シート雛形（`評価シート_雛形.xlsx`）に分析結果を書き込んだ Excel ファイル

要するに、「お客さまから来た要求仕様 Excel を 1 行ずつ AI に読ませて、社内仕様書／設計書／プロセス文書と照らし合わせ、適合 / 矛盾 / 対象外 / 外部参照 / 判定不能 のいずれかを自動判定するツール」です。元々は Dify で作られていた `STL_small_要求分析ワークフロー_V2` を、GitHub Copilot SDK + Azure OpenAI BYOK で再実装したものです。

---

## 2. 技術スタック

### 言語・ランタイム
- **Python 3.11+**（`.python-version`、`pyproject.toml` で `>=3.11`）
- **uv**（依存解決・実行ランナー、`uv.lock` あり）
- ビルド: **hatchling**

### 主要ライブラリ（`pyproject.toml`）

| カテゴリ | ライブラリ | 用途 |
|---|---|---|
| LLM 呼び出し | `github-copilot-sdk[telemetry]>=0.2.0` | Copilot CLI をサブプロセス起動して LLM 推論 |
| LLM 基盤 | **Azure OpenAI（BYOK 必須）** | `gpt-4.1` / `gpt-5.4` を Copilot SDK 経由で利用 |
| ナレッジ検索 | `azure-search-documents` | Azure AI Search のハイブリッド検索（BM25＋ベクトル） |
| 観測性 | `opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http` | Langfuse 等 OTLP への送信 |
| データ処理 | `pandas`, `openpyxl` | Excel 入出力 |
| 設定・型 | `pyyaml`, `python-dotenv`, `pydantic>=2` | 設定ファイル／環境変数 |

### 外部サービス
- **GitHub Copilot CLI**（`copilot` コマンドが PATH 必須、Business / Enterprise プランのみ）
- **Azure OpenAI**（BYOK：`AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`）
- **Azure AI Search**（ナレッジ検索、未設定時はダミーデータにフォールバック）
- **Langfuse**（任意、OTLP 経由でトレース送信）

### セキュリティ方針
- 社外への情報流出防止のため、**Copilot Individual プランは禁止**
- BYOK（Azure OpenAI）が**起動時の必須チェック対象**で、未設定だと `ValueError` で実行拒否（`workflow.py: validate_byok_configuration`）

---

## 3. ディレクトリ構造

```
cayenne-github-workflow-main/
├── main.py                        # エントリポイント
├── config.yaml                    # 入出力先・列マッピング
├── 評価シート_雛形.xlsx            # 出力 Excel テンプレ
├── sample_input.json              # 単発実行サンプル
├── pyproject.toml / uv.lock       # 依存定義
├── docs/
│   ├── telemetry.md               # OTel/Langfuse 設計メモ
│   └── adr-telemetry-redesign.md  # トレース再設計の ADR
└── src/cayenne_workflow/
    ├── workflow.py                # 5ステップ・パイプライン本体
    ├── config_loader.py           # YAML → Config dataclass
    ├── requirements_processor.py  # Excel 読み込み＋章立て注釈
    ├── excel_writer.py            # 評価シートへの書き込み
    ├── run_artifacts.py           # 実行ごとの output ディレクトリ準備
    ├── telemetry.py               # OpenTelemetry セットアップ
    ├── prompts/
    │   ├── requirement_analyzer.py   # Step 1: 要求構文分解（ISO/IEC/IEEE 29148）
    │   ├── process_classifier.py     # Step 2: プロセス要求 True/False 分類
    │   └── determiner.py             # Step 5: 適合性判定
    ├── knowledge/
    │   ├── search.py              # Azure AI Search ハイブリッド検索
    │   └── dummy_data.py          # 環境変数未設定時のフォールバック
    └── utils/
        ├── parser.py              # ```json ... ``` ブロック抽出
        ├── merger.py              # 検索結果のマージ＋件数制限
        └── jsonl_exporter.py      # CLI 互換の OTel JSONL エクスポーター
```

---

## 4. ワークフローの中核ロジック

### バッチ実行フロー（`main.py`）

1. `.env` 読み込み → BYOK 必須チェック → `config.yaml` 読み込み
2. `output/{timestamp}_{stem}/` ディレクトリを作成し評価シート雛形をコピー
3. OTel TracerProvider を初期化（ローカル `traces.jsonl` ＋任意で OTLP 送信）
4. Excel から要求を読み込み、`Item Type == "Requirement"` の行だけ抽出
5. `CopilotClient`（Copilot CLI のサブプロセスラッパ）を起動
6. 1 件ずつ `run_workflow()` を呼び、結果を `results` に蓄積
7. 全件処理後、`write_results_to_excel()` で評価シートに書き込み

### 5 ステップ・パイプライン（`workflow.py`）

```mermaid
flowchart LR
  A[Step 1: 要求分析<br/>gpt-4.1] --> B[Step 2: プロセス分類<br/>gpt-4.1]
  B --> C[Step 3: 知識検索<br/>Azure AI Search]
  C --> D[Step 4: 結果マージ]
  D --> E[Step 5: 判定<br/>gpt-5.4 reasoning=high]
```

| Step | 役割 | モデル / 実装 |
|---|---|---|
| 1 | 要求文を ISO/IEC/IEEE 29148 に基づき `summary/modal/subject/action/object/condition/threshold/external_ref/domain/req_pattern/negation` に分解 | `gpt-4.1`、`prompts/requirement_analyzer.py` |
| 2 | プロセス要求か否か（True/False）の二値分類 | `gpt-4.1`、`prompts/process_classifier.py` |
| 3 | 各 `summary` を semantic_query としてカテゴリ別検索（spec=5, design=3, process=3 件） | `knowledge/search.py`（Azure AI Search、BM25+`VectorizableTextQuery`） |
| 4 | spec/design/process の結果を `merge_search_results` で統合（最大 14 件×3） | `utils/merger.py` |
| 5 | 要求とコンテキストを照合し `satisfied / conflict / not_relevant / external_reference / undeterminable` の 5 値で判定 | `gpt-5.4` + `reasoning_effort="high"`、`prompts/determiner.py` |

判定プロンプト（`determiner.py`）はプロセス要求かどうかで分岐し、プロセス要求の場合は **Reject ガイドライン照合**（A-SPICE 受審拒否、詳細設計開示拒否、ISO 21434 包括準拠拒否）が最優先で評価されます。

### Excel 入力の章立て注釈（`requirements_processor.py`）

`Heading` / `Information` / `Requirement` の 3 種別を読みつつ、`HEADING_ID_PATTERN = ^\d+(\.\d+)*$` で見出し階層を解析し、各 Requirement 行に対応する `header_info`（上位章のタイトルと Info を連結したテキスト）を付与します。これが LLM プロンプトの「背景情報」として渡されます。

### トレース（`telemetry.py` + `utils/jsonl_exporter.py`）

- 親スパン `workflow {id}` に `langfuse.trace.input/output` を付与
- 子スパン（各 LLM ステップ）に `langfuse.observation.type=generation`, `gen_ai.request.model`, `gen_ai.usage.*` を付与
- ローカルには CLI 互換の `traces.jsonl`、`OTLP_ENDPOINT` 設定時は Langfuse 等にも HTTP 送信
- 設計の経緯は `docs/adr-telemetry-redesign.md` に詳述

---

## 5. 出力フォーマット

`output/{YYYYMMDDHHmm}_{入力ファイル名}/{YYYYMMDDHHmm}_{入力ファイル名}.xlsx` に以下が出力されます（`config.yaml` の `column_mapping` で列番号を指定）。

| キー | 内容 |
|---|---|
| `id` | 要求 ID |
| `requirement` | 要求原文 |
| `info` | 章立て情報 |
| `translation` | Step 1 の各 `summary` を改行連結（疑似和訳） |
| `process_requirement` | `True` / `False` |
| `determination` | `satisfied` / `conflict` / `not_relevant` / `external_reference` / `undeterminable` |
| `reference` | 判定根拠の参照先 |
| `justification` | 判定理由（2〜3 文） |

同じディレクトリに `traces.jsonl` も出力されます。

---

## 6. 実行手順

### セットアップ
```bash
cd cayenne-github-workflow-main
uv sync
```

### `.env` 作成
```bash
cp .env.example .env
```

最低限必要な変数:
- `AZURE_SEARCH_SERVICE_ENDPOINT`, `AZURE_SEARCH_API_KEY`, `INDEX_NAME`（ナレッジ検索）
- `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`（BYOK 必須、未設定だと起動時に拒否）
- 任意: `OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS`（Langfuse トレース送信）

### 入力配置
- `input/` フォルダに対象 Excel を置く（A:ID, B:Item Type, C:Requirement の 3 列構造）
- `config.yaml` の `input_doc` をそのファイル名に書き換える

### 実行
```bash
uv run python main.py
# または別の設定ファイルを使う場合
uv run python main.py --config other_config.yaml
```

### 前提
- GitHub Copilot CLI が `copilot` コマンドで起動できること
- **Copilot Business / Enterprise プラン**（Individual は禁止）
- Python 3.11+

---

## 7. 設計上のポイント

1. **Copilot SDK 経由で LLM を呼ぶ実装**: `CopilotClient` がサブプロセスとして CLI を起動し、`session.send_and_wait(prompt)` で同期送受信。`UsageCapture` が `ASSISTANT_USAGE` イベントを購読してトークン使用量を span 属性に反映します（`workflow.py:61-82`）。
2. **BYOK の強制**: `_get_byok_provider()` が `AZURE_OPENAI_*` 変数の存在を毎回確認し、未設定なら例外。社外の Copilot サーバーへ要求文や社内ナレッジが流れないようにする暫定措置です。
3. **JSON パース失敗時のリトライ**: `_send_and_parse()` が最大 2 回までリトライし、失敗時はフォールバック値で続行（`workflow.py:85-108`）。
4. **Azure AI Search 未設定時のダミーフォールバック**: `knowledge/search.py` の `_get_env()` が `None` を返すと `dummy_data.py` の固定データを使い、開発環境での動作確認が可能。
5. **Langfuse 互換の OTel 属性**: ADR (`docs/adr-telemetry-redesign.md`) に記載のとおり、Copilot SDK が出す `gen_ai.input.messages` は Langfuse で表示できないため、独自に `langfuse.observation.input/output` を埋めて `GENERATION` として認識させています。

---

## 8. 参考の関連ファイル

- エントリポイント: `main.py`
- パイプライン: `src/cayenne_workflow/workflow.py`
- 設定読み込み: `src/cayenne_workflow/config_loader.py`
- 入力前処理: `src/cayenne_workflow/requirements_processor.py`
- 出力: `src/cayenne_workflow/excel_writer.py`
- 検索: `src/cayenne_workflow/knowledge/search.py`
- プロンプト: `src/cayenne_workflow/prompts/`（3 ファイル）
- テレメトリ詳細: `docs/telemetry.md`、`docs/adr-telemetry-redesign.md`
