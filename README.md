# Job Scraper — 使用說明

## 安裝

```bash
cd job_scraper
pip3 install -r requirements.txt
```

## 設定

金鑰一律用環境變數，不寫在程式碼裡（會被 git 記錄下來）。在專案根目錄建立 `.env`
檔案（已加進 `.gitignore`，不會被 commit）：

```
NOTION_TOKEN=你的 Notion Integration token
GEMINI_API_KEY=你的 Gemini API key
GEMINI_API_KEY_2=備援 Gemini API key（選填）
```

- Notion token 去 https://www.notion.so/my-integrations 建立一個 Integration
- 確認 `config.py` 裡的 `NOTION_DB_JOBS` 和 `NOTION_DB_BIGTECH` 是你 Notion 資料庫的正確 ID

## 執行

```bash
python3 scraper.py
```

執行完畢後去 Notion 的 **Job Applications** 和 **Big Tech Watchlist** 查看新職缺。

## 各來源說明

| 來源 | 說明 |
|---|---|
| GitHub 清單 | Summer 2027 手動維護清單，最即時 |
| Greenhouse | 幾十家科技公司，統一 API |
| Ashby | 另一批科技公司 |
| Lever | Netflix 等少數公司 |
| Workday | AMD/Intel/Nvidia 等硬體/半導體公司 |
| Big Tech | Google/Apple/Amazon/Microsoft/Netflix/Tesla 各家自建 API |
| Simplify | 聚合器，覆蓋 sponsorship 友善的職缺 |

## 自訂設定

所有設定都在 `config.py`：

- **`GREENHOUSE_COMPANIES`** — 新增公司只需要加一行 `"slug": "公司名稱"`
- **`ALLOWED_CYCLES`** — 開放 Fall 2026 就取消那行的註解
- **`CV_SKILLS`** — 調整評分關鍵字
- **`HARD_EXCLUDE`** — 調整硬性排除規則
- **`MIN_SCORE`** — 調整分數門檻（預設 50）

## 自動排程

用 GitHub Actions，每天早上 8am 太平洋時間自動在雲端跑，不佔本機 CPU、電腦關機/
離線都不受影響。設定檔在 `.github/workflows/scraper.yml`，排程時間跟金鑰
（NOTION_TOKEN / GEMINI_API_KEY / GEMINI_API_KEY_2）在 repo 的 Settings → Secrets
and variables → Actions 裡設定。也可以在 GitHub 網頁上手動點 "Run workflow" 臨時
觸發一次。

本機也可以照舊手動跑：

```bash
python3 scraper.py
```
