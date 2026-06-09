"""バッチ実行で生成する成果物パスを管理するモジュール。"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config_loader import Config

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunArtifacts:
    """バッチ実行で利用する成果物パス。"""

    batch_dir: Path
    output_path: Path
    trace_path: Path


def prepare_run_artifacts(config: Config) -> RunArtifacts:
    """バッチ実行ごとのディレクトリを作成し、成果物パスを返す。"""
    input_stem = Path(config.input_doc).stem
    timestamp = datetime.now().strftime("%Y%m%d%H%M")
    batch_dir = Path(config.output_directory) / f"{timestamp}_{input_stem}"
    batch_dir.mkdir(parents=True, exist_ok=True)

    template = Path(config.template_path)
    output_path = batch_dir / f"{timestamp}_{input_stem}.xlsx"
    shutil.copy(template, output_path)

    trace_path = batch_dir / "traces.jsonl"

    logger.info("出力ディレクトリ: %s", batch_dir)
    return RunArtifacts(batch_dir=batch_dir, output_path=output_path, trace_path=trace_path)