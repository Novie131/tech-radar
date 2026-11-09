"""影片深度摘要：把 YouTube 新影片交給 Gemini API 直接「看」，寫成結構化的繁中重點。

- Gemini 直接吃 YouTube 網址（Google 端自己去讀影片），不用抓字幕，
  所以 GitHub Actions 的雲端 IP 被 YouTube 擋字幕的問題不存在。
- 只處理公開影片；免費版每天最多 8 小時 YouTube 影片，所以有片長上限、每次則數上限。
- 這是加分項：任何失敗只記 log、不影響原本的雷達推送。

環境變數（都有預設，只有 GEMINI_API_KEY 必要）：
- GEMINI_API_KEY        Google AI Studio 的 API key；沒設就整個功能關閉
- GEMINI_MODEL          逗號分隔＝備援順序；404 就換下一個
- VIDEO_DIGEST          設 0 關閉（例如 Pi 那條不想跟 GitHub 共用同一份免費額度）
- VIDEO_MAX_PER_RUN     每次最多摘要幾支（預設 6）
- VIDEO_MAX_MINUTES     超過幾分鐘的影片跳過（預設 90；整天的研討會直播一支就會吃光額度）
- VIDEO_GAP_SECONDS     每支之間停幾秒（預設 15；免費版每分鐘次數很低）
- VIDEO_TIMEOUT         單次呼叫逾時秒數（預設 420；實測 16 分鐘的影片要 178 秒）
- VIDEO_SKIP_PATTERN    標題命中這個正規式就跳過（預設擋直播回放）
- GEMINI_THINKING       思考等級 low / medium / high（預設 low：摘要不需要深度推理，省額度）
"""
import os
import re
import sys
import time

import requests

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# 2026-11 免費層可用的 Flash 系列；第一個叫不到（404）就自動換下一個
DEFAULT_MODELS = "gemini-3.8-flash,gemini-3.6-flash,gemini-flash-latest,gemini-3.5-flash-lite"
DEFAULT_SKIP = r"(?i)live\s*stream|livestream|\bday\s*\d\b|full\s+day|keynotes?\s*&"

PROMPT = """你是資深 AI 工程師，幫忙把這支技術演講整理成重點筆記（繁體中文，台灣用語）。

嚴格照這個格式輸出，不要前言、不要結語：

**一句話**：這支影片在講什麼（40 字以內）

**重點**
• 3～5 點核心觀點或做法，每點 60 字以內

**可以直接用的做法**
• 0～3 點具體、可照做的技術手法（架構、參數、流程）；沒有就整段省略

**值得追的時事**
• 0～3 點有時間性的消息（新產品、發布時程、數據）；沒有就整段省略

規則：
- 只寫影片裡真的講到的內容，不要補充你自己的知識。
- 數字、產品名、公司名照講者原話；聽不清楚或不確定就不要寫。
- 講者的主張要寫成「講者認為／某公司表示」，不要寫成既定事實。
- 總長度 900 字以內。"""


class ModelGone(Exception):
    pass


class QuotaExhausted(Exception):
    pass


class BadParams(Exception):
    """400：這個模型不支援進階參數（思考等級、媒體解析度的寫法不同）。"""


def log(*a):
    print(*a, file=sys.stderr)


def is_youtube(link):
    return bool(re.search(r"(youtube\.com/watch\?v=|youtu\.be/)", link or ""))


def video_minutes(link, timeout=15):
    """盡量查片長（分鐘）；查不到回傳 None（RSS 本身沒有片長）。"""
    try:
        r = requests.get(link, timeout=timeout, headers={
            "User-Agent": "Mozilla/5.0", "Accept-Language": "en"})
        m = re.search(r'"lengthSeconds":"(\d+)"', r.text) or \
            re.search(r'"approxDurationMs":"(\d+)"', r.text)
        if not m:
            return None
        v = int(m.group(1))
        return round((v / 1000 if "approxDurationMs" in m.group(0) else v) / 60, 1)
    except Exception:
        return None


