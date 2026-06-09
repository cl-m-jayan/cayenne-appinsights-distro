"""評価シートへの書き込みを担当するモジュール。"""

from __future__ import annotations

import logging
import random
from pathlib import Path
from typing import Iterable, List, Mapping

import openpyxl

logger = logging.getLogger(__name__)


def write_results_to_excel(
    excel_path: Path,
    results: Iterable[Mapping[str, object]],
    shuffle_results: bool = False,
    column_mapping: Mapping[str, int] | None = None,
) -> None:
    """評価シートに結果を書き込む。

    Args:
        excel_path: 書き込み先の Excel ファイルパス
        results: 書き込むデータのイテラブル
        shuffle_results: 結果をシャッフルするかどうか
        column_mapping: キー→列番号(1始まり)のマッピング。None ならヘッダーから自動構築。
    """
    workbook = openpyxl.load_workbook(excel_path)
    worksheet = workbook["Sheet1"]

    if column_mapping is None:
        column_mapping = _build_column_mapping(worksheet)

    logger.info("列マッピング: %s", column_mapping)

    result_list: List[Mapping[str, object]] = list(results)
    if shuffle_results and len(result_list) > 1:
        result_list = random.sample(result_list, len(result_list))

    logger.info("書き込み対象データ数: %d", len(result_list))

    for row_index, result in enumerate(result_list, start=2):
        for key, value in result.items():
            column = column_mapping.get(key)
            if column is not None:
                worksheet.cell(row=row_index, column=column, value=value)

    workbook.save(excel_path)
    workbook.close()


def _build_column_mapping(worksheet) -> dict:
    """ヘッダー行から列名→列番号のマッピングを生成する。"""
    mapping: dict = {}
    for column in range(1, worksheet.max_column + 1):
        header_value = worksheet.cell(row=1, column=column).value
        if header_value:
            mapping[header_value] = column
    return mapping
