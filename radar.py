#!/usr/bin/env python3
"""每日技術情報雷達：抓過去 N 小時的資安／AI／GPU 新資訊，分類後推到 Discord。

設計：
- 零 LLM、零 API key：分類用「來源即領域」，摘要用 RSS 本身的標題與描述。
- 跑在 GitHub Actions（或任何有網路的地方）；Discord webhook 從環境變數讀，不進程式碼。
- 冷卻期天然零成本：只有排程那一刻跑，其餘時間不執行。

環境變數：
- DISCORD_WEBHOOK   Discord 頻道 webhook URL（必要，除非 --dry-run）
- WINDOW_HOURS      回看幾小時（預設 24）
- MAX_PER_DOMAIN    每個領域最多幾則（預設 12）
- SOURCES_FILE      來源檔（預設 sources.yml）
- LLM_API_KEY / LLM_BASE_URL / LLM_MODEL  摘要用 LLM（OpenAI 相容，選用）
- LLM_TIMEOUT       單次摘要呼叫逾時秒數（預設 45；地端模型較慢可調大）
- RADAR_LABEL       附在標題列的標記（選用，例如「Pi · 地端 qwen」，方便兩個頻道並排比較）
- FAIL_IF_NO_FEEDS  設 1 時：所有來源都抓取失敗就不推送、exit 3（Pi 用，讓下個時段重試；GitHub 不設）
- ENV_FILE          .env 路徑（預設與 radar.py 同資料夾的 .env）
- GEMINI_API_KEY    設了就對 YouTube 新影片做「影片深度摘要」（其餘 VIDEO_* 參數見 video_digest.py）

.env：同資料夾有 .env 就讀（KEY=VALUE 一行一個），沒有就照舊。
只補「還沒設」的變數、不覆蓋既有環境變數，所以 GitHub Actions 那條行為不變。

用法：
  python radar.py            # 抓並推送（讀 DISCORD_WEBHOOK）
  python radar.py --dry-run  # 只印出會送的內容，不真的發
  python radar.py --probe-models  # 實測候選摘要模型（能不能叫、多快），不推送
  python radar.py --dry-run --no-video   # 試跑但不呼叫 Gemini（不花影片額度）
  python radar.py --video-test <YouTube網址>  # 只對一支影片做深度摘要並印出，不推送
"""
import argparse
import html
import os
import re
import sys
import time
from datetime import datetime, timezone, timedelta

import feedparser
import requests
import yaml

UA = "Mozilla/5.0 (compatible; tech-radar/1.0; +https://github.com/)"

# 每個領域的顏色（Discord embed 用）與圖示
DOMAIN_STYLE = {
    "資安": (0xE03131, "🛡️"),
    "AI": (0x4263EB, "🤖"),
    "GPU": (0x2F9E44, "🎮"),
    "影片": (0xF03E3E, "🎬"),
}
DEFAULT_COLOR = 0x868E96

# 跨領域關鍵字：某則標題命中別的領域關鍵字時，加一個標籤（不改主領域）
KEYWORDS = {
    "資安": ["cve", "vulnerab", "ransomware", "exploit", "breach", "malware",
             "zero-day", "0-day", "phishing", "backdoor", "漏洞", "資安", "勒索", "外洩"],
    "AI": ["llm", "gpt", "transformer", "diffusion", "neural", "model", "agent",
           "機器學習", "生成式", "模型", "大模型"],
    "GPU": ["gpu", "cuda", "nvidia", "amd", "radeon", "geforce", "rtx", "rocm",
            "driver", "顯卡", "算力", "tensor core"],
}


def log(*a):
    print(*a, file=sys.stderr)


def load_dotenv(path=None):
    """讀 .env：有就讀、沒有照舊。只補還沒設的變數（既有環境變數優先，不覆蓋）。
    不印任何值，避免 webhook / key 出現在 log。回傳實際載入的變數數。"""
    path = path or os.environ.get("ENV_FILE") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), ".env")
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return 0
    n = 0
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        k, sep, v = line.partition("=")
        k, v = k.strip(), v.strip()
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            continue
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]                       # 去成對引號
        else:
            v = re.split(r"\s+#", v, maxsplit=1)[0]   # 去行尾註解（「空白#」之後）
        if k not in os.environ:
            os.environ[k] = v
            n += 1
    return n


