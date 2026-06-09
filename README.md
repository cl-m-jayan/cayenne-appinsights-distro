# 要求分析ワークフロー

入力 Excel（RSP 形式）の要求を1行ずつ自動分析し、結果を評価シート（Excel）に出力するバッチツールです。

## 前提条件

- Python 3.11+
- [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/set-up/install-copilot-cli) がインストール済みで `copilot` コマンドが PATH に通っていること
- **GitHub Copilot Business または Enterprise** サブスクリプション、および **Azure OpenAI の BYOK 設定**。社外の GitHub Copilot 利用時の情報流出リスクを避ける当面の暫定措置として、本ワークフローでは BYOK を必須化しています。Individual（個人）プランでの利用は禁止です（後述「[Copilot プランとデータプライバシー](#copilot-プランとデータプライバシー)」を参照）
- [uv](https://docs.astral.sh/uv/) 推奨

## セットアップ

```bash
cd cayenne-github-workflow

uv sync
```

## 使い方

### 1. `.env` を設定する

`.env.example` をコピーして `.env` を作成し、各値を設定してください。
```bash
cp .env.example .env
```

| 変数名 | 必須 | 説明 |
|--------|------|------|
| `AZURE_SEARCH_SERVICE_ENDPOINT` | 必須 | Azure AI Search のエンドポイント URL |
| `AZURE_SEARCH_API_KEY` | 必須 | Azure AI Search の API キー（クエリキー） |
| `INDEX_NAME` | 必須 | 検索対象のインデックス名 |
| `AZURE_OPENAI_ENDPOINT` | 必須 | Azure OpenAI のエンドポイント URL（BYOK 用） |
| `AZURE_OPENAI_API_KEY` | 必須 | Azure OpenAI の API キー（BYOK 用） |
| `OTLP_ENDPOINT` | 任意 | OTLP HTTP エンドポイント URL（トレース送信用） |
| `OTEL_EXPORTER_OTLP_HEADERS` | 任意 | OTLP 認証ヘッダー（`OTLP_ENDPOINT` 設定時に必要） |

### 2. 入力 Excel を配置する

`input/` フォルダに分析対象の Excel ファイルを置いてください。Excel は A〜C 列に以下の構造を持つ RSP 形式を想定しています。

| A列 (ID) | B列 (Item Type) | C列 (Requirement) |
|---|---|---|
|  | Heading | 1 General Requirements |
|  | Information | This chapter defines general ... |
| REQ-001 | Requirement | The system shall provide ... |

#### Item Type 列の値
- **Heading** 行: 章立て（章番号＋タイトル）
- **Information** 行: 章の補足説明
- **Requirement** 行: 分析対象の要求（この行だけがワークフローで処理されます）

### 3. `config.yaml` を編集する

```yaml
input_doc: sample_input.xlsx    # input/ に置いたファイル名
input_sheet: Sheet1             # 読み込むシート名
input_directory: ./input
output_directory: ./output
template_path: ./評価シート_雛形.xlsx
shuffle_results: false
column_mapping:
  id: 1
  requirement: 2
  info: 3
  translation: 4
  process_requirement: 5
  determination: 6
  reference: 7
  justification: 8
```

通常は `input_doc` を変更するだけで実行できます。

### 4. 実行する

```bash
uv run python main.py
```

進捗がログに表示されます。

```
[1/3] ID=REQ-001 を処理中...
[2/3] ID=REQ-002 を処理中...
[3/3] ID=REQ-003 を処理中...
完了: 3 件の結果を output/202603231030_sample_input.xlsx に出力しました
```

### 5. 結果を確認する

`output/` フォルダに `{タイムスタンプ}_{入力ファイル名}.xlsx` として結果が出力されます。評価シート雛形のヘッダーに対応する列に、以下の分析結果が書き込まれます。

| 出力フィールド | 説明 |
|---|---|
| `id` | 要求ID |
| `requirement` | 要求文（原文） |
| `info` | 章立て情報 |
| `translation` | 要求分析で得た各 `summary` を改行で連結した和訳相当（評価シートの和訳列へ出力） |
| `process_requirement` | プロセス要求かどうか |
| **`determination`** | 適合性判定（**satisfied** / **conflict** / **not_relevant** / **external_reference** / **undeterminable**） |
| **`reference`** | 判定根拠の参照先 |
| **`justification`** | 判定理由 |

## 全体の構成

| 機能 | 説明 | 参照 |
|------|------|------|
| エントリポイント | プロセスの起動と実行制御 | [main.py](main.py) |
| 初期化 | 実行に必要な設定を読み込み、結果の保存先と記録の準備を整える | [run_artifacts.py](src/cayenne_workflow/run_artifacts.py), [telemetry.py](src/cayenne_workflow/telemetry.py) |
| 前処理 | 入力ファイルを読み込み、周辺の文脈を補いながら、分析対象の要求を取り出す | [requirements_processor.py](src/cayenne_workflow/requirements_processor.py) |
| ワークフロー実行 | 分析対象の要求を 1 件ずつ順番に渡し、要求分析の流れを実行する | [workflow.py](src/cayenne_workflow/workflow.py) |
| 結果出力 | 分析結果を評価シートに書き込み、実行結果として保存する | [excel_writer.py](src/cayenne_workflow/excel_writer.py), [run_artifacts.py](src/cayenne_workflow/run_artifacts.py) |

## ワークフローの処理ステップ

上記の「ワークフロー実行」で 1 件ずつ渡された要求は、以下の 5 ステップで順次処理されます。  
詳細は [`workflow.py`](src/cayenne_workflow/workflow.py) を参照してください。

```mermaid
flowchart LR
  step1["Step 1: 要求分析"]
  step2["Step 2: プロセス分類"]
  step3["Step 3: 知識検索"]
  step4["Step 4: 結果マージ"]
  step5["Step 5: 判定"]

  step1 --> step2 --> step3 --> step4 --> step5
```
| ステップ | 説明 | 参照 |
|------|------|------|
| Step 1: 要求分析 | 要求文を構成要素に分解する | [requirement_analyzer.py](src/cayenne_workflow/prompts/requirement_analyzer.py) |
| Step 2: プロセス分類 | プロセス要求か否かを判定する | [process_classifier.py](src/cayenne_workflow/prompts/process_classifier.py) |
| Step 3: 知識検索 | 関連ナレッジを検索する | [search.py](src/cayenne_workflow/knowledge/search.py) |
| Step 4: 結果マージ | 検索結果を統合し、判定用コンテキストを組み立てる | [merger.py](src/cayenne_workflow/utils/merger.py) |
| Step 5: 判定 | 要求と検索コンテキストを照合し、適合性を判定する | [determiner.py](src/cayenne_workflow/prompts/determiner.py) |

## ナレッジベースの設定 (Azure AI Search)

`search_knowledge()` は Azure AI Search のハイブリッド検索（BM25 テキスト検索 + 統合ベクトル化によるベクトル検索）でナレッジを取得します。

検索件数 (`top`) は Step 3 の workflow 側で document_category ごとに固定値を切り替えています。既定値は `spec=5`、`design=3`、`process=3` です。変更する場合は `src/cayenne_workflow/workflow.py` 内の `_TOP_PER_QUERY_BY_CATEGORY` を編集してください。

### 今後の検討事項
- **MCP サーバー化** : Azure AI SearchのIndexをナレッジソースとしたナレッジベースを構成することでMCPサーバー化が可能です。これによりエージェンティックRAGが実現できます。
- **ローカルフォルダのドキュメント検索** : Azure AI Searchを使用せず、ローカルフォルダに配置したドキュメントを検索する機能も検討しています。

## トレースの設定 (Langfuse)
Langfuse にトレースを送信する場合は、`.env` に `OTLP_ENDPOINT` と `OTEL_EXPORTER_OTLP_HEADERS` を追加してください。  
`OTEL_EXPORTER_OTLP_HEADERS`のBase64 部分は `LANGFUSE_PUBLIC_KEY:LANGFUSE_SECRET_KEY` をコロンで結合してエンコードした値です。

```powershell
# PowerShell での生成例
[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("pk-lf-xxxx:sk-lf-xxxx"))
```

```bash
# bash / macOS での生成例
echo -n "pk-lf-xxxx:sk-lf-xxxx" | base64
```

## セキュリティに関する注意事項

### Copilot プランとデータプライバシー

本ワークフローは Copilot SDK を通じて顧客要求・社内開発ドキュメント（Azure AI Search から取得したナレッジ）をモデルに送信します。GitHub Copilot Individual（個人）プランでは、送信されたプロンプトやコードスニペットがデフォルトでモデル学習に利用される可能性があります。

**Copilot Individual プランでの本ワークフローの利用は禁止です。** 必ず Copilot Business または Enterprise プランを使用してください。

加えて、社外の Enterprise / 非Enterprise GitHub Copilot 利用時の情報流出リスクを避けるため、**当面の暫定措置として Azure OpenAI (BYOK) を必須化** しています。現行実装では GitHub Copilot 側へのフォールバックは行わず、BYOK 未設定時は起動時に実行を拒否します。

| プラン | モデル学習へのデータ利用 |
|--------|------------------------|
| Individual（個人） | デフォルト有効（ユーザー設定でオプトアウト可能だが保証なし） |
| Business | デフォルト無効 |
| Enterprise | デフォルト無効 |

推奨対策:
- 組織として Copilot Business/Enterprise の利用を必須要件とし、管理者がポリシーを一元管理すること
- 当面の暫定措置として Azure OpenAI (BYOK) を必須化し、社外 GitHub Copilot 側へのプロンプト送信を避けること
- 将来的に、起動時に GitHub API でユーザーのプラン種別を検証し、Individual プランの場合は実行を拒否する仕組みの導入を検討すること

### API キーの管理

`AZURE_SEARCH_API_KEY` は `.env` に平文で保存されています。`.env` は `.gitignore` に含まれておりリポジトリにはコミットされませんが、以下の点に注意してください。

- API キーが漏洩した場合は Azure Portal で速やかにキーをローテーション（再生成）すること
- 検索のみの用途であれば Admin Key ではなく **Query Key**（読み取り専用）を使用すること
- 本番運用では Azure Entra ID のマネージド ID やサービスプリンシパル認証 (`TokenCredential`) への移行を推奨

### ログ出力

Azure AI Search へのクエリが失敗した際、`logger.exception` でクエリ文字列がログに出力されます。クエリにはユーザー入力由来のデータが含まれる可能性があるため、本番環境ではログの保管先・アクセス制御に注意してください。必要に応じてクエリ内容のマスキングやログレベルの調整を検討してください。
