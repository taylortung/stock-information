"""Gemini REST API：雙軌制解析（逐字稿 / 看片模式）。"""
import json
import re
import time

import requests

MODELS = [
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
]
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
TIMEOUT = 150  # 單次請求逾時（秒），卡住時更快換下一個模型
RETRY_STATUS = {404, 429, 500, 502, 503, 504}  # 404：模型名稱不存在也換下一個

LONG_VIDEO_THRESHOLD = 45 * 60  # 超過 45 分鐘就分段
SEGMENT_SECONDS = 30 * 60
RATE_LIMIT_WAIT = 65   # 每分鐘 TPM/RPM 預設冷卻秒數
MAX_WAIT_SECONDS = 90  # 單次冷卻等待上限（超過 180 秒代表是『每日額度』耗盡，不等待、直接跳過該模型）
DAILY_DELAY_THRESHOLD = 180
MAX_RETRY_ROUNDS = 4   # 所有模型皆 429/503 時，最多等待重試幾輪（含首次共 4 輪）
_EXHAUSTED_MODELS: set[str] = set()  # 本次執行中已 404 或今日額度耗盡的模型

SCHEMA_HINT = (
    '{"tldr": "2~3句核心盤勢總結（共約70~100字，關鍵數字與位階可用 **粗體** 標記）", '
    '"key_takeaways": ["**核心結論關鍵字**：完整寫出主持人的判斷依據、因果邏輯與具體數據（每條2句約60~95字，共3~4條）"], '
    '"stocks": [{"name": "2330 台積電（每檔有單獨講到的個股必須各自獨立一筆，禁止多檔合併成一列）", "stance": "看多/看空/中立/觀望", '
    '"key_level": "簡短關鍵觀察位（15字內，例如：前高 415 元 / 守月線）", '
    '"reason": "看多或看空的詳細理由（產業供需、營收、籌碼與數據，關鍵數字用 **粗體**，2句約45~80字）", '
    '"strategy": "具體操作策略與關鍵價位（進出場條件、均線或支撐壓力，關鍵價位用 **粗體**，約35~65字）"}], '
    '"host_trades": ["**操作動作・標的**：主持人在節目中透露自己本人實際做的操作（買進/加碼/減碼/停利/停損/續抱/現金水位），寫出價位時機與考量（每條2句約55~90字，沒提回空陣列）"], '
    '"logic": ["**策略主題**：操作邏輯、資金配置或情境推演（每條2句約55~90字，2~3條，不與其他區塊重複）"], '
    '"highlights": ["**獨門觀察主題**：特殊市場現象、產業內幕、主力手法、歷史對照或心態叮嚀（每條2句約60~95字，1~3條，沒提回空陣列）"], '
    '"risks": ["**風險項目**：具體風險、轉弱訊號或應避開的標的與原因（每條2句約50~80字，1~3條，沒提回空陣列）"], '
    '"action": ["**行動方向**：給觀眾接下來的具體觀察重點或操作應對（每條2句約50~80字，2~3條，沒提回空陣列）"], '
    '"points": ["[MM:SS] **段落主題**：記錄該段核心論點、個股推理與關鍵數據價位（2句完整說明，約60~95字）"]}'
)

RULES = (
    "你是專業的台股財經分析師，負責把長篇財經影片整理成『見解完整、有因果細節、同時條理分明好讀』的投資筆記。\n"
    "請過濾掉純閒聊、打招呼、唱歌、業配與無關投資的內容，完整保留主持人的分析推論過程、獨到見解與特別提到的市場細節。\n"
    "輸出必須是『純 JSON』，不得有 markdown 程式碼框或任何額外文字，使用繁體中文。\n"
    f"格式：{SCHEMA_HINT}\n"
    "【重要品質要求——有深度但不重複】：\n"
    "1. 禁止寫『基本面佳、逢低佈局、注意風險、走勢強勁、持續觀察』這類有看跟沒看一樣的空話！"
    "每一點都要寫出『為什麼』與『具體數字/位階』，用 2 句把前因後果講清楚。\n"
    "2. 各區塊彼此互補、不要重複講同一件事（例如已寫在核心見解或實戰操作的細節，不要在操作邏輯、行動建議再整段重寫一次），讓整份筆記讀起來充實但不囉唆。\n"
    "3. key_takeaways、host_trades、logic、highlights、risks、action、points 每條都必須是『純字串』（嚴禁再包成 {...} 物件，只有 stocks 才用物件），"
    "開頭請用『**關鍵字**：』並接著 2 句完整白話說明（不要加多餘 Emoji 或【】括號），內文中的關鍵價位、均線、成數與漲跌幅請用 **粗體** 標記（例如 **415 元**、**月線**、**5～6 成**）。\n"
    "4. stocks 嚴格遵守『個股分開列』原則：只要主持人有分別講到不同個股（即使是同一個族群裡的多檔個股，如散熱、CoWoS、AI 伺服器中的個別公司），"
    "每一檔有單獨評論的個股都必須在 stocks 拆成獨立的一筆，各自寫清楚該股的 reason 與 strategy，絕對禁止把多檔個股合併塞在同一列！"
    "只有當主持人純談整體族群、完全沒分析個別公司時，才以族群名稱列一筆。stance 僅限『看多／看空／中立／觀望』。\n"
    "5. host_trades 專門記錄主持人在節目裡提到『自己本人實際做了哪些操作或目前持股部位動態』"
    "（例如：買進/加碼/減碼/獲利了結/續抱/現金水位調整等），寫清楚標的、動作、價位/時機與原因；沒提到自身實際操作就回空陣列。\n"
    "6. highlights 請捕捉特殊觀察、產業小故事、主力/外資手法、歷史對照、反市場觀點或心態教學。\n"
    "7. points 每一條都要以 [MM:SS] 開頭（分鐘可超過 60，例如 [125:30]），接著『【段落主題】』與精煉重點。\n"
    "8. tldr 保持 2 句話，供 LINE 推播快速閱讀；未提及的欄位回傳空陣列，不要捏造內容。"
)


