import json
import re


def parse_json_response(
    content: str, extract_key: str | None = None
) -> dict | list:
    """LLMレスポンスからJSONを抽出してパースする。

    ```json ... ``` ブロックがあればその中身を、なければ全体をJSONとしてパースする。

    Args:
        content: LLMの応答テキスト
        extract_key: 指定時はパース結果から該当キーの値を返す

    Returns:
        パースされたdict/list。パース失敗時はフォールバック値を返す。
    """
    if not content:
        return [] if extract_key else {}

    # ```json ... ``` ブロックを抽出
    json_match = re.search(r"```json\s*([\s\S]*?)\s*```", content)
    json_str = json_match.group(1) if json_match else content

    try:
        parsed = json.loads(json_str.strip())
        if extract_key:
            return parsed.get(extract_key, parsed)
        return parsed
    except json.JSONDecodeError:
        return [] if extract_key else {"raw": content}
