"""バッチ要求分析オーケストレーター。

使い方:
    1. input/ に xlsx を配置
    2. config.yaml でファイル名を指定
    3. uv run python main.py を実行
    4. output/ に結果 Excel が出力される
"""

import argparse
import asyncio
import logging

from copilot import CopilotClient, SubprocessConfig
from dotenv import load_dotenv

from cayenne_workflow.config_loader import load_config
from cayenne_workflow.excel_writer import write_results_to_excel
from cayenne_workflow.requirements_processor import load_requirements_dataframe
from cayenne_workflow.run_artifacts import prepare_run_artifacts
from cayenne_workflow.telemetry import (
    build_subprocess_telemetry_config,
    setup_telemetry,
)
from cayenne_workflow.workflow import run_workflow, validate_byok_configuration

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)


async def run(config_path: str = "config.yaml") -> None:
    """バッチ要求分析を実行する。"""
    load_dotenv()
    validate_byok_configuration()

    config = load_config(config_path)
    artifacts = prepare_run_artifacts(config)
    provider = setup_telemetry(artifacts.trace_path)

    logger.info("Azure OpenAI (BYOK) 必須設定を確認しました")
    logger.info("入力ファイルを読み込み中: %s/%s", config.input_directory, config.input_doc)
    df = load_requirements_dataframe(
        config.input_directory, config.input_doc, config.input_sheet
    )

    requirement_df = df[df["Item Type"] == "Requirement"]
    total = len(requirement_df)
    logger.info("Requirement 行数: %d", total)

    # CLI 側の file export はデフォルト無効。CAYENNE_CLI_FILE_EXPORT=true で有効化。
    client = CopilotClient(
        SubprocessConfig(
            telemetry=build_subprocess_telemetry_config(artifacts.trace_path),
        )
    )
    await client.start()
    logger.info("CopilotClient を起動しました")

    results: list[dict] = []
    try:
        for i, (_, row) in enumerate(requirement_df.iterrows(), 1):
            req_id = row["ID"]
            logger.info("[%d/%d] ID=%s を処理中...", i, total, req_id)
            input_data = {
                "requirement": row["Requirement"],
                "info": row["header_info"],
                "id": req_id,
                "document": config.input_doc,
            }
            try:
                result = await run_workflow(client, input_data)
                results.append(result)
            except Exception as e:
                logger.error("ID=%s の処理でエラー: %s", req_id, e)
                results.append({**input_data, "error": str(e)})
    finally:
        await client.stop()
        provider.shutdown()
        logger.info("CopilotClient を停止しました")

    write_results_to_excel(
        artifacts.output_path,
        results,
        shuffle_results=config.shuffle_results,
        column_mapping=config.column_mapping or None,
    )
    logger.info("完了: %d 件の結果を %s に出力しました", len(results), artifacts.output_path)


def main() -> None:
    parser = argparse.ArgumentParser(description="STL_small 要求分析バッチ実行")
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="設定ファイルのパス（デフォルト: config.yaml）",
    )
    args = parser.parse_args()
    asyncio.run(run(config_path=args.config))


if __name__ == "__main__":
    main()
