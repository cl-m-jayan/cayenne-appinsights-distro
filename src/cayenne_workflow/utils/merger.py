def merge_search_results(
    *result_sets: list[dict],
    max_items: int = 14,
) -> list[dict]:
    """複数系統の検索結果を統合し、上限数に制限する。

    Dify ワークフローの「検索結果パース」コードノードを再現。

    Args:
        *result_sets: 各 document_category の検索結果
        max_items: 各系統の最大件数

    Returns:
        統合された検索結果 [{title, content}, ...]
    """

    def flatten(arr: list) -> list:
        flat = []
        for x in arr:
            if isinstance(x, list):
                flat.extend(x)
            else:
                flat.append(x)
        return flat

    merged = []
    for results in result_sets:
        merged.extend(flatten(results)[:max_items])

    return [
        {"title": item["title"], "content": item["content"]}
        for item in merged
    ]
