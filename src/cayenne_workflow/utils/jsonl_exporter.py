"""CLI 互換の JSONL ファイルスパンエクスポーター。

Copilot SDK CLI が traces.jsonl に出力するのと同じスキーマで
Python 側のスパンを同一ファイルに追記する。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Sequence

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult


class JsonlFileExporter(SpanExporter):
    """スパンを JSONL 形式でファイルに追記するエクスポーター。"""

    def __init__(self, file_path: str | Path) -> None:
        self._path = Path(file_path)
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            with self._lock, open(self._path, "a", encoding="utf-8") as f:
                for span in spans:
                    f.write(json.dumps(self._span_to_dict(span), ensure_ascii=False))
                    f.write("\n")
            return SpanExportResult.SUCCESS
        except Exception:
            return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True

    @staticmethod
    def _ns_to_pair(ns: int) -> list[int]:
        """ナノ秒タイムスタンプを [seconds, nanoseconds] ペアに変換する。"""
        return [ns // 1_000_000_000, ns % 1_000_000_000]

    @staticmethod
    def _format_id(val: int, width: int) -> str:
        return format(val, f"0{width}x")

    def _span_to_dict(self, span: ReadableSpan) -> dict:
        ctx = span.get_span_context()
        parent = span.parent

        return {
            "type": "span",
            "traceId": self._format_id(ctx.trace_id, 32),
            "spanId": self._format_id(ctx.span_id, 16),
            "parentSpanId": self._format_id(parent.span_id, 16) if parent else "",
            "name": span.name,
            "kind": span.kind.value if span.kind else 0,
            "startTime": self._ns_to_pair(span.start_time or 0),
            "endTime": self._ns_to_pair(span.end_time or 0),
            "attributes": dict(span.attributes) if span.attributes else {},
            "status": {"code": span.status.status_code.value if span.status else 0},
            "events": [
                {
                    "name": e.name,
                    "attributes": dict(e.attributes) if e.attributes else {},
                    "time": self._ns_to_pair(e.timestamp or 0),
                    "droppedAttributesCount": 0,
                }
                for e in (span.events or [])
            ],
            "resource": {
                "attributes": dict(span.resource.attributes) if span.resource else {},
                "schemaUrl": getattr(span.resource, "schema_url", "") or "",
            },
            "instrumentationScope": {
                "name": span.instrumentation_scope.name if span.instrumentation_scope else "",
                "version": span.instrumentation_scope.version if span.instrumentation_scope else "",
            },
        }
