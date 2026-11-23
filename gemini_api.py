"""Gemini REST API：雙軌制解析（逐字稿 / 看片模式）。"""
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

MODELS = ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash", "gemini-3-flash-preview"]
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
TIMEOUT = 150  # 單次請求逾時（秒），卡住時更快換下一個模型
RETRY_STATUS = {404, 429, 500, 502, 503, 504}  # 404：模型名稱不存在也換下一個

LONG_VIDEO_THRESHOLD = 45 * 60  # 超過 45 分鐘就分段
SEGMENT_SECONDS = 30 * 60
MAX_PARALLEL = 2  # 分段同時處理數量（太高容易 429/503）

SCHEMA_HINT = (
    '{"tldr": "2句話核心盤勢總結", '
    '"key_takeaways": ["主持人最強調的 3~5 個結論，每條一句話，直接講結論與原因"], '
    '"stocks": [{"name": "2330 台積電（或族群名）", "stance": "看多/看空/中立/觀望", '
    '"note": "理由＋進出場條件/支撐壓力（一句話）"}], '
    '"logic": ["操作邏輯：進出場條件、關鍵價位、資金配置、情境推演（若影片沒提就回傳空陣列）"], '
    '"risks": ["主持人提到的風險或需留意事件（沒有就回傳空陣列）"], '
    '"points": ["[MM:SS] 具體重點（含個股代號、族群、操作邏輯）"]}'
)

RULES = (
    "你是專業的台股財經分析師。請過濾掉純閒聊、打招呼、唱歌、業配與無關投資的內容，"
    "只保留盤勢判讀、個股/族群分析與操作邏輯。\n"
    "輸出必須是『純 JSON』，不得有 markdown 程式碼框或任何額外文字，使用繁體中文。\n"
    f"格式：{SCHEMA_HINT}\n"
    "points 每一條都要以 [MM:SS] 開頭（分鐘可超過 60，例如 [125:30]），"
    "並盡量寫出個股代號（如 2330 台積電）、族群與操作邏輯（進出場條件、支撐壓力、風險）。"
    "tldr 必須剛好 2 句話。\n"
    "key_takeaways 要挑出主持人反覆強調或下結論的重點（3~5 條），讓人不看全片也能掌握立場；"
    "stocks 只列影片中實際討論到的標的，不可編造；"
    "未提及的欄位請回傳空陣列，不要捏造內容。"
)


class GeminiError(RuntimeError):
    pass


def _fmt(seconds: int) -> str:
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise
        return json.loads(text[start : end + 1])


