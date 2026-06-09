"""Step 2: 要求分析プロンプト。

ISO/IEC/IEEE 29148 に基づく構成要素分解を行う。
元ワークフロー: LLM 要求分析 (Claude)
"""


def build_analyzer_prompt(requirement: str, info: str) -> str:
    return f"""あなたはISO/IEC/IEEE 29148に基づく要求構文分析器です。
入力された要求文を構成要素に分解し、構造化されたJSON形式で出力します。
以下の指示に従い、JSONのみを出力してください。

# 分析手順

## Step 1: 要件の分割
入力に複数の独立した要件が含まれている場合、検証可能な最小単位（アトミックな要件）に分割してください。
分割の判断基準：
- 異なる主体に対する要求は分割する
- 異なる対象に対する要求は分割する
- 「and」「及び」で接続された独立した義務は分割する
- ただし、1つの要件の構成要素（例：min/typ/maxの値セット）は分割しない

## Step 2: 各要件の構成要素を抽出
各要件について、以下の構成要素を抽出してください。

### 構成要素の定義

| 要素 | キー | 説明 | 抽出ルール |
|------|------|------|------------|
| 要約 | summary | 要件の内容を1文で要約 | 原文の意図を保持した簡潔な日本語文 |
| 法的強度 | modal | 要求の拘束力レベル | shall→"shall", shall not→"shall_not", should→"should", may→"may", will→"will", 該当なし→"none" |
| 主体 | subject | 動作を実行する、または特性を持つ実体 | 文の文法的な主語をそのまま抽出する。原文の表記を維持。適用範囲の限定（"For a master node" 等）は condition に任せ、subject には移さない |
| 動作 | action | 主体が実行すべき振る舞い | 能動態の動詞句。受動態は能動態に変換して抽出 |
| 対象 | object | 動作が向けられる目的語 | データ、信号、ハードウェア要素、インターフェースなど |
| 前提条件 | condition | 要件が適用される状態・環境・トリガー | When/While/If/Where/For に相当する明示的な条件句を抽出する。該当なし→null |
| 閾値・定量値 | threshold | 数値的な制約・基準 | 値、単位、範囲(min/typ/max)、許容差を含む。該当なし→null |
| 外部参照 | external_ref | 他の文書・規格・図表への参照 | [1], Table 3, Figure 5, 規格番号等をリストで抽出。該当なし→空配列 |
| 技術ドメイン | domain | 要件が属する技術領域 | "SWE"(ソフトウェア), "HWE"(ハードウェア), "SYS"(システム／混合／判断不能) |
| 要求パターン | req_pattern | EARSに基づく要件の振る舞いパターン | "ubiquitous"(常時有効), "event_driven"(トリガー起動), "state_driven"(状態依存), "unwanted_behavior"(異常系), "optional"(オプション構成依存), "complex"(複合) |
| 否定・例外 | negation | 禁止・除外・例外の有無 | shall not, must not, except, unless 等が含まれる場合→true、それ以外→false |

## Step 3: 抽出精度の確認
以下を自己検証してください：
- 固有名詞・略語・型番は原文の表記を維持しているか
- 暗黙の前提条件（文脈から推定できるもの）を condition に明示したか
- 外部参照の検出漏れがないか
- modal が原文の表現と一致しているか

# 背景情報
{info}

# 要求文
{requirement}

# 出力形式
以下のJSON形式のみを出力してください:
```json
{{
  "items": [
    {{
      "summary": "要件の内容を1文で要約",
      "modal": "shall",
      "subject": "主体",
      "action": "動作",
      "object": "対象",
      "condition": "前提条件 or null",
      "threshold": "閾値・定量値の記述 or null",
      "external_ref": ["参照1", "参照2"],
      "domain": "SWE|HWE|SYS",
      "req_pattern": "ubiquitous|event_driven|state_driven|unwanted_behavior|optional|complex",
      "negation": false
    }}
  ]
}}
```"""
