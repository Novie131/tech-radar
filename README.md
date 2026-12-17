# 每日技術雷達（tech-radar）

每天固定時間抓過去 24 小時的**資安／AI／GPU**最新技術資訊，依領域分類後推到你的 **Discord** 頻道。

- **分類零 LLM**：分類用「來源即領域」＋關鍵字標籤，不需要模型。
- **AI 技術摘要（選用）**：設了 `LLM_API_KEY` 就用 LLM 幫每則寫一句繁體中文技術摘要，讓人不用點進去也知道在講什麼；沒設就自動退回顯示 RSS 原生描述。預設走 **NVIDIA NIM** 的 `nvidia/nemotron-3.5-bolt-e4b`，叫不到時自動換 `minimaxai/minimax-m3.1-flash`（OpenAI 相容、免費額度每月 1,000 credits，這工具一天只用 1 次呼叫、月用量約 30）；換 Groq／Gemini 相容端點／地端模型只要改 `LLM_BASE_URL`、`LLM_MODEL`，程式不用動。
- **機器關著也跑**：排程跑在 GitHub Actions。冷卻期天然零成本——只有排程那一刻執行，其他時間什麼都不跑。
- **金鑰安全**：Discord webhook 與 API key 不進程式碼、不進任何 prompt：GitHub 端放 GitHub Secrets，樹莓派端放 `.env`（`chmod 600`，已在 `.gitignore`）。

## 影片深度摘要（選用，Gemini）

`sources.yml` 的「影片」區放 YouTube 頻道 RSS。設了 `GEMINI_API_KEY`，每天會把新影片交給 Gemini API **直接看影片**（不抓字幕，所以 GitHub Actions 的雲端 IP 也能用），每支寫成「一句話／重點／可以直接用的做法／值得追的時事」，一支一則推到 Discord。程式在 `video_digest.py`。

- **額度保護（免費版）**：每次最多 `VIDEO_MAX_PER_RUN`（預設 6）支；超過 `VIDEO_MAX_MINUTES`（預設 90）分鐘或標題像直播回放的跳過；每支間隔 15 秒；遇到 429 等一分鐘重試一次，再失敗就停。
- **模型**：`GEMINI_MODEL` 逗號分隔＝備援順序，叫不到就換下一個。
- **Pi 那條**：跟 GitHub 用同一把 key 會共用同一份免費額度。想讓 Pi 不做，就不填 key 或設 `VIDEO_DIGEST=0`。
- **本機測試**：`.env` 填 `GEMINI_API_KEY` 後跑 `python radar.py --video-test <YouTube網址>`（只摘要一支、不推送）；一般試跑不想花額度就加 `--no-video`。

## 運作

```
每天 08:17（台北）→ 抓各來源過去 24h 的項目 → 去重／濾窗 → 依領域分類 → 推到 Discord → 結束（冷卻到隔天）
```

- 排程：`.github/workflows/daily.yml`，cron `17 0 * * *`（00:17 UTC = 台北 08:17，避開整點壅塞）。
- 主程式：`radar.py`。來源清單：`sources.yml`（可自由增減）。

## 上線設定（一次）

