# Cayenne での LLM 思考プロセスのキャプチャ

- **ステータス**: Research / Draft
- **対象**: Langfuse から Application Insights への移行時に「LLM の思考」をどこまで残せるかの分析
- **関連ドキュメント**: [`cayenne-tracing-coverage-matrix.md`](./cayenne-tracing-coverage-matrix.md), [`cayenne-tracing-with-app-insights.md`](./cayenne-tracing-with-app-insights.md), [`adr-telemetry-redesign.md`](./adr-telemetry-redesign.md)

---

## 1. 前提: 「Langfuse が思考過程を記録する」というのは半分正解

Langfuse には **「LLM の思考プロセスを抽出する魔法の機能」はありません**。やっていることは単純で、**Generation observation の `input` と `output` フィールドに保存されたテキストをそのまま表示する** だけです。

つまり「LLM の思考過程が見えるか」は **Langfuse の機能ではなく、アプリケーションが何を `output` に入れるか** にかかっています。

公式: <https://langfuse.com/docs/integrations/opentelemetry>

---

## 2. Cayenne が span に乗せている "output" は何か

`workflow.py` で実際に何を保存しているかを確認すると:

```93:95:src/cayenne_workflow/workflow.py
        reply = await session.send_and_wait(prompt)
        content = reply.data.content if reply else ""
        result = parse_json_response(content, extract_key)
```

```141:144:src/cayenne_workflow/workflow.py
            span.set_attribute(
                "langfuse.observation.output",
                json.dumps(result, ensure_ascii=False),
            )
```

つまり:

- LLM の生レスポンス文字列 = `reply.data.content` （`content` 変数）
- それを `parse_json_response()` で **JSON ブロックだけ抜き出した dict** = `result`
- span に保存しているのは **`result`（パース後の JSON のみ）**、生の `content` ではない

`parse_json_response()` の中身:

```22:32:src/cayenne_workflow/utils/parser.py
    json_match = re.search(r"```json\s*([\s\S]*?)\s*```", content)
    json_str = json_match.group(1) if json_match else content

    try:
        parsed = json.loads(json_str.strip())
        if extract_key:
            return parsed.get(extract_key, parsed)
        return parsed
    except json.JSONDecodeError:
        return [] if extract_key else {"raw": content}
```

` ```json ... ``` ` ブロックを抽出してパース。**ブロックの外にある自然言語の説明文は捨てられます**。

---

## 3. Cayenne で「LLM の思考」が保存される 3 つの場所

| 保存場所 | 何が入っているか | 取得タイミング |
|---|---|---|
| **(1) `langfuse.observation.output` 属性**（Python wrapper span） | `parse_json_response` 後の **構造化 dict のみ**。プロンプト前段の自然言語説明は **捨てられる** | 常時 |
| **(2) JSON 内の `justification` フィールド** | LLM が「2〜3 文で説明」した **明示的に求められた根拠**。これが Cayenne で実質的な "思考の表出" | 常時。`prompts/determiner.py` のプロンプト末尾で要求 |
| **(3) `gen_ai.output.messages` 属性**（CLI 側スパン） | **生レスポンス全文**（JSON ブロックの外側にあった reasoning も含む） | `CAYENNE_CLI_FILE_EXPORT=true` のときのみ。`traces.jsonl` に出力 |

(2) は判定プロンプト（`determiner.py`）でこう要求しています:

```126:127:src/cayenne_workflow/prompts/determiner.py
- **reference**: 出典文書名またはID、該当箇所の特定情報（該当箇所がない場合は「CONTEXT内に該当根拠なし」と記載）
- **justification**: determinationの論理的根拠を2～3文で説明（上位優先カテゴリを採用しなかった理由を簡潔に含める）
```

つまり、**「LLM に思考プロセスを文字で書かせて、その結果を JSON フィールドとして取り戻す」** というアプローチです。Langfuse 用途で「LLM の thought」をキャプチャしているのは、**`justification` フィールドそのもの** ということになります。

---

## 4. reasoning モデル（`gpt-5.4` + `reasoning_effort="high"`）の "内部思考"

`適合性判定` ステップは reasoning モデルを使っています:

```287:301:src/cayenne_workflow/workflow.py
    # === Step 5: 判定 ===
    logger.info("Step 5/5: 適合性を判定中...")
    determination_result = await _run_step(
        client,
        step_name="適合性判定",
        model="gpt-5.4",
        ...
        reasoning_effort="high",
    )
```

