"""ワークフローオーケストレーター。

Dify の STL_small_要求分析ワークフロー_V2 を Copilot SDK で再現する。
5ステップを順次実行し、最終結果を返す。
"""

import json
import logging
import os

from copilot import CopilotClient, PermissionHandler, ProviderConfig
from copilot.generated.session_events import SessionEventType
from opentelemetry import trace

from .knowledge.search import search_knowledge
from .prompts.determiner import build_determiner_prompt
from .prompts.process_classifier import build_classifier_prompt
from .prompts.requirement_analyzer import build_analyzer_prompt
from .utils.merger import merge_search_results
from .utils.parser import parse_json_response

logger = logging.getLogger(__name__)
tracer = trace.get_tracer("cayenne-workflow")

MAX_RETRIES = 2
_DEFAULT_TOP_PER_QUERY = 3
# UsageCapture のキー → OTel span attribute 名のマッピング
_USAGE_ATTR_MAP = {
    "input_tokens": "gen_ai.usage.input_tokens",
    "output_tokens": "gen_ai.usage.output_tokens",
    "cache_read_tokens": "gen_ai.usage.cache_read.input_tokens",
    "cache_write_tokens": "gen_ai.usage.cache_write.input_tokens",
    "model": "gen_ai.response.model",
    "cost": "github.copilot.cost",
    "duration": "github.copilot.server_duration",
    "api_call_id": "github.copilot.api_call_id",
}
_REQUIRED_BYOK_ENV_VARS = ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY")
_TOP_PER_QUERY_BY_CATEGORY = {
    "spec": 5,
    "design": 3,
    "process": 3,
}


def _safe_get(result, key: str, default: str = "") -> str:
    """dict から安全に値を取得する。dict でない場合は default を返す。"""
    return result.get(key, default) if isinstance(result, dict) else default


def _get_top_per_query(document_category: str) -> int:
    """document_category ごとの TOPK を返す。"""
    return _TOP_PER_QUERY_BY_CATEGORY.get(document_category, _DEFAULT_TOP_PER_QUERY)


def _translation_from_analysis(analysis_list: list) -> str:
    """要求分析の各 summary を改行で連結し、Excel の translation 列用の文字列にする。"""
    lines = [
        str(item.get("summary", "")).strip()
        for item in analysis_list
        if isinstance(item, dict) and item.get("summary")
    ]
    return "\n".join(lines)


class UsageCapture:
    """send_and_wait 中の ASSISTANT_USAGE イベントをキャプチャする。

    リトライ時に複数イベントが発生する場合は最後のものを使う（上書き）。
    """

    def __init__(self, session):
        self._data: dict = {}
        self._unsubscribe = session.on(self._handler)

    def _handler(self, event):
        if event.type == SessionEventType.ASSISTANT_USAGE:
            self._data = {
                "input_tokens": event.data.input_tokens,
                "output_tokens": event.data.output_tokens,
                "cache_read_tokens": event.data.cache_read_tokens,
                "cache_write_tokens": getattr(event.data, "cache_write_tokens", None),
                "model": event.data.model,
                "cost": getattr(event.data, "cost", None),
                "duration": getattr(event.data, "duration", None),
                "api_call_id": getattr(event.data, "api_call_id", None),
            }

    def finish(self) -> dict:
        self._unsubscribe()
        return self._data


async def _send_and_parse(
    session, prompt: str, extract_key: str | None = None, retries: int = MAX_RETRIES
):
    """send_and_wait でプロンプトを送信し、JSON レスポンスをパースする。

    パース失敗時はリトライする。
    """
    for attempt in range(retries + 1):
        reply = await session.send_and_wait(prompt)
        content = reply.data.content if reply else ""
        result = parse_json_response(content, extract_key)

        if isinstance(result, dict) and "raw" in result:
            if attempt < retries:
                logger.warning(
                    "JSONパース失敗 (attempt %d/%d), リトライします",
                    attempt + 1,
                    retries + 1,
                )
                continue
            logger.warning("JSONパース失敗: フォールバック値を使用します")
        return result

    return [] if extract_key else {}


async def _run_step(
    client: CopilotClient,
    *,
    step_name: str,
    model: str,
    prompt: str,
    extract_key: str | None = None,
    provider: ProviderConfig,
    **session_kwargs,
) -> dict | list:
    """LLM ステップを実行し、OpenTelemetry GenAI スパンとして trace する。

    セッション作成・disconnect を内部で完結させ、呼び出し元はセッション管理を意識しない。
    """
    session = await client.create_session(
        model=model,
        on_permission_request=PermissionHandler.approve_all,
        provider=provider,
        **session_kwargs,
    )
    try:
        usage = UsageCapture(session)

        with tracer.start_as_current_span(step_name) as span:
            span.set_attribute("gen_ai.operation.name", step_name)
            span.set_attribute("gen_ai.system", "azure.openai")
            span.set_attribute("gen_ai.request.model", model)
            span.set_attribute("gen_ai.input.messages", prompt)

            result = await _send_and_parse(session, prompt, extract_key)

            span.set_attribute(
                "gen_ai.output.messages",
                json.dumps(result, ensure_ascii=False),
            )

            usage_data = usage.finish()
            for key, attr_name in _USAGE_ATTR_MAP.items():
                value = usage_data.get(key)
                if value is not None:
                    if isinstance(value, str):
                        span.set_attribute(attr_name, value)
                    else:
                        span.set_attribute(attr_name, float(value))

        return result
    finally:
        await session.disconnect()