1. 建一個新的 GitHub repo，把這個資料夾的內容推上去。
2. 到 repo 的 **Settings → Secrets and variables → Actions → New repository secret**，新增：
   - 名稱 `GEMINI_API_KEY`，值填 Google AI Studio 的 API key。（選用：有填才會做影片深度摘要）
   - 名稱 `DISCORD_WEBHOOK`，值填你的 Discord 頻道 webhook URL。（必要）
   - 名稱 `LLM_API_KEY`，值填你的 LLM API key（預設用 [NVIDIA NIM](https://build.nvidia.com)，免費、免信用卡，去申請一把）。（選用：有填才會用 LLM 寫技術摘要，沒填就顯示 RSS 原生描述）
3. 到 **Actions** 頁，若提示啟用 workflow 就啟用。
4. 點 **每日技術雷達 → Run workflow** 手動觸發一次，確認 Discord 收到。之後每天 08:17 自動跑。

### 怎麼拿 Discord webhook

Discord 頻道 → 編輯頻道 → 整合 → Webhook → 新增 Webhook → 複製 Webhook URL。它等於「誰拿到就能發文到這個頻道」，所以只放 GitHub Secrets，別貼進程式碼或公開場合。

## 調整

- **改來源**：編輯 `sources.yml`，每個領域底下加／減 `- name/url`。要加新領域就加一個頂層鍵（記得在 `radar.py` 的 `DOMAIN_STYLE` 給它顏色與圖示，沒有也會用預設）。
- **改時間**：改 `daily.yml` 的 cron（UTC）。例如台北 09:00 = `0 1 * * *`。
- **改回看範圍／每區則數**：workflow 裡的 `WINDOW_HOURS`、`MAX_PER_DOMAIN`。
- **本機測試**：`pip install -r requirements.txt` 後 `python radar.py --dry-run`（只印不發）。同資料夾有 `.env` 會自動讀（不覆蓋已設定的環境變數；GitHub Actions 沒有 `.env`，行為不變）。

## 雙軌冗餘：樹莓派（頻道 B）

GitHub 免費排程偶爾會整次跳過、不留紀錄。所以另外讓樹莓派用 cron 跑同一個 repo、發到**另一個頻道 B**；兩條完全獨立，一條漏了另一條還在。Pi 只跑這個輕量腳本（抓 RSS＋呼叫遠端 API），不跑模型。

`pi/run.sh` 幫你處理：
- **自動更新**：每次先 `git pull --ff-only`（失敗就用現有版本照跑）；`requirements.txt` 有變才重裝套件（`.venv`）。
- **一天只發一次**：成功推送後寫 `.state/last_sent`；crontab 排兩個時段，第一個成功，第二個自動略過；第一個因 WiFi 斷線失敗，第二個補發。
- **等網路**：先確認連得到 Discord，最多等約 5 分鐘。
- **網路半通保護**：`.env` 設 `FAIL_IF_NO_FEEDS=1` 時，所有 RSS 都抓不到就不推「今日無新項目」，留給下一個時段。
- **防重疊**：`flock`，上一個時段還在跑就略過。
- Log：`logs/YYYY-MM-DD.log`，只留 30 天。

### 設定步驟（一次）

```bash
# 1. 時區設台北（crontab 用系統時區）
sudo timedatectl set-timezone Asia/Taipei

# 2. 基本套件（Raspberry Pi OS 通常都有，保險起見）
sudo apt update && sudo apt install -y git python3-venv

# 3. 下載（repo 是公開的就免認證；私有的話用 deploy key 或 token）
cd ~ && git clone https://github.com/Novie131/tech-radar.git
cd tech-radar

# 4. 設定 → 填頻道 B 的 DISCORD_WEBHOOK（＋要摘要就填 LLM_API_KEY）
cp .env.example .env && chmod 600 .env
nano .env

# 5. 先試跑（只印不發），再真的發一次確認頻道 B 收到
DRY_RUN=1 pi/run.sh;  tail -30 logs/$(date +%F).log
FORCE=1 pi/run.sh;    tail -5 logs/$(date +%F).log

# 6. 排程：08:17 主時段、09:17 備援（今天已發就自動略過）
crontab -e
```

在 crontab 加這兩行（路徑換成你的 clone 位置，`~` 在 crontab 裡不一定會展開，寫絕對路徑）：

```
17 8 * * * /home/pi/tech-radar/pi/run.sh
17 9 * * * /home/pi/tech-radar/pi/run.sh
```

想更保險可以再加 `17 12 * * *` 之類的時段——反正一天只會發一次。

### 檢查

```bash
cat ~/tech-radar/.state/last_sent          # 今天日期 = 今天已發
tail -20 ~/tech-radar/logs/$(date +%F).log
grep CRON /var/log/syslog | tail           # cron 有沒有觸發（或 journalctl -u cron）
```

### 選配：Pi 用內網 Openclaw 主機的地端模型寫摘要

`.env` 把三個 LLM 變數改指向地端（以 Ollama 為例，其他 OpenAI 相容伺服器同理）：

```
LLM_API_KEY=ollama
LLM_BASE_URL=http://<openclaw主機IP>:11434/v1
LLM_MODEL=qwen2.5:7b-instruct
LLM_TIMEOUT=120
RADAR_LABEL=Pi · 地端 qwen2.5
```

這樣頻道 A（NIM nemotron-3.5-bolt-e4b）和頻道 B（地端模型）每天並排出現，可直接比較摘要品質。地端主機沒開或太慢時，一樣會退回 RSS 描述，不影響推送。

## 第二個推送目標（Openclaw／地端）

`radar.py` 的 `push_openclaw()` 是預留的抽象介面：設了 `OPENCLAW_WEBHOOK` secret 就會一併 POST 同樣的 payload 過去。之後要接你的地端模型／服務（例如讓地端模型重寫成更漂亮的摘要再呈現），從這裡擴充即可，不影響 Discord 這條。

## 安全

- 抓回的內容只當資料解析（去 HTML、不執行其中任何程式或連結）。
- 只往你自己設定的 Discord／Openclaw 推，不送第三方。
- 單一來源抓取失敗只記錄、不中斷整批；缺 webhook 就不送並回報。
