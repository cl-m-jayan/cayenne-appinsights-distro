# Capturing the LLM's Thought Process in Cayenne

- **Status**: Research / Draft
- **Scope**: Analysis of how much of the "LLM's thinking" can be preserved when migrating from Langfuse to Application Insights
- **Related documents**: [`cayenne-tracing-coverage-matrix.en.md`](./cayenne-tracing-coverage-matrix.en.md), [`cayenne-tracing-with-app-insights.en.md`](./cayenne-tracing-with-app-insights.en.md), [`adr-telemetry-redesign.md`](./adr-telemetry-redesign.md)

---

## 1. Premise: "Langfuse Captures the Thought Process" Is Only Half True

Langfuse has **no magical "extract the LLM's thinking" feature**. All it does is **render whatever text the application stored in the `input` and `output` fields of a Generation observation**.

Whether or not the "thought process" is visible therefore comes down to **what the application chooses to put in `output`** — not Langfuse itself.

Source: <https://langfuse.com/docs/integrations/opentelemetry>

---

## 2. What Cayenne Actually Stores as the Span Output

Inspecting `workflow.py`:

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

So:

- The raw LLM response string is `reply.data.content` (variable `content`).
- It is then run through `parse_json_response()`, which extracts only the JSON block as a `dict` (variable `result`).
- The span attribute holds **only `result` (the parsed JSON)**, never the raw `content`.

`parse_json_response()`:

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

The function extracts a ` ```json ... ``` ` block and parses it. **Any natural-language explanation outside that block is discarded.**

---

## 3. Three Places Where the LLM's "Thinking" Lives in Cayenne

| Location | Contents | When |
|---|---|---|
| **(1) `langfuse.observation.output` attribute** (Python wrapper span) | **Only the structured dict** produced by `parse_json_response`. Any preceding free-form reasoning is **discarded**. | Always |
| **(2) `justification` field inside the JSON** | The **explicitly requested rationale** the model writes "in 2–3 sentences." This is effectively Cayenne's *thought-trace* surface. | Always — required by the prompt template in `prompts/determiner.py` |
| **(3) `gen_ai.output.messages` attribute** (CLI-side span) | **Full raw response** (including any reasoning written outside the JSON block). | Only when `CAYENNE_CLI_FILE_EXPORT=true`; written to `traces.jsonl` |

Source for (2) — the determiner prompt:

```126:127:src/cayenne_workflow/prompts/determiner.py
- **reference**: 出典文書名またはID、該当箇所の特定情報（該当箇所がない場合は「CONTEXT内に該当根拠なし」と記載）
- **justification**: determinationの論理的根拠を2～3文で説明（上位優先カテゴリを採用しなかった理由を簡潔に含める）
```

In other words, Cayenne uses an **"ask the model to write its reasoning, then read it back as a JSON field"** pattern. The "LLM thought" that ends up in Langfuse is essentially the **`justification` field itself**.

---

## 4. The Reasoning Model's Internal "Thinking" (`gpt-5.4` + `reasoning_effort="high"`)

The conformance step uses a reasoning model:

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

A reasoning model has two kinds of "thinking":

| Kind | API behavior | Captured in Cayenne? |
|---|---|---|
| **Internal reasoning tokens** (model-internal chain-of-thought) | Both OpenAI and Azure OpenAI **do not include the content in the response by default**; only the token count is returned for billing | **Not captured.** `_USAGE_ATTR_MAP` has no `reasoning_tokens` key (you could add one if `ASSISTANT_USAGE` exposes it) |
| **Visible reasoning summary** (rationale the model writes inside its response text) | Included in `reply.data.content` | (1) Discarded if outside the JSON block; (2) Saved if it lands in the `justification` field as instructed |

OTel GenAI Semantic Conventions are introducing `gen_ai.usage.reasoning_tokens` (still in development) — see <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/> — but Cayenne does not collect it today.

---

## 5. Summary

- Langfuse never *extracted* the thought process by itself; Cayenne just chose to **put the parsed JSON into `langfuse.observation.output`**.
- Today the only effective record of the LLM's "thinking" is the **`justification` field inside the JSON** (an explicit prompt-driven rationale).
- The raw response (which may contain free-form reasoning) is preserved **only via `gen_ai.output.messages` when `CAYENNE_CLI_FILE_EXPORT=true`**.
- The reasoning model's internal reasoning tokens are **not captured as content** (the API does not expose them).

---

## 6. Preserving the Same "Thought" After Migrating to Application Insights

Three options:

### Option 1: Status quo (rely on `justification` alone)

Make no changes. Storing the full JSON in `gen_ai.output.messages` already carries `justification` to AppInsights. This matches the assumption in [`cayenne-tracing-coverage-matrix.en.md`](./cayenne-tracing-coverage-matrix.en.md).

### Option 2: Persist the full raw response

Modify `_send_and_parse` so the pre-parse `content` is also added as a span attribute:

```python
content = reply.data.content if reply else ""
span.set_attribute("gen_ai.output.messages.raw", content)  # mind the 64KB cap
result = parse_json_response(content, extract_key)
```

This keeps any free-form reasoning text outside the JSON block alive in AppInsights `customDimensions`.

> **Size warning**: Single attributes are capped at 64 KB (recently raised from 8 KB). For longer outputs use a span event (`gen_ai.content.completion`).
> Reference PR: <https://github.com/Azure/azure-sdk-for-python/pull/44684>

### Option 3: Track reasoning token usage

Check whether `event.data.reasoning_tokens` is exposed by `UsageCapture._handler`, and if so add it to `_USAGE_ATTR_MAP`:

```python
_USAGE_ATTR_MAP = {
    ...
    "reasoning_tokens": "gen_ai.usage.reasoning_tokens",
}
```

You will not see the *content* of the reasoning, but you will see how much "thinking" the model did per step — useful for tuning `reasoning_effort`.

Source: <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/>

---

## 7. Recommendation

| Use case | Recommended option |
|---|---|
| Debugging / incident analysis | **Option 1 + Option 2** combined: short summary in `justification`, full text in `gen_ai.output.messages.raw` |
| Cost / performance monitoring | **Option 3**: trend reasoning-token usage to drive `reasoning_effort` decisions |
| Production with PII concerns | **Option 1 only**: limit yourself to the redacted `justification` field, since raw responses may contain user input |

---

## 8. Official Documentation Evidence

| Topic | URL | Relevant point |
|---|---|---|
| Langfuse OpenTelemetry integration | <https://langfuse.com/docs/integrations/opentelemetry> | observation input/output are attribute-driven; no magical extraction |
| OTel GenAI Semantic Conventions | <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/> | `gen_ai.usage.reasoning_tokens`; capturing instructions/inputs/outputs is opt-in |
| Application Insights custom property size raised to 64 KB | <https://github.com/Azure/azure-sdk-for-python/pull/44684> | "Increase size of custom properties for Span/LogRecords to 64kb" |
| Foundry Portal client-side tracing | <https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-client-side> | Render messages by setting `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` |