def _call(model, key, link, thinking, timeout, plain=False):
    gen = {"temperature": 0.3, "maxOutputTokens": 2048}
    if not plain:
        gen["mediaResolution"] = "MEDIA_RESOLUTION_LOW"   # 約 100 token/秒，省額度
        gen["thinkingConfig"] = {"thinkingLevel": thinking}
    body = {
        "contents": [{"parts": [
            {"fileData": {"fileUri": link, "mimeType": "video/*"}},
            {"text": PROMPT},
        ]}],
        "generationConfig": gen,
    }
    r = requests.post(API.format(model=model), json=body, timeout=timeout,
                      headers={"x-goog-api-key": key, "content-type": "application/json"})
    if r.status_code == 404:
        raise ModelGone(r.text[:200])
    if r.status_code == 429:
        raise QuotaExhausted(r.text[:300])
    if r.status_code == 400 and not plain:
        raise BadParams(r.text[:160])
    if r.status_code >= 400:
        raise RuntimeError(f"{r.status_code} {r.text[:300]}")
    data = r.json()
    parts = (data.get("candidates") or [{}])[0].get("content", {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
    if not text:
        reason = (data.get("candidates") or [{}])[0].get("finishReason")
        raise RuntimeError(f"回應是空的（finishReason={reason}）")
    return text


def digest_videos(items):
    """items：雷達收集到的項目（dict，有 title/link）。回傳 [{title, link, minutes, digest}]。
    沒設 key 或關閉時回傳 None。"""
    key = os.environ.get("GEMINI_API_KEY")
    if not key or os.environ.get("VIDEO_DIGEST") == "0":
        return None
    models = [m.strip() for m in (os.environ.get("GEMINI_MODEL") or DEFAULT_MODELS).split(",") if m.strip()]
    max_n = int(os.environ.get("VIDEO_MAX_PER_RUN") or 6)
    max_min = float(os.environ.get("VIDEO_MAX_MINUTES") or 90)
    gap = float(os.environ.get("VIDEO_GAP_SECONDS") or 15)
    timeout = float(os.environ.get("VIDEO_TIMEOUT") or 420)
    thinking = os.environ.get("GEMINI_THINKING") or "low"
    skip = re.compile(os.environ.get("VIDEO_SKIP_PATTERN") or DEFAULT_SKIP)

    videos = [it for it in items if is_youtube(it.get("link"))]
    if not videos:
        return []
    log(f"影片深度摘要：候選 {len(videos)} 支，上限 {max_n} 支、{max_min:g} 分鐘")
    out, mi, plain, waited = [], 0, False, False
    for it in videos:
        if len(out) >= max_n:
            log(f"  · 已達每次上限 {max_n} 支，其餘略過")
            break
        title, link = it["title"], it["link"]
        if skip.search(title):
            log(f"  · 跳過（標題像直播回放）：{title}")
            continue
        mins = video_minutes(link)
        if mins is not None and mins > max_min:
            log(f"  · 跳過（{mins:g} 分鐘 > {max_min:g}）：{title}")
            continue
        if out:
            time.sleep(gap)
        while True:
            try:
                t0 = time.time()
                text = _call(models[mi], key, link, thinking, timeout, plain)
                log(f"  ✔ {title}（{models[mi]}，{time.time() - t0:.0f}s"
                    + (f"，{mins:g} 分鐘" if mins else "") + "）")
                out.append({"title": title, "link": link, "minutes": mins, "digest": text})
                break
            except ModelGone as e:
                log(f"  ! 模型 {models[mi]} 叫不到（{str(e)[:80]}）")
                mi += 1
                if mi >= len(models):
                    log("  ! 沒有可用的 Gemini 模型了（請更新 GEMINI_MODEL），停止影片摘要")
                    return out
                log(f"  → 改用 {models[mi]}")
            except BadParams as e:
                # 之後每支都直接用基本參數，不再浪費一次請求額度
                log(f"  · 400，之後改用基本參數：{e}")
                plain = True
            except QuotaExhausted as e:
                if not waited:               # 可能只是每分鐘上限：等一分鐘再試一次
                    log("  · 429，等 60 秒再試一次")
                    waited = True
                    time.sleep(60)
                    continue
                log(f"  ! 免費額度用完（429），停止影片摘要：{str(e)[:160]}")
                return out
            except Exception as e:
                log(f"  ! 摘要失敗，略過這支：{title}：{e}")
                break
    return out


def build_digest_messages(digests, limit=3900):
    """每支影片一則 Discord 訊息（一個 embed），避免單則超過長度上限。"""
    msgs = []
    for d in digests or []:
        desc = d["digest"]
        if len(desc) > limit:
            desc = desc[:limit].rstrip() + "…"
        mins = f" · {d['minutes']:g} 分鐘" if d.get("minutes") else ""
        title = d["title"]
        msgs.append({"embeds": [{
            "title": ("🎬 " + title)[:250],
            "url": d["link"],
            "description": desc,
            "color": 0xF03E3E,
            "footer": {"text": f"影片深度摘要 · Gemini{mins}"},
        }]})
    return msgs