def clean_text(s, limit=180):
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", "", s)          # 去 HTML 標籤
    s = html.unescape(s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > limit:
        s = s[:limit].rstrip() + "…"
    return s


def entry_time(e):
    for key in ("published_parsed", "updated_parsed"):
        t = getattr(e, key, None)
        if t:
            return datetime.fromtimestamp(time.mktime(t), tz=timezone.utc)
    return None


def norm_key(title, link):
    base = (link or "").split("?")[0].rstrip("/").lower()
    return base or re.sub(r"\s+", " ", (title or "").strip().lower())


def extra_tags(title, primary):
    low = (title or "").lower()
    tags = [d for d, kws in KEYWORDS.items()
            if d != primary and any(k in low for k in kws)]
    return tags


FEED_STATS = {"ok": 0, "fail": 0}


def fetch(url):
    """抓 feed；失敗回傳 None（不讓單一來源壞掉整批）。"""
    try:
        r = requests.get(url, timeout=25, headers={"User-Agent": UA})
        r.raise_for_status()
        d = feedparser.parse(r.content)
        FEED_STATS["ok"] += 1
        return d
    except Exception as e:
        FEED_STATS["fail"] += 1
        log(f"  ! 抓取失敗 {url}: {e}")
        return None


def collect(sources, cutoff, max_per_domain):
    result = {}
    seen = set()
    for domain, feeds in sources.items():
        items = []
        for feed in feeds or []:
            name, url = feed.get("name", url_host(feed.get("url"))), feed.get("url")
            if not url:
                continue
            kws = [k.lower() for k in (feed.get("keywords") or [])]
            d = fetch(url)
            if not d:
                continue
            for e in d.entries:
                when = entry_time(e)
                if when is None or when < cutoff:
                    continue
                title = clean_text(getattr(e, "title", ""), 200)
                link = getattr(e, "link", "")
                key = norm_key(title, link)
                if not title or key in seen:
                    continue
                if kws:                       # 來源有設關鍵字：標題或摘要都沒命中就跳過
                    hay = (title + " " + clean_text(getattr(e, "summary", ""), 400)).lower()
                    if not any(k in hay for k in kws):
                        continue
                seen.add(key)
                items.append({
                    "title": title,
                    "link": link,
                    "source": name,
                    "when": when,
                    "summary": clean_text(getattr(e, "summary", ""), 160),
                    "tags": extra_tags(title, domain),
                })
        items.sort(key=lambda x: x["when"], reverse=True)
        result[domain] = items[:max_per_domain], len(items)
    return result


def url_host(url):
    m = re.search(r"https?://([^/]+)", url or "")
    return m.group(1) if m else (url or "source")


EMBED_LIMIT = 3900          # Discord 單一 embed description 上限是 4096，留點餘裕


def chunk_lines(lines, limit):
    """把多行切成數頁，每頁字元數不超過 limit（整行為單位，不切半）。"""
    pages, cur, cur_len = [], [], 0
    for ln in lines:
        add = len(ln) + 1
        if cur and cur_len + add > limit:
            pages.append("\n".join(cur))
            cur, cur_len = [], 0
        cur.append(ln)
        cur_len += add
    if cur:
        pages.append("\n".join(cur))
    return pages or [""]


def build_messages(data, window_hours, note=""):
    """回傳一串 Discord 訊息（payload），一個領域一則；過長自動分頁，避免超過上限。"""
    today = datetime.now(timezone.utc).astimezone(
        timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    total = sum(len(v[0]) for v in data.values())
    header = f"📡 **技術雷達** · {today}（台北）· 過去 {window_hours} 小時 · 共 {total} 則"
    label = (os.environ.get("RADAR_LABEL") or "").strip()
    if label:
        header += f" · {label}"
    if note:
        header += f"\n{note}"

    if total == 0:
        return [{"content": header + "\n今日無新項目。"}]

    msgs = [{"content": header}]
    for domain, (items, n) in data.items():
        if not items:
            continue
        color, icon = DOMAIN_STYLE.get(domain, (DEFAULT_COLOR, "•"))
        lines = []
        for it in items:
            tagtxt = "".join(f" `{t}`" for t in it["tags"])
            tm = it["when"].astimezone(timezone(timedelta(hours=8))).strftime("%m/%d %H:%M")
            title = it["title"].replace("[", "(").replace("]", ")")
            summ = (it.get("display_summary") or "").strip()
            summ_line = f"\n　{summ}" if summ else ""
            lines.append(f"• [{title}]({it['link']}){summ_line}\n　_{it['source']} · {tm}_{tagtxt}")
        pages = chunk_lines(lines, EMBED_LIMIT)     # 超過上限就分頁，不截斷、不漏項目
        more = f"（另有 {n - len(items)} 則未列）" if n > len(items) else ""
        for idx, page in enumerate(pages):
            part = f"（{idx + 1}/{len(pages)}）" if len(pages) > 1 else ""
            msgs.append({"embeds": [{
                "title": f"{icon} {domain}（{n}）{part}{more if idx == 0 else ''}",
                "description": page,
                "color": color,
            }]})
    return msgs


def push_discord(payload, webhook):
    r = requests.post(webhook, json=payload, timeout=25)
    if r.status_code >= 400:
        log(f"  ! Discord {r.status_code}：{r.text[:300]}")
    r.raise_for_status()
    return r.status_code


def push_openclaw(payload):
    """第二個推送目標（Openclaw / 地端）佔位：之後接你的地端服務／模型。"""
    url = os.environ.get("OPENCLAW_WEBHOOK")
    if not url:
        return None
    r = requests.post(url, json=payload, timeout=25)
    r.raise_for_status()
    return r.status_code


# 預設走 NVIDIA NIM（OpenAI 相容、免費）。要換 Groq／Gemini 相容端點／地端模型，
# 只要改環境變數 LLM_BASE_URL / LLM_MODEL，程式不用動。
DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
# 可給逗號分隔的多個模型：前一個被下架／帳號叫不到（404/410）就自動換下一個。
# 2026-11-03 用 --probe-models 實測：只有這兩個可用（bolt 2.2s、minimax 13.3s），其餘 404／逾時／空回應。
DEFAULT_MODEL = "nvidia/nemotron-3.5-bolt-e4b,minimaxai/minimax-m3.1-flash"

# --probe-models 預設測的候選（NIM /v1/models 有列，但帳號不一定叫得到，要實測）
PROBE_MODELS = [
    "meta/llama-3.2-11b-vision-instruct", "meta/llama-3.2-90b-vision-instruct",
    "nvidia/nemotron-3.5-lightning-30b-a3b", "nvidia/nemotron-3.5-bolt-e4b",
    "nvidia/nemotron-nano-3-30b-a3b", "nvidia/llama-3.1-nemotron-70b-instruct",
    "z-ai/glm-5.3-flash", "deepseek-ai/deepseek-v4.1-flash", "minimaxai/minimax-m3.1-flash",
    "moonshotai/kimi-k2.6", "mistralai/mistral-large-2-instruct", "openai/gpt-oss-20b",
    "google/gemma-3-12b-it", "google/gemma-4-31b-it",
]


def probe_models():
    """實測每個候選模型：能不能叫、多快、輸出長怎樣。只印結果，不推 Discord。"""
    from concurrent.futures import ThreadPoolExecutor
    key = os.environ.get("LLM_API_KEY")
    if not key:
        log("✘ 沒有 LLM_API_KEY，無法測試")
        return 2
    base = (os.environ.get("LLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    env_list = os.environ.get("LLM_PROBE_MODELS")
    models = [m.strip() for m in env_list.split(",") if m.strip()] if env_list else PROBE_MODELS
    timeout = float(os.environ.get("LLM_TIMEOUT") or 45)
    prompt = ("你是技術新聞編輯。下面有多則新聞，請為每一則寫一句繁體中文技術摘要，每則 40 字以內。"
              "只輸出「編號. 摘要」，一行一則。\n\n"
              "1. NVIDIA announces new CUDA release with improved FP8 support\n"
              "2. Critical RCE vulnerability found in popular VPN appliance, CVE assigned")

    def one(model):
        t0 = time.time()
        try:
            r = requests.post(base + "/chat/completions", timeout=timeout,
                              headers={"Authorization": f"Bearer {key}", "content-type": "application/json"},
                              json={"model": model, "max_tokens": 300, "temperature": 0.3,
                                    "messages": [{"role": "user", "content": prompt}]})
            dt = time.time() - t0
            if r.status_code >= 400:
                return model, f"✘ {r.status_code}", dt, r.text[:80].replace("\n", " ")
            text = (r.json()["choices"][0]["message"].get("content") or "").strip()
            return model, "✔ OK" if text else "△ 空回應", dt, text[:90].replace("\n", " ｜ ")
        except Exception as e:
            return model, "✘ 逾時/錯誤", time.time() - t0, str(e)[:80]

    with ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(one, models))
    print(f"模型實測（{base}，逾時 {timeout:.0f}s）：")
    for model, status, dt, detail in sorted(results, key=lambda x: (not x[1].startswith("✔"), x[2])):
        print(f"{status:8} {dt:5.1f}s  {model}\n           {detail}")
    ok = [m for m, st, _d, _t in sorted(results, key=lambda x: x[2]) if st.startswith("✔")]
    print("\n可用（由快到慢）：" + (",".join(ok) if ok else "無"))
    return 0 if ok else 1


class ModelGone(Exception):
    """這個模型不能用（下架／帳號叫不到 404/410、或回空內容）：換下一個模型，不必重試。"""


def summarize_items(items, api_key, model, base_url):
    """一次呼叫 LLM（OpenAI 相容 /chat/completions）幫所有要顯示的項目各寫一句技術摘要。
    回傳 {index: 摘要}；任何失敗回傳 None，讓呼叫端退回 RSS 描述。"""
    if not items:
        return {}
    listing = "\n".join(
        f"{i+1}. {it['title']}" + (f" —— {it['summary']}" if it.get("summary") else "")
        for i, it in enumerate(items))
    prompt = (
        "你是技術新聞編輯。下面有多則新聞，請為每一則寫一句繁體中文技術摘要，"
        "說明它在講什麼技術、重點是什麼，讓讀者不用點進去也大致知道內容。每則 40 字以內。"
        "只輸出「編號. 摘要」，一行一則，不要任何多餘的話。\n\n" + listing)
    body = {
        "model": model,
        "max_tokens": min(4096, 80 * len(items) + 200),
        "temperature": 0.3,
        "messages": [{"role": "user", "content": prompt}],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "content-type": "application/json",
    }
    url = base_url.rstrip("/") + "/chat/completions"
    text = None
    for attempt in range(2):                      # 逾時等暫時性問題，重試一次
        try:
            r = requests.post(url, json=body, headers=headers, timeout=float(os.environ.get("LLM_TIMEOUT") or 45))
        except Exception as e:                    # 連線錯誤／逾時：可重試
            if attempt == 1:
                log(f"  ! LLM 摘要失敗，退回 RSS 描述：{e}")
                return None
            continue
        if r.status_code in (404, 410):
            raise ModelGone(f"{r.status_code} {r.text[:200]}")
        if r.status_code >= 400:
            log(f"  ! 摘要 API {r.status_code}：{r.text[:300]}")
            if r.status_code < 500 and r.status_code not in (408, 429):
                return None                       # 金鑰錯、參數錯等：重試也沒用
            if attempt == 1:
                return None
            continue
        try:
            text = r.json()["choices"][0]["message"].get("content")
        except Exception as e:
            log(f"  ! 摘要回應格式不對：{e}")
            return None
        if not (text or "").strip():
            # 推理型模型可能把 token 全花在思考、content 是 null：視為這個模型不適用
            raise ModelGone("回應內容是空的（可能是推理型模型）")
        break
    out = {}
    for line in text.splitlines():
        m = re.match(r"\s*(\d+)\s*[.)):：、]\s*(.+)", line)
        if m:
            idx = int(m.group(1)) - 1
            if 0 <= idx < len(items):
                out[idx] = m.group(2).strip()
    return out or None


def attach_summaries(data):
    """替要顯示的每則補上 display_summary：有 API key 用 LLM，否則用 RSS 描述。
    回傳 (LLM 成功則數, 總則數)；沒設 key 或沒項目回傳 None（不需要提示）。"""
    items = [it for (its, _n) in data.values() for it in its]
    if not items:
        return None
    key = os.environ.get("LLM_API_KEY")
    models = [m.strip() for m in (os.environ.get("LLM_MODEL") or DEFAULT_MODEL).split(",") if m.strip()]
    base = os.environ.get("LLM_BASE_URL") or DEFAULT_BASE_URL
    batch = int(os.environ.get("LLM_BATCH") or 8)   # 分批，避免一次太多拖到逾時
    ai = {}
    if key and models:
        done, mi, start = 0, 0, 0
        while start < len(items):
            try:
                res = summarize_items(items[start:start + batch], key, models[mi], base)
            except ModelGone as e:
                log(f"  ! 模型 {models[mi]} 不能用（{e}）")
                mi += 1
                if mi >= len(models):
                    log("  ! 沒有可用的模型了，其餘退回 RSS 描述（請更新 LLM_MODEL）")
                    break
                log(f"  → 改用 {models[mi]}")
                continue                   # 同一批換模型重來
            if res is None:            # 端點無回應：立刻停手，別把整個 job 的時間耗光
                log(f"  ! 摘要中止（原因見上一行），已完成 {done} 則，其餘退回 RSS 描述")
                break
            for li, s in res.items():
                ai[start + li] = s
            done += len(res)
            start += batch
        if done:
            log(f"  ✔ LLM 摘要 {done}/{len(items)} 則（{models[mi]}）")
    for i, it in enumerate(items):
        s = (ai.get(i) or it.get("summary") or "").strip()
        it["display_summary"] = (s[:120].rstrip() + "…") if len(s) > 120 else s
    return (len(ai), len(items)) if (key and models) else None


def summary_note(stat):
    """摘要沒全部成功時，給 Discord 標題列的提示；全部成功或沒啟用 LLM 回傳空字串。"""
    if not stat:
        return ""
    done, total = stat
    if done == 0:
        return "⚠️ 本日未使用 AI 摘要（顯示 RSS 描述；請看 Actions log，必要時勾 probe 重測模型）"
    if done < total:
        return f"⚠️ AI 摘要 {done}/{total} 則，其餘顯示 RSS 描述"
    return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只印出會送的內容，不真的發")
    ap.add_argument("--probe-models", action="store_true", help="只實測候選摘要模型，不抓不推")
    ap.add_argument("--no-video", action="store_true", help="不做影片深度摘要（不花 Gemini 額度）")
    ap.add_argument("--video-test", metavar="URL", help="只對一支 YouTube 影片做深度摘要並印出")
    args = ap.parse_args()

    n_env = load_dotenv()
    if n_env:
        log(f"已從 .env 載入 {n_env} 個設定")
    if args.probe_models:
        return probe_models()
    if args.video_test:
        from video_digest import digest_videos
        if not os.environ.get("GEMINI_API_KEY"):
            log("✘ 缺少 GEMINI_API_KEY（放進 .env 或環境變數）")
            return 2
        res = digest_videos([{"title": "（測試）", "link": args.video_test}])
        for d in res or []:
            print(d["digest"])
        return 0 if res else 1

    window = int(os.environ.get("WINDOW_HOURS") or 24)
    max_per = int(os.environ.get("MAX_PER_DOMAIN") or 12)
    sources_file = os.environ.get("SOURCES_FILE") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "sources.yml")

    with open(sources_file, encoding="utf-8") as f:
        sources = yaml.safe_load(f)

    cutoff = datetime.now(timezone.utc) - timedelta(hours=window)
    log(f"回看 {window} 小時（cutoff {cutoff.isoformat()}），來源檔 {sources_file}")
    data = collect(sources, cutoff, max_per)
    for domain, (items, n) in data.items():
        log(f"  {domain}: {len(items)}/{n} 則")
    if FEED_STATS["ok"] == 0 and os.environ.get("FAIL_IF_NO_FEEDS") == "1":
        log(f"✘ 所有來源（{FEED_STATS['fail']} 個）都抓取失敗，疑似網路問題，不推送")
        return 3

    try:
        stat = attach_summaries(data)
    except Exception as e:                   # 摘要是加分項：任何錯誤都不能擋住推送
        log(f"  ! 摘要發生未預期錯誤，全部退回 RSS 描述：{e!r}")
        n_items = 0
        for its, _n in data.values():
            for it in its:
                n_items += 1
                s = (it.get("summary") or "").strip()
                it["display_summary"] = (s[:120].rstrip() + "…") if len(s) > 120 else s
        stat = (0, n_items) if os.environ.get("LLM_API_KEY") else None
    messages = build_messages(data, window, summary_note(stat))

    if not args.no_video:                    # 影片深度摘要也是加分項：失敗不擋推送
        try:
            from video_digest import digest_videos, build_digest_messages
            digests = digest_videos([it for (its, _n) in data.values() for it in its])
            if digests:
                messages += build_digest_messages(digests)
        except Exception as e:
            log(f"  ! 影片深度摘要發生未預期錯誤，略過：{e!r}")

    if args.dry_run:
        import json
        for m in messages:
            print(json.dumps(m, ensure_ascii=False, indent=2))
        return 0

    webhook = os.environ.get("DISCORD_WEBHOOK")
    if not webhook:
        log("✘ 缺少 DISCORD_WEBHOOK 環境變數（或用 --dry-run）")
        return 2

    sent = failed = 0
    for m in messages:
        try:
            push_discord(m, webhook)
            sent += 1
            time.sleep(0.5)                 # 保守避開 webhook 速率限制
        except Exception as e:
            failed += 1
            log(f"  ! 單則推送失敗：{e}")
    log(f"✔ Discord 推送 {sent}/{len(messages)} 則" + (f"（{failed} 則失敗）" if failed else ""))

    if os.environ.get("OPENCLAW_WEBHOOK"):
        for m in messages:
            try:
                push_openclaw(m)
            except Exception as e:
                log(f"  ! Openclaw 推送失敗：{e}")

    return 2 if sent == 0 else 0


if __name__ == "__main__":
    sys.exit(main())
