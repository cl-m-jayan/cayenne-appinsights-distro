"""トレース初期化と CLI telemetry 設定を担当するモジュール。

Distro 版: azure-monitor-opentelemetry の configure_azure_monitor() を使用。
Distro が TracerProvider を自動作成・設定するため、Cayenne 側では
JSONL エクスポーターのみを追加で接続する。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor

from .utils.jsonl_exporter import JsonlFileExporter

logger = logging.getLogger(__name__)

_SOURCE_NAME = "cayenne-workflow"


def setup_telemetry(trace_path: Path) -> TracerProvider:
    """OpenTelemetry TracerProvider を初期化する。

    APPLICATIONINSIGHTS_CONNECTION_STRING が設定されている場合:
      configure_azure_monitor() が TracerProvider を自動構成し、
      Application Insights へのエクスポート + auto-instrumentation を有効化。
      その後、Distro が作成した provider に JSONL エクスポーターを追加。

    設定されていない場合:
      従来通り自前の TracerProvider を作り、JSONL エクスポーターのみ接続。
    """
    conn_str = os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING")

    if conn_str:
        try:
            from azure.monitor.opentelemetry import configure_azure_monitor

            configure_azure_monitor(connection_string=conn_str)
            provider = trace.get_tracer_provider()
            provider.add_span_processor(
                SimpleSpanProcessor(JsonlFileExporter(trace_path))
            )
            logger.info(
                "Application Insights Distro 有効 "
                "(configure_azure_monitor + JSONL エクスポーター)"
            )
            return provider
        except ImportError:
            logger.warning(
                "azure-monitor-opentelemetry が未インストールのため "
                "Application Insights Distro を有効化できません。"
                "JSONL エクスポーターのみで動作します。"
            )

    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(JsonlFileExporter(trace_path)))
    trace.set_tracer_provider(provider)
    return provider


def build_subprocess_telemetry_config(trace_path: Path) -> dict[str, Any] | None:
    """Copilot CLI サブプロセス向けの telemetry 設定を返す。

    CAYENNE_CLI_FILE_EXPORT=true が設定されている場合のみ有効。
    デフォルトでは None を返し、CLI 側のスパン生成を無効化する。
    """
    if not os.getenv("CAYENNE_CLI_FILE_EXPORT", "").lower() == "true":
        return None
    return {
        "exporter_type": "file",
        "file_path": str(trace_path.resolve()),
        "source_name": _SOURCE_NAME,
        "capture_content": True,
    }