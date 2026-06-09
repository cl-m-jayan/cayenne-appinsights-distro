"""ナレッジベース検索インターフェース。

Azure AI Search のハイブリッド検索 (BM25 + ベクトル検索) を使用する。
環境変数が未設定の場合はダミーデータにフォールバックする。
"""

from __future__ import annotations

import logging
import os

from dotenv import load_dotenv

from .dummy_data import DUMMY_DESIGN, DUMMY_PROCESS, DUMMY_SPEC

load_dotenv()

logger = logging.getLogger(__name__)
logging.getLogger("azure").setLevel(logging.WARNING)

_DEFAULT_TOP_PER_QUERY = 3
_K_NEAREST_NEIGHBORS = 50


def _get_env() -> tuple[str, str, str] | None:
    """Azure AI Search の接続情報を環境変数から取得する。

    Returns:
        (endpoint, key, index_name) または未設定時は None
    """
    endpoint = os.getenv("AZURE_SEARCH_SERVICE_ENDPOINT")
    key = os.getenv("AZURE_SEARCH_API_KEY")
    index_name = os.getenv("INDEX_NAME")
    if not all([endpoint, key, index_name]):
        return None
    return endpoint, key, index_name


def _search_single_query(
    query: str,
    endpoint: str,
    key: str,
    index_name: str,
    document_category: str,
    top_per_query: int,
) -> list[dict]:
    """単一クエリに対してハイブリッド検索を実行する。"""
    from azure.core.credentials import AzureKeyCredential
    from azure.search.documents import SearchClient
    from azure.search.documents.models import VectorizableTextQuery

    client = SearchClient(endpoint, index_name, AzureKeyCredential(key))

    vector_query = VectorizableTextQuery(
        text=query,
        k_nearest_neighbors=_K_NEAREST_NEIGHBORS,
        fields="chunk_vector",
    )

    results = client.search(
        search_text=query,
        vector_queries=[vector_query],
        select=["id", "item_name", "chunk"],
        top=top_per_query,
        filter=f"document_category eq '{document_category}'",
    )

    hits = []
    for doc in results:
        hits.append({
            "id": doc.get("id", ""),
            "title": doc.get("item_name", ""),
            "content": doc.get("chunk", ""),
        })
    return hits


async def search_knowledge(
    queries: list[str], document_category: str, top_per_query: int = _DEFAULT_TOP_PER_QUERY
) -> list[dict]:
    """ナレッジベースを検索する。

    Azure AI Search のハイブリッド検索 (BM25 テキスト検索 + 統合ベクトル化) を実行し、
    結果を統合して返す。単一インデックスに対して document_category でフィルタリングする。
    環境変数が未設定の場合はダミーデータにフォールバックする。

    Args:
        queries: 検索クエリのリスト（semantic_query）
        document_category: "spec" | "design" | "process"
        top_per_query: 1クエリあたりの取得件数

    Returns:
        検索結果のリスト [{title, content}, ...]
    """
    env = _get_env()
    if env is None:
        logger.warning("Azure AI Search の環境変数が未設定です。ダミーデータを使用します。")
        dummy_data = {
            "spec": DUMMY_SPEC,
            "design": DUMMY_DESIGN,
            "process": DUMMY_PROCESS,
        }
        return dummy_data.get(document_category, [])[:top_per_query]

    endpoint, key, index_name = env

    if not queries:
        return []

    seen_ids: set[str] = set()
    merged: list[dict] = []

    for query in queries:
        try:
            hits = _search_single_query(
                query,
                endpoint,
                key,
                index_name,
                document_category,
                top_per_query,
            )
        except Exception:
            logger.exception("Azure AI Search クエリ失敗: %s", query)
            continue

        for hit in hits:
            doc_id = hit["id"]
            if doc_id not in seen_ids:
                seen_ids.add(doc_id)
                merged.append({"title": hit["title"], "content": hit["content"]})

    return merged