def _get_byok_provider() -> ProviderConfig:
    """Azure OpenAI (BYOK) の provider 設定を返す。"""
    azure_endpoint = os.getenv("AZURE_OPENAI_ENDPOINT")
    azure_key = os.getenv("AZURE_OPENAI_API_KEY")
    if azure_endpoint and azure_key:
        return {
            "type": "azure",
            "base_url": azure_endpoint,
            "api_key": azure_key,
        }

    missing_vars = [name for name in _REQUIRED_BYOK_ENV_VARS if not os.getenv(name)]
    # 社外の Enterprise / 非Enterprise GitHub Copilot 利用時の情報流出リスクを避けるため、
    # 当面の暫定措置として Azure OpenAI (BYOK) を必須化する。
    raise ValueError(
        "BYOK (Azure OpenAI) が必須です。"
        " 当面の暫定措置として GitHub Copilot へのフォールバックを無効化しています。"
        f" 不足している環境変数: {', '.join(missing_vars)}"
    )


def validate_byok_configuration() -> None:
    """起動前に BYOK 必須設定を検証する。"""
    _get_byok_provider()


async def run_workflow(client: CopilotClient, input_data: dict) -> dict:
    """要求分析ワークフローを実行する。

    各ステップが _run_step 内でセッション作成・disconnect を完結させる。
    親スパンで囲むことで、SDK の W3C trace context 伝搬により
    CLI が生成するスパンが同一トレースにまとまる。

    Args:
        client: 起動済みの CopilotClient
        input_data: 入力データ {requirement, info, id, document}

    Returns:
        分析結果 dict
    """
    with tracer.start_as_current_span(f"workflow {input_data['id']}") as span:
        span.set_attribute("gen_ai.operation.name", "workflow")
        span.set_attribute(
            "gen_ai.input.messages",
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
            "gen_ai.output.messages",
            json.dumps(result, ensure_ascii=False),
        )
        return result


async def _run_workflow_steps(client: CopilotClient, input_data: dict) -> dict:
    """5ステップの分析パイプラインを実行する。"""
    requirement = input_data["requirement"]
    info = input_data["info"]
    req_id = input_data["id"]
    document = input_data.get("document", "")
    provider = _get_byok_provider()

    # === Step 1: 要求分析 ===
    logger.info("Step 1/5: 要求構成要素を分析中...")
    analysis_items = await _run_step(
        client,
        step_name="要求分析",
        model="gpt-4.1",
        prompt=build_analyzer_prompt(requirement, info),
        extract_key="items",
        provider=provider,
    )
    analysis_list = (
        analysis_items if isinstance(analysis_items, list) else [analysis_items]
    )
    translation = _translation_from_analysis(analysis_list)

    # === Step 2: プロセス要求分類 ===
    logger.info("Step 2/5: プロセス要求を分類中...")
    analysis_text = json.dumps(analysis_list, ensure_ascii=False, indent=2)
    classifier_result = await _run_step(
        client,
        step_name="プロセス要求分類",
        model="gpt-4.1",
        prompt=build_classifier_prompt(info, analysis_text),
        provider=provider,
    )
    process_requirement = _safe_get(classifier_result, "process_requirement", "False")
    semantic_queries = [
        item.get("summary", "")
        for item in analysis_list
        if isinstance(item, dict) and item.get("summary")
    ]

    # === Step 3-4: 知識検索 + マージ ===
    logger.info("Step 3/5: ナレッジベースを検索中...")
    spec_results = await search_knowledge(
        semantic_queries,
        "spec",
        top_per_query=_get_top_per_query("spec"),
    )
    design_results = await search_knowledge(
        semantic_queries,
        "design",
        top_per_query=_get_top_per_query("design"),
    )
    proc_results = await search_knowledge(
        semantic_queries,
        "process",
        top_per_query=_get_top_per_query("process"),
    )

    logger.info("Step 4/5: 検索結果を統合中...")
    merged_context = merge_search_results(
        spec_results, design_results, proc_results, max_items=14
    )

    # === Step 5: 判定 ===
    logger.info("Step 5/5: 適合性を判定中...")
    determination_result = await _run_step(
        client,
        step_name="適合性判定",
        model="gpt-5.4",
        prompt=build_determiner_prompt(
            requirement=requirement,
            info=info,
            requirement_analysis=analysis_text,
            process_requirement=process_requirement,
            context=merged_context,
        ),
        provider=provider,
        reasoning_effort="high",
    )

    return {
        "id": req_id,
        "requirement": requirement,
        "info": info,
        "document": document,
        "translation": translation,
        "process_requirement": process_requirement,
        "determination": _safe_get(determination_result, "determination"),
        "reference": _safe_get(determination_result, "reference"),
        "justification": _safe_get(determination_result, "justification"),
    }
