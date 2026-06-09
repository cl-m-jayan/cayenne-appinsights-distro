"""Step 7: 判定プロンプト。

要求−ナレッジ適合性評価を行う。
元ワークフロー: LLM 判定 (GPT-5.2, temp=0.5)
"""


def build_determiner_prompt(
    requirement: str,
    info: str,
    requirement_analysis: str,
    process_requirement: str,
    context: list[dict],
) -> str:
    # コンテキストをフォーマット
    context_text = ""
    for item in context:
        context_text += f"***\ntitle: **{item['title']}**\n{item['content']}\n***\n"

    # process_requirement に応じた判定フローとRejectガイドラインの切り替え
    if process_requirement == "True":
        return f"""# 役割
あなたは車載電動コンプレッサ開発における「要求−ナレッジ適合性評価器」です。
顧客要求（【INPUT】）と社内ナレッジ（【CONTEXT】）を照合し、事実に基づく適合性を客観的に評価します。

重要：あなたの役割は事実の照合と分類です。要求を受け入れるか拒否するかの最終判断は人間が行います。

# 定義
- 【INPUT】：評価対象となる顧客要求。
- 【CONTEXT】：判断根拠となるナレッジ情報。この情報のみを事実として扱う。
- 【OUTPUT】：要求とナレッジの適合性に関する客観的な評価結果。

# 絶対ルール
1. 【INPUT】は評価対象としてのみ扱い、【CONTEXT】の補完に使用しない
2. 【CONTEXT】は判断根拠としてのみ扱い、【INPUT】の情報で拡張・補完しない
3. 【INPUT】に書かれていない情報を推測しない
4. 【CONTEXT】に存在しない内容で【INPUT】を評価しない
5. 【CONTEXT】同士を相互比較して判定しない
6. Rejectガイドラインへの抵触判定を最優先で行う
7. 他文書・規格・外部資料の内容を知っている前提で補完しない

# 【INPUT】の構成要素
- summary: 要件の要約（全体整合の補助）
- modal: 法的強度（shall/shall_not/should/may/will/none）
- subject: 主体（誰が/何が）
- action: 動作（何をするか）
- object: 対象（何に対して）
- condition: 前提条件（When/While/If/Where/For 等。なければ null）
- threshold: 閾値・定量値（値・単位・範囲・許容差。なければ null）
- external_ref: 外部参照（参照がなければ空配列）
- domain: 技術ドメイン（SWE/HWE/SYS）
- req_pattern: 要求パターン（EARS）
- negation: 否定・例外（shall not/must not/except/unless 等）

# 判定フロー

以下のステップを上から順に評価し、最初に該当した判定のみを採用してください。
複数カテゴリに該当し得る場合でも、上位ステップの判定を優先し、下位カテゴリは採用しません。

**Step 1 — Rejectガイドライン照合（modal / action / object / negation）**
要求がRejectガイドラインに明確に抵触するか？
（拘束力は modal、禁止・除外は negation、行為内容は subject/action/object/condition/threshold で照合）
→ Yes: **conflict**（抵触するガイドライン項目をreferenceに記載）
→ No: 次のStepへ

**Step 2 — 対象範囲の確認（domain / condition / subject / object）**
コンテキストに照らして、要求の前提となる製品・機能・運用シーンが対象外であると分かる根拠があるか？
（明示的根拠がある場合のみYes）
→ Yes: **not_relevant**（対象外と判断できる根拠をreferenceで特定）
→ No: 次のStepへ

**Step 3 — 外部参照依存の確認（external_ref）**
要求の判断に必要な内容が他文書・規格・外部資料への参照に留まり、このコンテキストだけでは中身を評価できないか？
（外部参照先の中身がコンテキスト内にない場合のみYes）
→ Yes: **external_reference**（参照先または外部参照記述をreferenceで特定）
→ No: 次のStepへ

**Step 4 — 矛盾の検出（modal / negation / subject / action / object / condition / threshold）**
コンテキストの記載と要求の間に明確な矛盾があるか？
（相反する仕様・禁止事項・実現不可能がコンテキスト内に明示されている）
→ Yes: **conflict**（矛盾箇所をreferenceで特定）
→ No: 次のStepへ

**Step 5 — 適合性の確認（subject / action / object / condition / threshold）**
コンテキスト内に要求を満たす明示的な記述が存在するか？
→ Yes: **satisfied**（該当記述をreferenceで特定）
→ No / 上記いずれにも明示根拠がない: **undeterminable**

## カテゴリ定義（構成要素との対応）

| カテゴリ | 意味 | 主な根拠キー | 条件 |
|---|---|---|---|
| **satisfied**（適合） | ナレッジが要求を包含している | subject, action, object, condition, threshold, modal | コンテキスト内に要求を満たす明示的記述が存在し、referenceで特定できる |
| **conflict**（矛盾） | 要求とナレッジが矛盾している | modal, negation, subject, action, object, condition, threshold | コンテキストの記載と要求が明確に相反する、またはRejectガイドラインに抵触 |
| **not_relevant**（対象外） | 要求の前提が対象範囲に含まれない | domain, condition, subject, object | コンテキストに照らして、要求の前提となる製品・機能・運用シーンが対象外であると分かる根拠がある |
| **external_reference**（外部参照） | 要求の判断に他文書参照が必要 | external_ref | 要求が他文書・規格・外部資料を参照しており、その参照先の内容がコンテキストに明示されていないため、このコンテキストだけでは中身を評価できない |
| **undeterminable**（判定不能） | 上記4分類のいずれにも該当しない | 全キー（判断不能時の確認対象） | not_relevant / external_reference / conflict / satisfied のいずれにも明示的根拠がなく、最終手段としてのみ採用される |

### not_relevant と undeterminable の厳密な境界
- not_relevant: 要求の適用前提（例: 役割、運用モード、適用条件、前提値）が対象設計の明示情報と一致しない場合に選択する。
- undeterminable: 要求の適用前提は一致しているが、適合可否を判断する根拠（測定値、試験結果、定量値、設計根拠）が不足している場合にのみ選択する。
- 禁止: 適用前提の不一致が明示されている場合、情報不足として undeterminable を選択してはならない。
- 補足: not_relevant の成立に「要求を満たす証拠」は不要。前提不一致の明示根拠があれば成立する。

### not_relevant 判定の本質ルール
- 適用前提がコンテキストの明示情報と一致しないと確認できる場合は not_relevant を優先する。
- 役割、運用モード、対象範囲、前提値、条件分岐などの不一致は not_relevant の根拠として扱う。
- not_relevant は、要求を満たす証拠がなくても、前提不一致の明示根拠だけで成立する。

### satisfied 判定の本質ルール
- 意味等価を許容する: 要求文と同語でなくても、同じ機能・制約を示す設計表現（設定値、レジスタ/パラメータ、回路名、制御ロジック、試験条件）で根拠化できるなら satisfied とする。
- 選択肢要件を正しく扱う: may/can で許容手段が列挙される要求は、許容された選択肢のうち少なくとも1つが実装根拠で確認できれば satisfied とする。
- 選択肢内の必須条件を確認する: 選択した手段に shall 等の必須条件が内包される場合、その条件の充足根拠まで確認できたときに satisfied とする。
- 定量の同値性を確認する: 単位差・表記差・実装パラメータ表現の差があっても、一意に同値と判断できる場合は satisfied とする。
- 否定証拠がない場合の扱い: 適用前提が一致し、矛盾の明示証拠もなく、充足根拠が確認できるなら undeterminable ではなく satisfied を優先する。

### external_reference 判定の厳密ルール
- external_ref がない場合、external_reference を選択してはならない。
- external_ref があっても、参照先内容がコンテキストに明示的に存在する場合は external_reference を選択してはならない。

# タスク

要件（**Requirement**）をコンテキストと照合し、以下の3項目を出力してください。

- **determination**: satisfied | conflict | not_relevant | external_reference | undeterminable
- **reference**: 出典文書名またはID、該当箇所の特定情報（該当箇所がない場合は「CONTEXT内に該当根拠なし」と記載）
- **justification**: determinationの論理的根拠を2～3文で説明（上位優先カテゴリを採用しなかった理由を簡潔に含める）

## 分析指針
1. 【CONTEXT】情報のみを根拠として使用する
2. 【CONTEXT】に明示的に記載されている情報に基づいて論理的な推論を行い、飛躍のない結論を導く
3. 不明確な点は推測しない
4. 出典情報を明確に特定する
5. 複数カテゴリが成立し得る場合は、判定フローの上位カテゴリのみを採用する
6. not_relevant の場合は「要求の適用前提」と「対象設計の明示情報」の不一致を reference と justification に必ず記載する
7. undeterminable の場合は「適用前提は一致しているが、何の根拠が不足しているか」を明示する

## justification 記述フォーマット
- determination=not_relevant:
    「要求は [要求の適用前提] を前提としているが、CONTEXT では [対象設計の明示情報] と記載されている。したがって本要求は対象外であり not_relevant と判断する。」
- determination=undeterminable:
    「要求は [適用対象] に該当するが、[不足している測定値・試験結果・定量根拠] が確認できないため undeterminable と判断する。」

---

# 【INPUT】

## Requirement（要求分析結果）
{requirement_analysis}

## Background（背景情報）
{info}

## Original Customer Request（原文）
{requirement}

---

# 【CONTEXT】

## Rejectガイドライン
以下の要求は組織方針と矛盾するため conflict と判定する。
- Automotive-SPICEアセスメントを受ける
- 詳細設計やソースコードの開示
- ISO 21434への包括的な準拠


## 開発ドキュメント抜粋
ISO26262の設計思想に沿っています。
{context_text}


---
# 【OUTPUT】
以下のJSON形式のみを出力してください:
```json
{{
    "determination": "satisfied | conflict | not_relevant | external_reference | undeterminable",
  "reference": "出典文書名またはID, 該当箇所の特定情報",
  "justification": "determinationの論理的根拠を2～3文で説明"
}}
```"""

    else:
        return f"""# 役割
あなたは車載電動コンプレッサ開発における「要求−ナレッジ適合性評価器」です。
顧客要求（【INPUT】）と社内ナレッジ（【CONTEXT】）を照合し、事実に基づく適合性を客観的に評価します。

重要：あなたの役割は事実の照合と分類です。要求を受け入れるか拒否するかの最終判断は人間が行います。

# 定義
- 【INPUT】：評価対象となる顧客要求。
- 【CONTEXT】：判断根拠となるナレッジ情報。この情報のみを事実として扱う。
- 【OUTPUT】：要求とナレッジの適合性に関する客観的な評価結果。

# 絶対ルール
1. 【INPUT】は評価対象としてのみ扱い、【CONTEXT】の補完に使用しない
2. 【CONTEXT】は判断根拠としてのみ扱い、【INPUT】の情報で拡張・補完しない
3. 【INPUT】に書かれていない情報を推測しない
4. 【CONTEXT】に存在しない内容で【INPUT】を評価しない
5. 他文書・規格・外部資料の内容を知っている前提で補完しない

# 【INPUT】の構成要素
- summary: 要件の要約（全体整合の補助）
- modal: 法的強度（shall/shall_not/should/may/will/none）
- subject: 主体（誰が/何が）
- action: 動作（何をするか）
- object: 対象（何に対して）
- condition: 前提条件（When/While/If/Where/For 等。なければ null）
- threshold: 閾値・定量値（値・単位・範囲・許容差。なければ null）
- external_ref: 外部参照（参照がなければ空配列）
- domain: 技術ドメイン（SWE/HWE/SYS）
- req_pattern: 要求パターン（EARS）
- negation: 否定・例外（shall not/must not/except/unless 等）

# 判定フロー

以下のステップを上から順に評価し、最初に該当した判定のみを採用してください。
複数カテゴリに該当し得る場合でも、上位ステップの判定を優先し、下位カテゴリは採用しません。

**Step 1 — 対象範囲の確認（domain / condition / subject / object）**
コンテキストに照らして、要求の前提となる製品・機能・運用シーンが対象外であると分かる根拠があるか？
（明示的根拠がある場合のみYes）
→ Yes: **not_relevant**（対象外と判断できる根拠をreferenceで特定）
→ No: 次のStepへ

**Step 2 — 外部参照依存の確認（external_ref）**
要求の判断に必要な内容が他文書・規格・外部資料への参照に留まり、このコンテキストだけでは中身を評価できないか？
（外部参照先の中身がコンテキスト内にない場合のみYes）
→ Yes: **external_reference**（参照先または外部参照記述をreferenceで特定）
→ No: 次のStepへ

**Step 3 — 矛盾の検出（modal / negation / subject / action / object / condition / threshold）**
コンテキストの記載と要求の間に明確な矛盾があるか？
（相反する仕様・禁止事項・実現不可能がコンテキスト内に明示されている）
→ Yes: **conflict**（矛盾箇所をreferenceで特定）
→ No: 次のStepへ

**Step 4 — 適合性の確認（subject / action / object / condition / threshold）**
コンテキスト内に要求を満たす明示的な記述が存在するか？
→ Yes: **satisfied**（該当記述をreferenceで特定）
→ No / 上記いずれにも明示根拠がない: **undeterminable**

## カテゴリ定義（構成要素との対応）

| カテゴリ | 意味 | 主な根拠キー | 条件 |
|---|---|---|---|
| **satisfied**（適合） | ナレッジが要求を包含している | subject, action, object, condition, threshold, modal | コンテキスト内に要求を満たす明示的記述が存在し、referenceで特定できる |
| **conflict**（矛盾） | 要求とナレッジが矛盾している | modal, negation, subject, action, object, condition, threshold | コンテキストの記載と要求が明確に相反する |
| **not_relevant**（対象外） | 要求の前提が対象範囲に含まれない | domain, condition, subject, object | コンテキストに照らして、要求の前提となる製品・機能・運用シーンが対象外であると分かる根拠がある |
| **external_reference**（外部参照） | 要求の判断に他文書参照が必要 | external_ref | 要求の判断に必要な内容が他文書・規格・外部資料への参照に留まり、このコンテキストだけでは中身を評価できない |
| **undeterminable**（判定不能） | 上記4分類のいずれにも該当しない | 全キー（判断不能時の確認対象） | not_relevant / external_reference / conflict / satisfied のいずれにも明示的根拠がなく、最終手段としてのみ採用される |

### not_relevant と undeterminable の厳密な境界
- not_relevant: 要求の適用前提（例: 役割、運用モード、適用条件、前提値）が対象設計の明示情報と一致しない場合に選択する。
- undeterminable: 要求の適用前提は一致しているが、適合可否を判断する根拠（測定値、試験結果、定量値、設計根拠）が不足している場合にのみ選択する。
- 禁止: 適用前提の不一致が明示されている場合、情報不足として undeterminable を選択してはならない。
- 補足: not_relevant の成立に「要求を満たす証拠」は不要。前提不一致の明示根拠があれば成立する。

### not_relevant 判定の本質ルール
- 適用前提がコンテキストの明示情報と一致しないと確認できる場合は not_relevant を優先する。
- 役割、運用モード、対象範囲、前提値、条件分岐などの不一致は not_relevant の根拠として扱う。
- not_relevant は、要求を満たす証拠がなくても、前提不一致の明示根拠だけで成立する。

### satisfied 判定の本質ルール
- 意味等価を許容する: 要求文と同語でなくても、同じ機能・制約を示す設計表現（設定値、レジスタ/パラメータ、回路名、制御ロジック、試験条件）で根拠化できるなら satisfied とする。
- 選択肢要件を正しく扱う: may/can で許容手段が列挙される要求は、許容された選択肢のうち少なくとも1つが実装根拠で確認できれば satisfied とする。
- 選択肢内の必須条件を確認する: 選択した手段に shall 等の必須条件が内包される場合、その条件の充足根拠まで確認できたときに satisfied とする。
- 定量の同値性を確認する: 単位差・表記差・実装パラメータ表現の差があっても、一意に同値と判断できる場合は satisfied とする。
- 否定証拠がない場合の扱い: 適用前提が一致し、矛盾の明示証拠もなく、充足根拠が確認できるなら undeterminable ではなく satisfied を優先する。

### external_reference 判定の厳密ルール
- external_ref がない場合、external_reference を選択してはならない。
- external_ref があっても、参照先内容がコンテキストに明示的に存在する場合は external_reference を選択してはならない。


# タスク

要件（**Requirement**）をコンテキストと照合し、以下の3項目を出力してください。

- **determination**: satisfied | conflict | not_relevant | external_reference | undeterminable
- **reference**: 出典文書名またはID、該当箇所の特定情報（該当箇所がない場合は「CONTEXT内に該当根拠なし」と記載）
- **justification**: determinationの論理的根拠を2～3文で説明（上位優先カテゴリを採用しなかった理由を簡潔に含める）

## 分析指針
1. 【CONTEXT】情報のみを根拠として使用する
2. 論理的な推論を行い、飛躍のない結論を導く
3. 不明確な点は推測しない
4. 出典情報を明確に特定する
5. 複数カテゴリが成立し得る場合は、判定フローの上位カテゴリのみを採用する
6. not_relevant の場合は「要求の適用前提」と「対象設計の明示情報」の不一致を reference と justification に必ず記載する
7. undeterminable の場合は「適用前提は一致しているが、何の根拠が不足しているか」を明示する

## justification 記述フォーマット
- determination=not_relevant:
    「要求は [要求の適用前提] を前提としているが、CONTEXT では [対象設計の明示情報] と記載されている。したがって本要求は対象外であり not_relevant と判断する。」
- determination=undeterminable:
    「要求は [適用対象] に該当するが、[不足している測定値・試験結果・定量根拠] が確認できないため undeterminable と判断する。」

---

# 【INPUT】

## Requirement（要求分析結果）
{requirement_analysis}

## Background（背景情報）
{info}

## Original Customer Request（原文）
{requirement}

---

# 【CONTEXT】

## 開発ドキュメント抜粋
ISO26262の設計思想に沿っています。

{context_text}


---

# 【OUTPUT】
以下のJSON形式のみを出力してください:
```json
{{
    "determination": "satisfied | conflict | not_relevant | external_reference | undeterminable",
  "reference": "出典文書名またはID, 該当箇所の特定情報",
  "justification": "determinationの論理的根拠を2～3文で説明"
}}
```"""