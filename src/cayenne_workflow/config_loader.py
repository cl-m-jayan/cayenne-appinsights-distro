"""設定ファイルの読み込みを担当するモジュール。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict

import yaml


@dataclass
class Config:
    """アプリケーション全体で使用する設定値。"""

    input_doc: str
    input_sheet: str
    input_directory: str
    output_directory: str
    template_path: str
    shuffle_results: bool = False
    column_mapping: Dict[str, int] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Config:
        """辞書から Config インスタンスを生成する。"""
        return cls(
            input_doc=data["input_doc"],
            input_sheet=data["input_sheet"],
            input_directory=data.get("input_directory", "./input"),
            output_directory=data.get("output_directory", "./output"),
            template_path=data["template_path"],
            shuffle_results=bool(data.get("shuffle_results", False)),
            column_mapping=data.get("column_mapping", {}),
        )


def load_config(path: str | Path = "config.yaml") -> Config:
    """YAML 形式の設定ファイルを読み込んで Config を返す。"""
    config_path = Path(path)

    if not config_path.exists():
        raise FileNotFoundError(f"設定ファイルが見つかりません: {config_path}")

    with config_path.open(encoding="utf-8") as fp:
        data = yaml.safe_load(fp) or {}

    if not isinstance(data, dict):
        raise ValueError("設定ファイルの形式が不正です。辞書形式である必要があります。")

    return Config.from_dict(data)