def _extract_text(data: dict) -> str:
    cands = data.get("candidates") or []
    if not cands:
        raise GeminiError(f"沒有 candidates：{json.dumps(data.get('promptFeedback', data), ensure_ascii=False)[:200]}")
    parts = (cands[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text.strip():
        raise GeminiError(f"回應為空（finishReason={cands[0].get('finishReason')}）")
    return text


def generate_json(api_key: str, parts: list, gen_config: dict | None = None) -> dict:
    """依序嘗試 MODELS；429/503/逾時/JSON 無法解析 → 換下一個模型。"""
    gen_config = {**(gen_config or {}), "responseMimeType": "application/json"}
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    last_err = "未知錯誤"

    for model in MODELS:
        url = ENDPOINT.format(model=model)
        config = dict(gen_config)
        for attempt in range(2):  # 第二次僅用於「不支援 thinkingConfig」時移除後重試
            body = {"contents": [{"role": "user", "parts": parts}], "generationConfig": config}
            try:
                resp = requests.post(url, headers=headers, json=body, timeout=TIMEOUT)
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_err = f"{model} 連線/逾時：{type(exc).__name__}"
                print(f"  [Gemini] {last_err}，換下一個模型")
                break

            if resp.status_code == 400 and "thinkingConfig" in config and attempt == 0:
                print(f"  [Gemini] {model} 不接受 thinkingConfig，移除後重試")
                config.pop("thinkingConfig")
                continue
            if resp.status_code in RETRY_STATUS:
                last_err = f"{model} HTTP {resp.status_code}"
                print(f"  [Gemini] {last_err}，換下一個模型")
                break
            if not resp.ok:
                raise GeminiError(f"{model} HTTP {resp.status_code}: {resp.text[:500]}")

            try:
                data = resp.json()
                result = _parse_json(_extract_text(data))
                usage = data.get("usageMetadata") or {}
                if usage:
                    print(
                        f"  [Gemini] 使用模型 {model}｜tokens: "
                        f"輸入 {usage.get('promptTokenCount', '?')} / "
                        f"輸出 {usage.get('candidatesTokenCount', '?')} / "
                        f"合計 {usage.get('totalTokenCount', '?')}"
                    )
                else:
                    print(f"  [Gemini] 使用模型 {model}")
                return result
            except (GeminiError, json.JSONDecodeError, ValueError) as exc:
                last_err = f"{model} 輸出無法解析：{exc}"
                print(f"  [Gemini] {last_err}，換下一個模型")
                break

    raise GeminiError(f"所有模型皆失敗，最後錯誤：{last_err}")


def _normalize(result: dict) -> dict:
    tldr = str(result.get("tldr", "")).strip()
    points = [str(p).strip() for p in (result.get("points") or []) if str(p).strip()]
    if not tldr and not points:
        raise GeminiError("Gemini 回傳內容沒有 tldr 與 points")
    def _strs(key: str) -> list:
        return [str(x).strip() for x in (result.get(key) or []) if str(x).strip()]

    stocks = [s for s in (result.get("stocks") or []) if isinstance(s, (dict, str))]
    return {
        "tldr": tldr,
        "points": points,
        "key_takeaways": _strs("key_takeaways"),
        "stocks": stocks,
        "logic": _strs("logic"),
        "risks": _strs("risks"),
    }


# ---------------- 第一軌：逐字稿 ----------------
def summarize_transcript(api_key: str, title: str, transcript: str) -> dict:
    prompt = (
        f"{RULES}\n\n影片標題：{title}\n"
        "以下是完整逐字稿（含 [MM:SS] 時間軸），請看完整場後整理：\n\n"
        f"{transcript}"
    )
    return _normalize(generate_json(api_key, [{"text": prompt}]))


# ---------------- 第二軌：看片模式 ----------------
def _video_config() -> dict:
    return {
        "mediaResolution": "MEDIA_RESOLUTION_LOW",
        "thinkingConfig": {"thinkingBudget": 0},
    }


def summarize_video(api_key: str, url: str, title: str, duration: int) -> dict:
    if duration <= LONG_VIDEO_THRESHOLD:
        prompt = f"{RULES}\n\n影片標題：{title}\n請觀看這支影片並整理。"
        parts = [{"file_data": {"file_uri": url}}, {"text": prompt}]
        return _normalize(generate_json(api_key, parts, _video_config()))

    # 長片：每 30 分鐘一段，並行處理（同時最多 MAX_PARALLEL 段）
    starts = list(range(0, duration, SEGMENT_SECONDS))
    total = len(starts)

    def run_segment(idx: int, start: int):
        end = min(start + SEGMENT_SECONDS, duration)
        print(f"  [分段] {idx}/{total}：{_fmt(start)} ~ {_fmt(end)} 開始")
        prompt = (
            "你是專業的台股財經分析師。這是一場長時間影片中的其中一段，"
            f"對應整部影片 {_fmt(start)} 到 {_fmt(end)}。\n"
            "請過濾掉純閒聊、唱歌、業配與無關投資的內容，只保留盤勢判讀、個股/族群分析與操作邏輯。\n"
            "若這段幾乎都是閒聊或唱歌，points 回傳空陣列。\n"
            "時間軸請換算成『整部影片的絕對時間』，格式 [MM:SS]（分鐘可超過 60）。\n"
            "輸出純 JSON，繁體中文：{\"points\": [\"[MM:SS] 具體重點（含個股代號、族群、操作邏輯）\"]}"
        )
        parts = [
            {
                "file_data": {"file_uri": url},
                "video_metadata": {"start_offset": f"{start}s", "end_offset": f"{end}s"},
            },
            {"text": prompt},
        ]
        res = generate_json(api_key, parts, _video_config())
        print(f"  [分段] {idx}/{total} 完成")
        return [str(p).strip() for p in (res.get("points") or []) if str(p).strip()]

    results: dict[int, list[str]] = {}
    failed = 0
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
        futures = {pool.submit(run_segment, i, s): i for i, s in enumerate(starts, 1)}
        for fut in as_completed(futures):
            i = futures[fut]
            try:
                results[i] = fut.result()
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"  [分段] 第 {i} 段失敗，略過：{exc}")

    # 依時間順序合併
    segment_points = [p for i in sorted(results) for p in results[i]]
    if not segment_points:
        raise GeminiError(f"所有分段皆無有效內容（失敗 {failed}/{total} 段）")

    print("  [統整] 合併各段重點產出最終 JSON")
    merge_prompt = (
        f"{RULES}\n\n影片標題：{title}\n"
        "以下是依時間順序、已過濾閒聊的各段重點，請統整成最終結果："
        "合併重複內容、保留原本的 [MM:SS] 時間軸與個股代號，並依時間排序，不要過度刪減。\n\n"
        + "\n".join(segment_points)
    )
    return _normalize(generate_json(api_key, [{"text": merge_prompt}]))
