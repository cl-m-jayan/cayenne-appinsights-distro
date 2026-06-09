"""要求仕様データの読み込みと章立て注釈を担当するモジュール。

cayenne-evaluate の requirements_processor.py から移植。
Dify 固有の process_requirements は含まない。
"""

from __future__ import annotations

from pathlib import Path
import re

import pandas as pd

HEADING_ITEM_TYPE = "Heading"
INFO_ITEM_TYPE = "Info"
REQUIREMENT_ITEM_TYPE = "Requirement"
ITEM_TYPE_ALIASES = {
    "heading": HEADING_ITEM_TYPE,
    "info": INFO_ITEM_TYPE,
    "information": INFO_ITEM_TYPE,
    "requirement": REQUIREMENT_ITEM_TYPE,
}
HEADING_ID_PATTERN = re.compile(r"^\d+(?:\.\d+)*$")
# ("7", "1", "3", "2") のように、見出し番号を深さごとのキーへ分解して扱う。
HeadingKey = tuple[str, ...]


def load_requirements_dataframe(
    input_directory: str, input_document: str, sheet_name: str
) -> pd.DataFrame:
    """Excel から要求仕様データを読み込む。

    Args:
        input_directory: 入力ファイルが格納されているディレクトリ
        input_document: 入力 Excel ファイル名
        sheet_name: 読み込むシート名

    Returns:
        章立て情報が付与された要求仕様データフレーム
    """
    excel_path = Path(input_directory) / input_document

    df = pd.read_excel(
        excel_path,
        sheet_name=sheet_name,
        header=0,
        usecols="A:C",
        dtype=str,
    )

    return _annotate_chapter_info(df)


def _normalize_item_type(item_type: str | float | None) -> str | None:
    """Item Type の表記揺れを吸収して内部表現へ正規化する。"""
    if pd.isna(item_type):
        return None

    normalized = str(item_type).strip()
    if not normalized:
        return None

    return ITEM_TYPE_ALIASES.get(normalized.lower(), normalized)


def _parse_heading_key(heading_id: str | float | None) -> HeadingKey | None:
    """Heading の ID 列から階層キーを取り出す。"""
    if pd.isna(heading_id):
        return None

    normalized = str(heading_id).strip()
    if not normalized or not HEADING_ID_PATTERN.fullmatch(normalized):
        return None

    return tuple(normalized.split("."))


def _normalize_text(value: str | float | None) -> str:
    """None / NaN を空文字に寄せて比較・連結しやすくする。"""
    if pd.isna(value):
        return ""

    return str(value).strip()


def _build_heading_context(
    df: pd.DataFrame,
) -> tuple[list[tuple[HeadingKey, ...]], dict[HeadingKey, str], dict[HeadingKey, list[str]]]:
    """各行の見出しパスと見出しごとの補足情報を構築する。

    1 行ずつ順に読み進めながら「現在どの見出し配下にいるか」を current_path で持つ。
    Requirement 行はその時点の current_path を使い、Info 行は最も深い見出しへ紐づける。
    """
    current_path: list[HeadingKey] = []
    row_paths: list[tuple[HeadingKey, ...]] = []
    heading_titles: dict[HeadingKey, str] = {}
    heading_infos: dict[HeadingKey, list[str]] = {}

    for heading_id, raw_item_type, requirement in df[
        ["ID", "Item Type", "Requirement"]
    ].itertuples(index=False, name=None):
        item_type = _normalize_item_type(raw_item_type)

        if item_type == HEADING_ITEM_TYPE:
            heading_key = _parse_heading_key(heading_id)
            if heading_key is not None:
                heading_titles[heading_key] = _normalize_text(requirement)
                heading_infos.setdefault(heading_key, [])
                # 7.1.3.2 のような見出しが来たら、既知の祖先見出し
                # (7, 7.1, 7.1.3) だけを積み直してから自分自身を末尾に置く。
                current_path = [
                    heading_key[:depth]
                    for depth in range(1, len(heading_key))
                    if heading_key[:depth] in heading_titles
                ]
                current_path.append(heading_key)

        # その行が属する見出しパスを保存しておく。
        # これにより Requirement 行では後から current_path をそのまま文字列化できる。
        row_paths.append(tuple(current_path))

        if item_type == INFO_ITEM_TYPE and current_path:
            info_text = _normalize_text(requirement)
            if info_text:
                # Info は常に「現在アクティブな最下位見出し」の補足情報として扱う。
                heading_infos.setdefault(current_path[-1], []).append(info_text)

    return row_paths, heading_titles, heading_infos


def _render_header_info(
    heading_path: tuple[HeadingKey, ...],
    heading_titles: dict[HeadingKey, str],
    heading_infos: dict[HeadingKey, list[str]],
) -> str:
    """見出しパスを `header_info` 向けの文字列に整形する。

    各見出しについて「見出しタイトル -> その見出し直下の info 群」の順に並べ、
    上位階層から下位階層へたどれる形で連結する。
    """
    blocks: list[str] = []

    for heading_key in heading_path:
        title = heading_titles.get(heading_key, "")
        if not title:
            continue

        blocks.append(title)
        info_text = "\n\n".join(heading_infos.get(heading_key, []))
        if info_text:
            blocks.append(info_text)

    return "\n\n".join(blocks).strip()


def _annotate_chapter_info(df: pd.DataFrame) -> pd.DataFrame:
    """データフレームに章立て情報 (header_info 列) を付与する。

    Heading 行の ID 列から見出し階層を抽出し、各行に対応する
    `header_info` を構築する。Info/Information 行は直近の見出しへ紐づける。
    """
    df = df.copy()
    row_paths, heading_titles, heading_infos = _build_heading_context(df)
    df["header_info"] = [
        _render_header_info(heading_path, heading_titles, heading_infos)
        for heading_path in row_paths
    ]

    return df
