# 每日技術雷達（tech-radar）

每天固定時間抓過去 24 小時的**資安／AI／GPU**最新技術資訊，依領域分類後推到你的 **Discord** 頻道。

- **分類零 LLM**：分類用「來源即領域」＋關鍵字標籤，不需要模型。
- **AI 技術摘要（選用）**：設了 `LLM_API_KEY` 就用 LLM 幫每則寫一句繁體中文技術摘要，讓人不用點進去也知道在講什麼；沒設就自動退回顯示 RSS 原生描述。預設走 **NVIDIA NIM**（OpenAI 相容、免費額度每月 1,000 credits，這工具一天只用 1 次呼叫、月用量約 30）；換 Groq／Gemini 相容端點／地端模型只要改 `LLM_BASE_URL`、`LLM_MODEL`，程式不用動。
- **機器關著也跑**：排程跑在 GitHub Actions。冷卻期天然零成本——只有排程那一刻執行，其他時間什麼都不跑。
- **金鑰安全**：Discord webhook 放 GitHub Secrets，不進程式碼、不進任何 prompt。

## 運作

```
每天 08:00（台北）→ 抓各來源過去 24h 的項目 → 去重／濾窗 → 依領域分類 → 推到 Discord → 結束（冷卻到隔天）
```

- 排程：`.github/workflows/daily.yml`，cron `0 0 * * *`（00:00 UTC = 台北 08:00）。
- 主程式：`radar.py`。來源清單：`sources.yml`（可自由增減）。

## 上線設定（一次）

1. 建一個新的 GitHub repo，把這個資料夾的內容推上去。
2. 到 repo 的 **Settings → Secrets and variables → Actions → New repository secret**，新增：
   - 名稱 `DISCORD_WEBHOOK`，值填你的 Discord 頻道 webhook URL。（必要）
   - 名稱 `LLM_API_KEY`，值填你的 LLM API key（預設用 [NVIDIA NIM](https://build.nvidia.com)，免費、免信用卡，去申請一把）。（選用：有填才會用 LLM 寫技術摘要，沒填就顯示 RSS 原生描述）
3. 到 **Actions** 頁，若提示啟用 workflow 就啟用。
4. 點 **每日技術雷達 → Run workflow** 手動觸發一次，確認 Discord 收到。之後每天 08:00 自動跑。

### 怎麼拿 Discord webhook

Discord 頻道 → 編輯頻道 → 整合 → Webhook → 新增 Webhook → 複製 Webhook URL。它等於「誰拿到就能發文到這個頻道」，所以只放 GitHub Secrets，別貼進程式碼或公開場合。

## 調整

- **改來源**：編輯 `sources.yml`，每個領域底下加／減 `- name/url`。要加新領域就加一個頂層鍵（記得在 `radar.py` 的 `DOMAIN_STYLE` 給它顏色與圖示，沒有也會用預設）。
- **改時間**：改 `daily.yml` 的 cron（UTC）。例如台北 09:00 = `0 1 * * *`。
- **改回看範圍／每區則數**：workflow 裡的 `WINDOW_HOURS`、`MAX_PER_DOMAIN`。
- **本機測試**：`pip install -r requirements.txt` 後 `python radar.py --dry-run`（只印不發）。

## 第二個推送目標（Openclaw／地端）

`radar.py` 的 `push_openclaw()` 是預留的抽象介面：設了 `OPENCLAW_WEBHOOK` secret 就會一併 POST 同樣的 payload 過去。之後要接你的地端模型／服務（例如讓地端模型重寫成更漂亮的摘要再呈現），從這裡擴充即可，不影響 Discord 這條。

## 安全

- 抓回的內容只當資料解析（去 HTML、不執行其中任何程式或連結）。
- 只往你自己設定的 Discord／Openclaw 推，不送第三方。
- 單一來源抓取失敗只記錄、不中斷整批；缺 webhook 就不送並回報。
