"""Notion API：建立頁面。"""
import requests

PAGES_URL = "https://api.notion.com/v1/pages"
BLOCKS_URL = "https://api.notion.com/v1/blocks/{block_id}/children"
NOTION_VERSION = "2022-06-28"
MAX_TEXT = 2000   # 單一 rich_text 上限
MAX_CHILDREN = 100  # 單次 children 上限


def _rt(text: str) -> list:
    return [{"type": "text", "text": {"content": text[:MAX_TEXT]}}]


def _build_blocks(tldr: str, points: list[str], url: str) -> list:
    blocks = [
        {
            "object": "block",
            "type": "callout",
            "callout": {"rich_text": _rt(tldr or "（無摘要）"), "icon": {"type": "emoji", "emoji": "💡"}},
        },
        {
            "object": "block",
            "type": "heading_2",
            "heading_2": {"rich_text": _rt("盤勢與個股重點整理")},
        },
    ]
    for p in points:
        blocks.append(
            {"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": _rt(p)}}
        )
    blocks.append({"object": "block", "type": "bookmark", "bookmark": {"url": url}})
    return blocks


def create_page(token: str, db_id: str, title: str, tldr: str, points: list[str], video_url: str) -> str:
    """建立頁面並回傳頁面網址。"""
    headers = {
        "Authorization": f"Bearer {token}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }
    blocks = _build_blocks(tldr, points, video_url)
    body = {
        "parent": {"database_id": db_id},
        "properties": {"名稱": {"title": _rt(title)}},
        "children": blocks[:MAX_CHILDREN],
    }
    resp = requests.post(PAGES_URL, headers=headers, json=body, timeout=30)
    if not resp.ok:
        raise RuntimeError(f"Notion 建立頁面失敗 HTTP {resp.status_code}: {resp.text[:500]}")
    page = resp.json()

    # 超過 100 個 block 時分批追加
    rest = blocks[MAX_CHILDREN:]
    for i in range(0, len(rest), MAX_CHILDREN):
        r = requests.patch(
            BLOCKS_URL.format(block_id=page["id"]),
            headers=headers,
            json={"children": rest[i : i + MAX_CHILDREN]},
            timeout=30,
        )
        if not r.ok:
            raise RuntimeError(f"Notion 追加內容失敗 HTTP {r.status_code}: {r.text[:500]}")
    return page["url"]