reasoning モデルには 2 種類の "思考" があります:

| 種類 | API での扱い | Cayenne での記録 |
|---|---|---|
| **内部 reasoning トークン**（モデル内部の chain-of-thought） | OpenAI / Azure OpenAI ともデフォルトでは **応答に含まれない**。トークン数だけが課金対象として返る | **記録されない**。Cayenne の `_USAGE_ATTR_MAP` には `reasoning_tokens` キーが入っていない（`ASSISTANT_USAGE` イベントが返していれば追加可能） |
| **可視 reasoning summary**（モデルが応答テキスト内に書く理由付け） | `reply.data.content` に含まれる | (1) JSON ブロック外なら捨てられる、(2) `justification` に書けと指示しているので JSON 内に入れば保存 |

OTel GenAI Semantic Conventions では reasoning tokens 用の属性として `gen_ai.usage.reasoning_tokens` が定義中ですが（参照: <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/>）、Cayenne は現状取得していません。

---

## 5. まとめ

- Langfuse は思考を「自動抽出」していたわけではなく、Cayenne が **自分で `langfuse.observation.output` にパース後の JSON を入れていた** だけ
- 「LLM の思考過程」として現在 Cayenne が実質的に記録できているのは、**JSON 内の `justification` フィールド**（プロンプトで明示的に書かせた根拠）
- 生レスポンス（自然言語の reasoning も含む）は **`CAYENNE_CLI_FILE_EXPORT=true` のときの `gen_ai.output.messages`** にだけ残る
- reasoning モデルの内部思考トークンは **コンテンツとしては記録されない**（仕様上 API が返さない）

---

## 6. Application Insights 移行後も同じ「思考」を残したい場合

3 つの方針があります。

### 方針 1: 現状維持（`justification` だけで十分）

何も変えない。`gen_ai.output.messages` 属性に JSON 全体を入れれば `justification` も AppInsights に届く。これは [`cayenne-tracing-coverage-matrix.md`](./cayenne-tracing-coverage-matrix.md) の想定と一致。

### 方針 2: 生レスポンス全文も保存する

`_send_and_parse` を変更して、`content`（パース前の生テキスト）も span 属性に追加する:

```python
content = reply.data.content if reply else ""
span.set_attribute("gen_ai.output.messages.raw", content)  # 64KB 上限注意
result = parse_json_response(content, extract_key)
```

これで JSON ブロック外の reasoning テキストも AppInsights の `customDimensions` に残ります。

> **サイズ注意**: 単一属性 64 KB（旧 8 KB から拡張）が上限。長い場合は span event (`gen_ai.content.completion`) に逃がす。
> 参考 PR: <https://github.com/Azure/azure-sdk-for-python/pull/44684>

### 方針 3: reasoning トークン数を計測する

`UsageCapture._handler` で `event.data.reasoning_tokens` 等が取れるか確認し、`_USAGE_ATTR_MAP` に追加:

```python
_USAGE_ATTR_MAP = {
    ...
    "reasoning_tokens": "gen_ai.usage.reasoning_tokens",
}
```

これでトークン量ベースで「どれだけ思考したか」のメトリクスは取れます（中身は依然として見えない）。

公式: <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/>

---

## 7. 推奨

| 用途 | 推奨方針 |
|---|---|
| デバッグ・障害解析 | **方針 1 + 方針 2** の併用。`justification` で要約、`gen_ai.output.messages.raw` で全文を残す |
| コスト・パフォーマンス監視 | **方針 3**。reasoning トークン数の推移を見て `reasoning_effort` の調整判断材料にする |
| 本番運用（PII 配慮） | **方針 1 のみ**。生レスポンスにユーザー入力が含まれる可能性があるため、要約済み `justification` だけに留める |

---

## 8. 公式ドキュメントエビデンス

| トピック | URL | 引用ポイント |
|---|---|---|
| Langfuse OpenTelemetry 統合 | <https://langfuse.com/docs/integrations/opentelemetry> | observation の input/output は属性ベース、自動抽出機能はない |
| OTel GenAI Semantic Conventions | <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/> | `gen_ai.usage.reasoning_tokens`、Capturing instructions/inputs/outputs はデフォルト OFF |
| Application Insights カスタム属性サイズ拡張 | <https://github.com/Azure/azure-sdk-for-python/pull/44684> | 「Increase size of custom properties for Span/LogRecords to 64kb」 |
| Foundry Portal クライアントサイドトレース | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-client-side> | `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` でメッセージ内容を表示 |