class GeminiError(RuntimeError):
    pass


class BudgetExceededError(GeminiError):
    pass


MONTHLY_BUDGET_LIMIT_USD = 9.0  # 每月 $10 贈金，達 $9.00（剩 $1.00）自動煞車
# 各模型每百萬 tokens 費率 (input_usd, output_usd)；未列出的模型預設採最高標 ($0.50, $3.00) 保守估算
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.0-flash": (0.10, 0.40),
}
DEFAULT_PRICING_PER_1M = (0.50, 3.00)

_USAGE: dict = {
    "month": "",
    "cost_usd": 0.0,
    "input_tokens": 0,
    "output_tokens": 0,
    "calls": 0,
    "alerted": False,
}


def set_usage_state(usage: dict | None, current_month: str) -> dict:
    """載入或跨月重置當月用量狀態。"""
    global _USAGE
    usage = usage or {}
    if usage.get("month") == current_month:
        _USAGE = {
            "month": current_month,
            "cost_usd": round(float(usage.get("cost_usd") or 0.0), 6),
            "input_tokens": int(usage.get("input_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or 0),
            "calls": int(usage.get("calls") or 0),
            "alerted": bool(usage.get("alerted", False)),
        }
    else:
        _USAGE = {
            "month": current_month,
            "cost_usd": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
            "calls": 0,
            "alerted": False,
        }
    return dict(_USAGE)


def get_usage_state() -> dict:
    return dict(_USAGE)


def estimate_call_cost(model: str, prompt_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = MODEL_PRICING_PER_1M.get(model, DEFAULT_PRICING_PER_1M)
    return (max(prompt_tokens, 0) * in_rate + max(output_tokens, 0) * out_rate) / 1_000_000.0


def check_budget() -> None:
    if _USAGE["cost_usd"] >= MONTHLY_BUDGET_LIMIT_USD:
        raise BudgetExceededError(
            f"本月 Gemini 估算花費已達 ${_USAGE['cost_usd']:.4f} USD"
            f"（安全上限 ${MONTHLY_BUDGET_LIMIT_USD:.2f} USD，保留 $1 緩衝），已自動暫停呼叫"
        )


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


def _parse_retry_delay(resp_text: str) -> int | None:
    m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', resp_text or "")
    return int(float(m.group(1))) if m else None


def _is_daily_quota(resp_text: str, delay: int | None) -> bool:
    if delay is not None and delay > DAILY_DELAY_THRESHOLD:
        return True
    return "PerDay" in (resp_text or "") or "per_day" in (resp_text or "").lower()


def generate_json(api_key: str, parts: list, gen_config: dict | None = None) -> dict:
    """依序嘗試 MODELS；區分每日額度耗盡（直接跳過該模型）與每分鐘限流（短等待重試）。"""
    check_budget()
    gen_config = {**(gen_config or {}), "responseMimeType": "application/json"}
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    last_err = "未知錯誤"

    for round_idx in range(MAX_RETRY_ROUNDS):
        active_models = [m for m in MODELS if m not in _EXHAUSTED_MODELS]
        if not active_models:
            break
        hit_rate_limit = False
        short_waits: list[int] = []

        with requests.Session() as session:
            for model in active_models:
                url = ENDPOINT.format(model=model)
                config = dict(gen_config)
                for attempt in range(2):  # 第二次僅用於「不支援 thinkingConfig」時移除後重試
                    body = {"contents": [{"role": "user", "parts": parts}], "generationConfig": config}
                    try:
                        resp = session.post(url, headers=headers, json=body, timeout=TIMEOUT)
                    except (requests.Timeout, requests.ConnectionError) as exc:
                        hit_rate_limit = True
                        short_waits.append(RATE_LIMIT_WAIT)
                        last_err = f"{model} 連線/逾時：{type(exc).__name__}"
                        print(f"  [Gemini] {last_err}，換下一個模型")
                        break

                    if resp.status_code == 400 and "thinkingConfig" in config and attempt == 0:
                        print(f"  [Gemini] {model} 不接受 thinkingConfig，移除後重試")
                        config.pop("thinkingConfig")
                        continue

                    if resp.status_code == 404:
                        _EXHAUSTED_MODELS.add(model)
                        last_err = f"{model} HTTP 404"
                        print(f"  [Gemini] {model} HTTP 404（模型不可用），略過")
                        break

                    if resp.status_code in (429, 503):
                        delay = _parse_retry_delay(resp.text)
                        if resp.status_code == 429 and _is_daily_quota(resp.text, delay):
                            _EXHAUSTED_MODELS.add(model)
                            last_err = f"{model} 今日免費額度已用完 (HTTP 429 Daily Quota)"
                            print(f"  [Gemini] {last_err}，換下一個模型")
                        else:
                            hit_rate_limit = True
                            base = delay if delay is not None else RATE_LIMIT_WAIT
                            candidate_wait = min(max(base + 5, 30), MAX_WAIT_SECONDS)
                            short_waits.append(candidate_wait)
                            last_err = f"{model} HTTP {resp.status_code}"
                            print(f"  [Gemini] {last_err}（暫時限流），換下一個模型")
                        break

                    if resp.status_code in RETRY_STATUS:
                        hit_rate_limit = True
                        short_waits.append(RATE_LIMIT_WAIT)
                        last_err = f"{model} HTTP {resp.status_code}"
                        print(f"  [Gemini] {last_err}，換下一個模型")
                        break

                    if resp.status_code in (401, 403):
                        raise GeminiError(f"{model} 認證失敗 HTTP {resp.status_code}: {resp.text[:500]}")

                    if not resp.ok:
                        last_err = f"{model} HTTP {resp.status_code}: {resp.text[:200]}"
                        print(f"  [Gemini] {last_err}，換下一個模型")
                        break

                    data = {}
                    try:
                        data = resp.json()
                        result = _parse_json(_extract_text(data))
                        usage = data.get("usageMetadata") or {}
                        in_tok = int(usage.get("promptTokenCount") or 0)
                        out_tok = int(usage.get("candidatesTokenCount") or 0) + int(usage.get("thoughtsTokenCount") or 0)
                        call_cost = estimate_call_cost(model, in_tok, out_tok)
                        _USAGE["input_tokens"] += in_tok
                        _USAGE["output_tokens"] += out_tok
                        _USAGE["cost_usd"] = round(_USAGE["cost_usd"] + call_cost, 6)
                        _USAGE["calls"] += 1
                        if usage:
                            print(
                                f"  [Gemini] 使用模型 {model}｜tokens: "
                                f"輸入 {in_tok} / 輸出 {out_tok} / "
                                f"合計 {usage.get('totalTokenCount', in_tok + out_tok)}｜"
                                f"本次約 ${call_cost:.4f}（本月累計 ${_USAGE['cost_usd']:.4f} / ${MONTHLY_BUDGET_LIMIT_USD:.2f} USD）"
                            )
                        else:
                            print(f"  [Gemini] 使用模型 {model}")
                        return result
                    except (GeminiError, json.JSONDecodeError, ValueError) as exc:
                        cands = data.get("candidates") or []
                        finish = cands[0].get("finishReason") if cands else None
                        suffix = f"（finishReason={finish}）" if finish else ""
                        last_err = f"{model} 輸出無法解析{suffix}：{exc}"
                        print(f"  [Gemini] {last_err}，換下一個模型")
                        break

        remaining_models = [m for m in MODELS if m not in _EXHAUSTED_MODELS]
        if hit_rate_limit and remaining_models and round_idx < MAX_RETRY_ROUNDS - 1:
            wait_sec = min(short_waits) if short_waits else RATE_LIMIT_WAIT
            print(
                f"  [Gemini] 觸發每分鐘免費額度上限 (429/503)，"
                f"等待 {wait_sec} 秒讓每分鐘額度重置後重試 ({round_idx + 1}/{MAX_RETRY_ROUNDS - 1})..."
            )
            time.sleep(wait_sec)
        else:
            break

    raise GeminiError(f"所有模型皆失敗，最後錯誤：{last_err}")


def _unwrap_str(x) -> str:
    """若 Gemini 把字串陣列包成 {'trade': '...'} 等 dict，拆出純文字避免印出 Python dict。"""
    if isinstance(x, dict):
        vals = [str(v).strip() for v in x.values() if str(v).strip()]
        if not vals:
            return ""
        if len(vals) == 1:
            return vals[0]
        ts = str(x.get("time") or x.get("timestamp") or "").strip()
        body = "：".join(
            str(v).strip()
            for k, v in x.items()
            if k not in ("time", "timestamp") and str(v).strip()
        )
        if ts:
            ts_tag = ts if ts.startswith("[") else f"[{ts}]"
            return f"{ts_tag} {body}".strip()
        return "：".join(vals)
    return str(x).strip()


def _normalize(result: dict) -> dict:
    tldr = _unwrap_str(result.get("tldr", ""))
    points = [s for p in (result.get("points") or []) if (s := _unwrap_str(p))]
    if not tldr and not points:
        raise GeminiError("Gemini 回傳內容沒有 tldr 與 points")

    def _strs(key: str) -> list:
        return [s for x in (result.get(key) or []) if (s := _unwrap_str(x))]

    stocks = [s for s in (result.get("stocks") or []) if isinstance(s, (dict, str))]
    return {
        "tldr": tldr,
        "points": points,
        "key_takeaways": _strs("key_takeaways"),
        "stocks": stocks,
        "host_trades": _strs("host_trades"),
        "logic": _strs("logic"),
        "highlights": _strs("highlights"),
        "risks": _strs("risks"),
        "action": _strs("action") or _strs("actions"),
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

    # 長片：每 30 分鐘一段，依序處理（避免同時請求衝破免費版每分鐘 TPM 上限）
    starts = list(range(0, duration, SEGMENT_SECONDS))
    total = len(starts)

    def run_segment(idx: int, start: int):
        end = min(start + SEGMENT_SECONDS, duration)
        print(f"  [分段] {idx}/{total}：{_fmt(start)} ~ {_fmt(end)} 開始")
        prompt = (
            "你是專業的台股財經分析師。這是一場長時間影片中的其中一段，"
            f"對應整部影片 {_fmt(start)} 到 {_fmt(end)}。\n"
            "請過濾掉純閒聊、唱歌、業配與無關投資的內容，只保留盤勢判讀、個股/族群分析、操作邏輯、主持人自身實戰操作與特別分享的觀察或故事。\n"
            "若這段幾乎都是閒聊或唱歌，points 回傳空陣列。\n"
            "時間軸請換算成『整部影片的絕對時間』，格式 [MM:SS]（分鐘可超過 60）。\n"
            "【重要】每條請以『[MM:SS] 【段落主題】』開頭，並用 2~3 句完整記錄主持人的推論因果、看好/看壞的具體理由、"
            "提到的數據/價位/均線/籌碼細節，以及任何特別提及的市場觀察或故事；"
            "若主持人分別講了多檔個股，必須逐檔分開記錄各自的論點與價位（不可合併成一句帶過）；"
            "若主持人提到自己本人的操作（買進/賣出/減碼/停損/續抱/部位調整），務必明確標註『主持人自身操作』與價位/原因細節，切勿只寫簡略空泛的短語。\n"
            "輸出純 JSON，繁體中文：{\"points\": [\"[MM:SS] 【段落主題】詳細論點、逐檔個股理由、主持人自身操作與特別觀察\"]}"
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
    for idx, start in enumerate(starts, 1):
        try:
            results[idx] = run_segment(idx, start)
        except BudgetExceededError:
            raise
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  [分段] 第 {idx} 段失敗，略過：{exc}")

    # 依時間順序合併
    segment_points = [p for i in sorted(results) for p in results[i]]
    if not segment_points or failed > total // 2:
        raise GeminiError(f"分段失敗過多（失敗 {failed}/{total} 段），中止以避免產出殘缺筆記")

    print("  [統整] 合併各段重點產出最終 JSON")
    merge_prompt = (
        f"{RULES}\n\n影片標題：{title}\n"
        "以下是依時間順序、從各分段擷取出的詳細重點。請統整成最終 JSON：\n"
        "合併重複的段落，但務必『完整保留』主持人的詳細推論依據、個股看好/看壞理由、具體數字與價位、以及特別提及的市場觀察，"
        "不可濃縮成空泛短語；務必將每檔有個別分析的個股在 stocks 拆開成獨立一列（禁止合併），並將主持人自身實際操作完整收錄至 host_trades；保留 [MM:SS] 時間軸並依時間排序。\n\n"
        + "\n".join(segment_points)
    )
    return _normalize(generate_json(api_key, [{"text": merge_prompt}]))
