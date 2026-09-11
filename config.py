"""
config.py — 所有設定集中在這裡，其他檔案不需要改
"""

import os
from dotenv import load_dotenv

# 本機開發用：讀取專案根目錄的 .env（不會被 git 追蹤，見 .gitignore）。
# GitHub Actions 上跑的時候沒有 .env 檔，環境變數是從 repo 的 Secrets 注入，
# load_dotenv() 在那種情況下找不到檔案就直接跳過，不影響。
load_dotenv()

# ─── Notion ───────────────────────────────────────────────────────────────────
# 金鑰一律從環境變數讀，不要寫死在程式碼裡（推上 GitHub 的話會被存進 git 紀錄）。
# 本機：填在專案根目錄的 .env 檔案裡（NOTION_TOKEN=...）
# GitHub Actions：設定成 repo 的 Secrets
NOTION_TOKEN = os.environ.get("NOTION_TOKEN", "")

# Job Applications 資料庫 ID（Job Post Dump 底下那個）
NOTION_DB_JOBS = "ff653c6e75b2835d9ef5014ea4517eb3"

# Big Tech Watchlist 資料庫 ID
NOTION_DB_BIGTECH = "44853c6e75b28207bdb581395e4b68ee"

# ─── Gemini Embedding（semantic scoring 用）──────────────────────────────────
# 免費申請：https://aistudio.google.com/apikey
# 金鑰從環境變數讀（本機用 .env，GitHub Actions 用 Secrets），不寫死在程式碼裡
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

# 備援 key（另一個 Google 帳號申請的，額度是獨立的）。GEMINI_API_KEY 額度用完
# （HTTP 429）就自動換這把繼續跑，兩把都用完才真的失敗——見 scorer.py 的
# _post_gemini_with_fallback()。同一組 embedding/生成模型，不同帳號的 key
# 混用完全沒問題，不像換成別家 provider 那樣會有向量空間不相容的問題。
GEMINI_API_KEY_2 = os.environ.get("GEMINI_API_KEY_2", "")
GEMINI_API_KEYS = [k for k in [GEMINI_API_KEY, GEMINI_API_KEY_2] if k]

GEMINI_EMBEDDING_MODEL = "models/gemini-embedding-001"
GEMINI_EMBEDDING_URL = f"https://generativelanguage.googleapis.com/v1beta/{GEMINI_EMBEDDING_MODEL}:embedContent"

# 語意分數在最終分數裡佔的權重（0~1）。0.3 = 關鍵字 70% + 語意 30%
SEMANTIC_WEIGHT = 0.3

# ─── Gemini 推理式 CV 評分（借鑑 career-ops 的 A-H 評分框架，簡化成單一 A-E 等第）──
# 跟上面的 embedding 用途不同：這個是打給會推理的生成模型，讀完整份 JD 跟履歷
# 摘要後給一個 A-E 等第 + 一句話理由，寫進 Notion 讓 Dennis 自己判斷要不要投，
# 不是拿來取代 should_include() 的篩選（cycle/US/簽證/關鍵字分數還是照舊）。
# 只對已經通過篩選、準備寫進 Notion 的職缺才打這支 API，避免每次執行對成千上
# 百筆候選職缺都打一次 LLM，額度/時間都撐不住。
#
# 2026-08 用 gemini-3.6-flash 實測，免費版每日額度大概只有 20~40 次左右
# （433 筆候選裡只有 30 筆評到分）。換成 gemini-flash-lite-latest 這種
# 輕量模型——Google 沒有公開免費版每個模型的每日上限，不確定會不會比較高，
# 但反正也是免費的，值得直接試試看，壞處最多是推理品質略降（A-E 這種粗略
# 分類，輕量模型應該還撐得住）。如果實測沒有幫助，換回 gemini-3.6-flash。
GEMINI_GENERATIVE_MODEL = "models/gemini-flash-lite-latest"
GEMINI_GENERATIVE_URL = f"https://generativelanguage.googleapis.com/v1beta/{GEMINI_GENERATIVE_MODEL}:generateContent"

# 用來跟每個職缺做語意比對的「你的技能/經歷摘要」
# 改履歷之後記得回來更新這段，程式會自動偵測內容有沒有變、變了才重新算 embedding
DENNIS_PROFILE_TEXT = """
Master's student in Electrical and Computer Engineering (Machine Learning and Data Science) at USC,
seeking Summer 2027 SWE / MLE / DSE internships in the US, needs visa sponsorship.
Skills: Python, C/C++, C#, Java, MATLAB, SQL, PyTorch, NumPy, Pandas, OpenCV, scikit-learn,
YOLOv5, Diffusion Policy, Isaac Lab, PPO, reinforcement learning, imitation learning, computer vision,
object detection, REST APIs, Notion API, Git, Linux, MySQL, ADB, SLURM, WandB, backend development,
data pipelines, full-stack web development, HTML5/CSS, JavaScript.
Experience: research assistant building machine-learning imitation-learning policies for robot manipulation
(Diffusion Policy, BC-RNN) and running large-scale training and evaluation on an HPC cluster with SLURM;
software engineer building internal tools, a production website, backend data pipelines, and REST APIs for
a 20+ person team; R&D test engineering intern building Python-based automated testing frameworks and
diagnosing system logs via ADB; built a real-time computer vision object detection pipeline with YOLOv5
(30 FPS, 90-95% accuracy); built a constraint-based lineup optimization tool; built an automated multi-source
job aggregation pipeline with an embedding-based semantic matching engine (Gemini API, cosine similarity)
combined with keyword-based ranking rules, plus Notion API integration.
""".strip()

# 履歷全文（從 ShaoHuang_Hsu(SWE).pdf 讀出來的，改履歷之後記得回來更新這段）。
# 只給 scorer.grade_fit()（Gemini 推理式評分）用，DENNIS_PROFILE_TEXT 那份精簡
# 摘要繼續給 embedding 語意比對用，兩個用途不一樣、不要合併：embedding 那邊
# 東西太長反而稀釋語意向量的準確度，推理評分則是資訊越完整（公司名稱、任職
# 時間、量化成果、學校/GPA）判斷資歷等級跟經驗契合度才會越準。
DENNIS_RESUME_TEXT = """
Shao Huang (Dennis) Hsu — Los Angeles, CA | shaohuan@usc.edu

EDUCATION
University of Southern California — Los Angeles, CA — Jan 2026-Present
Master of Science in Electrical and Computer Engineering (Machine Learning and Data Science)
National Taiwan Ocean University — Keelung, Taiwan — Aug 2019-Feb 2024
Bachelor of Science in Electrical Engineering

TECHNICAL SKILLS
Programming Languages: C/C++, C#, Python, Java, MATLAB, SQL
Frameworks & Libraries: PyTorch, NumPy, Pandas, OpenCV, scikit-learn, YOLOv5, Diffusion Policy, Isaac Lab, PPO
Backend & Tools: REST APIs, Notion API, Git, Linux, MySQL, ADB, SLURM, WandB
Web Development: HTML5/CSS, JavaScript

WORK EXPERIENCE
Research Assistant — USC LIRA Lab — Los Angeles, CA — May 2026-Present
- Research and implement machine learning-based imitation learning policies (Diffusion Policy and BC-RNN)
  for robot manipulation tasks in simulation, comparing performance across 12 training configurations
  (PH/MH x 50/100/200 demos).
- Conduct hyperparameter experiments on BC-RNN, identifying optimal configurations (Hidden Dim=200,
  Gradient Steps=200) that improved success rate by up to 16%.
- Manage large-scale training and evaluation pipelines on USC Discovery HPC cluster using SLURM, running
  200k+ training steps and 50-rollout evaluations per model.

Software Engineer (Internal Tools & Website) — KG Dragon Boat Team — Los Angeles, CA — Jan 2026-Present
- Develop Python-based internal tools to streamline data processing and lineup optimization workflows,
  reducing coaches' manual workload by ~70%.
- Maintain and enhance a production website serving 20+ team members, increasing engagement and
  click-through rates by ~30%.
- Architect backend data pipelines and REST APIs for roster management and performance tracking,
  supporting real-time data access for 20+ team members.

R&D Test Engineer Intern — HTC Corporation — New Taipei, Taiwan — Aug 2024-Apr 2025
- Created a Python-based testing framework to conduct repeated tests and analyze the resulting data,
  cutting testing time by 30% and improving accuracy by 25%.
- Coordinated across teams to deliver 5+ product testing projects ahead of schedule.
- Diagnosed system logs using ADB to identify and document 10+ critical issues, enhancing product
  reliability by 20%.

PROJECTS
Automated Job Search Pipeline — May 2026-Jun 2026
- Engineered a multi-source job scraper aggregating internship listings across 7 ATS platforms and Big
  Tech career APIs, covering 500+ companies and processing 200+ listings per run.
- Designed a keyword-based scoring engine with 40+ CV-matching rules, hard-exclusion filters
  (visa/clearance/seniority), automatic track classification, plus Gemini-based semantic and reasoning
  scoring on top.
- Integrated Notion database writes via REST API with deduplication and Big Tech watchlist routing.

Internal Data Tools System (Dragon Boat Team) — Jan 2026-Apr 2026
- Implemented a Python-based optimization tool processing roster data from 20+ athletes, generating
  race-ready lineups within seconds via a constraint-based algorithm (10+ factors: weight distribution,
  gender balance, seat preference, performance metrics).

Real-Time Tableware Detection System (Computer Vision) — Sep 2025-Mar 2026
- Constructed an end-to-end real-time computer vision pipeline processing 30 FPS video streams, achieving
  90-95% object detection accuracy.
- Fine-tuned a YOLOv5 model via transfer learning on a custom dataset of 809 labeled images.
- Optimized inference performance by 30%, lowering end-to-end latency to <150ms.
""".strip()

# ─── 週期優先順序 ──────────────────────────────────────────────────────────────
# 只收錄這些週期，順序代表優先度
ALLOWED_CYCLES = [
    "summer 2027",
    "spring 2027",
    "fall 2027",
    # "fall 2026",  # 暫時不找，要找時取消註解
]

# ─── 職缺類型 ──────────────────────────────────────────────────────────────────
# 只收錄 intern，不收 new grad / full-time
INTERN_KEYWORDS = [
    "intern", "internship", "co-op", "coop", "student"
]

# ─── Big Tech 名單 ─────────────────────────────────────────────────────────────
BIG_TECH_COMPANIES = [
    "google", "alphabet",
    "meta", "facebook",
    "apple",
    "amazon", "aws",
    "microsoft",
    "netflix",
    "nvidia",
    "openai",
    "anthropic",
    "tesla",
    "spacex",

    # === 傳統科技巨頭 ===
    "oracle",
    "ibm",
    "cisco",
    "salesforce",
    "adobe",
    "sap",
    "intel",
    "qualcomm",
    "vmware",
    "broadcom",

    # === 獨角獸 / 知名 AI 新創 ===
    "palantir",
    "databricks",
    "snowflake",
    "stripe",
    "scale ai",
    "perplexity",
    "xai",
]

# ─── Greenhouse 公司清單（slug → 公司名稱）────────────────────────────────────
GREENHOUSE_COMPANIES = {
    # === 已知 sponsorship 友善 ===
    "aquaticcapitalmanagement": "Aquatic Capital Management",
    "scaleai": "Scale AI",
    "point72": "Point72",
    "walleyecapital-external-students": "Walleye Capital",
    "lyft": "Lyft",

    # === 大型科技公司 ===
    "airbnb": "Airbnb",
    "reddit": "Reddit",
    "coinbase": "Coinbase",
    "robinhood": "Robinhood",
    "instacart": "Instacart",
    "dropbox": "Dropbox",
    "okta": "Okta",
    "datadog": "Datadog",
    "twilio": "Twilio",
    "cloudflare": "Cloudflare",
    "figma": "Figma",
    "databricks": "Databricks",
    "stripe": "Stripe",
    "brex": "Brex",
    "airtable": "Airtable",
    "asana": "Asana",
    "hubspot": "HubSpot",
    "elastic": "Elastic",
    "mongodb": "MongoDB",
    "vercel": "Vercel",

    # === AI / ML 公司 ===
    "stabilityai": "Stability AI",
    "imbue": "Imbue",
    "gleanwork": "Glean",
    "cresta": "Cresta",
    "verkada": "Verkada",

    # === Big Tech（用 Greenhouse 的少數幾家）===
    "anthropic": "Anthropic",
    "spacex": "SpaceX",

    # === Quant / 金融 ===

    # === AI / ML 擴充 ===

    # === 科技新創擴充 ===
    "mercury": "Mercury",
    "chime": "Chime",
    "webflow": "Webflow",
    "planetscale": "PlanetScale",

    # === 金融科技擴充 ===
    "affirm": "Affirm",
    "marqeta": "Marqeta",
    "lithic": "Lithic",

    # === 大型科技擴充 ===
    "pinterest": "Pinterest",
    "gitlab": "GitLab",
    "pagerduty": "PagerDuty",
    "newrelic": "New Relic",
    "duolingo": "Duolingo",

    # === Quant / 金融擴充 ===
    "jumptrading": "Jump Trading",
    "virtu": "Virtu Financial",

    # === 自動駕駛 ===
    "waymo": "Waymo",
    "lucidmotors": "Lucid Motors",
    "nuro": "Nuro",
    "motional": "Motional",

    # === 生技 / 醫療科技 ===
    "ginkgobioworks": "Ginkgo Bioworks",
}

# ─── Workday 公司清單（subdomain → 公司名稱）─────────────────────────────────
WORKDAY_COMPANIES = {
    # === 半導體 / 硬體 ===
    "nvidia": "Nvidia",
    "amd": "AMD",
    "intel": "Intel",
    "qualcomm": "Qualcomm",
    "broadcom": "Broadcom",
    "marvell": "Marvell",
    "synopsys": "Synopsys",
    "cadence": "Cadence",
    "micron": "Micron",
    "seagate": "Seagate",
    "skyworks": "Skyworks",
    "qorvo": "Qorvo",
    "latticesemi": "Lattice Semiconductor",

    # === 大型科技 / 企業軟體 ===
    "cisco": "Cisco",
    "salesforce": "Salesforce",
    "workday": "Workday",
    "oracle": "Oracle",
    "sap": "SAP",
    "adobe": "Adobe",
    "paloaltonetworks": "Palo Alto Networks",
    "crowdstrike": "CrowdStrike",
    "paylocity": "Paylocity",
    "paycom": "Paycom",
    "workiva": "Workiva",

    # === 金融 ===
    "capitalone": "Capital One",
    "goldmansachs": "Goldman Sachs",
    "ms": "Morgan Stanley",
    "blackrock": "BlackRock",
    "fmr": "Fidelity",
    "visa": "Visa",
    "mastercard": "Mastercard",

    # === 電信 / 硬體 ===
    "motorolasolutions": "Motorola Solutions",
    "siemens": "Siemens",
    "baxter": "Baxter",

    # === 電商 / 零售 ===
    "target": "Target",
    "nike": "Nike",

    # === 原本只在 scrape_big_tech_extended 特例處理，現統一進主清單 ===
    "snapchat": "Snap",
    "paypal": "PayPal",
}

# ─── Workday 已知特例（subdomain → (version, site_path)）─────────────────────
# 有些公司的 career site path 不是預設的 "External"，且版本號已知，
# 直接指定可以跳過暴力搜尋、加快速度、降低被擋機率。
# 之後如果發現新的特例，直接加進來就好。
WORKDAY_OVERRIDES = {
    "nvidia": ("wd5", "NVIDIAExternalCareerSite"),
    "intel": ("wd1", "External"),
    "qualcomm": ("wd5", "External"),
    "ibm": ("wd3", "IBMExternalSite"),
    "salesforce": ("wd12", "External_Career_Site"),
    "adobe": ("wd5", "external_experienced"),
    "paypal": ("wd1", "jobs"),
}

# ─── Workday career site path 猜測清單 ────────────────────────────────────────
# 用於暴力搜尋時嘗試的常見 site path 名稱（依常見程度排序，命中率高的放前面）
WORKDAY_SITE_GUESSES = [
    "External",
    "Careers",
    "External_Career_Site",
    "External_Career_Site_US",
    "External_Careers",
    "Global_Career_Site",
    "Global_Experienced_Careers",
    "Global_Internships",
    "Jobs",
    "Students",
    "Student",
    "University_Careers",
    "CorporateCareers",
    "External_Career_site_US",
    "1",
]

# ─── Ashby 公司清單 ────────────────────────────────────────────────────────────
ASHBY_COMPANIES = {
    # === 已有 ===
    "ellipsislabs": "Ellipsis Labs",
    "podium-automation": "Podium Automation",
    "openai": "OpenAI",

    # === AI / ML 新創 ===
    "exa": "Exa",
    "sierra": "Sierra",
    "figure": "Figure AI",
    "1x": "1X Technologies",
    "wayve": "Wayve",

    # === 科技新創 ===
    "ramp": "Ramp",
    "mercury": "Mercury",
    "deel": "Deel",
    "linear": "Linear",
    "loom": "Loom",
    "superhuman": "Superhuman",
    "notion": "Notion",
    "airtable": "Airtable",
    "baseten": "Baseten",
    "modal": "Modal",
    "cerebras": "Cerebras",

    # === Quant / 金融科技 ===

    # === 自動駕駛 / 機器人 ===
    "skydio": "Skydio",

    # === 生技 ===
    "scribe": "Scribe Therapeutics",
}

# ─── Lever 公司清單 ────────────────────────────────────────────────────────────
LEVER_COMPANIES = {
    # === 已有 ===
    "netflix": "Netflix",
    "plaid": "Plaid",

    # === 大型科技 ===

    # === AI / ML ===

    # === 科技新創 ===
    "ro": "Ro",

    # === Quant / 金融 ===

    # === 自動駕駛 ===
}

# ─── Big Tech 各家自建 API ────────────────────────────────────────────────────
BIG_TECH_APIS = {
    # Google 已改用 scrapers.py 的 _scrape_google_jobs()（新網站是 SSR，
    # 舊的 careers.google.com API 網址已失效，這裡留著純粹只是紀錄舊網址）
    "Google": "https://careers.google.com/api/jobs/results/?company=Google&company=YouTube&employment_type=INTERN&hl=en_US&jlo=en_US&q=&sort_by=relevance",
    "Meta": "https://www.metacareers.com/graphql",
    "Apple": "https://jobs.apple.com/api/role/search",
    "Amazon": "https://www.amazon.jobs/en/search.json?base_query=intern&category%5B%5D=software-development",
    "Microsoft": "https://gcsservices.careers.microsoft.com/search/api/v1/search?q=intern&lc=United+States&exp=Students",
    "Netflix": "https://jobs.netflix.com/api/search?q=intern",
    "Tesla": "https://www.tesla.com/en_US/careers/search/api?query=intern&department=Engineering",
}

# ─── GitHub 清單 URL ───────────────────────────────────────────────────────────
GITHUB_LISTS = [
    "https://raw.githubusercontent.com/sndsh404/summer-2027-internships/main/README.md",
    "https://raw.githubusercontent.com/vanshb03/Summer2027-Internships/dev/README.md",  # ← 改成 dev branch
    # 原本這兩個接的是 INTERN_INTL.md（國際/海外職缺，不是美國），
    # 完全抓錯檔案了，難怪 100% 找不到 apply 連結。
    # 正確的美國職缺清單其實是 README.md（repo 首頁那份），已修正。
    "https://raw.githubusercontent.com/speedyapply/2027-SWE-College-Jobs/main/README.md",
    "https://raw.githubusercontent.com/speedyapply/2026-AI-College-Jobs/main/README.md",

    # Pitt CSC + Simplify 合作維護，公認最完整/更新最勤的清單之一。
    # 改用 HTML <table> 格式了（不是 markdown pipe table），見 scrapers.py
    # 的 _parse_github_html_table()。
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/README.md",

    # 自動化引擎（不是人工整理），每 30 分鐘輪詢 4000+ 家雇主的徵才頁面，
    # 職缺描述裡自動偵測簽證/公民身分要求(🇺🇸/🛂 跟現有的排除邏輯定義一樣)。
    "https://raw.githubusercontent.com/zshah101/Automated-List-Of-Summer-2027-and-Fall-2026-Tech-Internships/main/README.md",

    # 註：northwesternfintech/2027QuantInternships 查過了，故意不加——它的表格
    # 格式完全不同（沒有公司欄，公司名是表格上方的章節標題，Role 欄只是
    # QD/QR/SWE 這種縮寫代碼，一個儲存格裡塞好幾個不同連結），要另外寫一支
    # 專用 parser 才能用，這家又是小眾的 quant 清單，投報率不高，不值得做。
]

# ─── Simplify ──────────────────────────────────────────────────────────────────
# 舊的公開 API（simplify.jobs/api/jobs）已經失效，整個路徑都拆掉了。
# 原本以為新版 api.simplify.jobs/v2/... 需要登入帳號才能用，但實際用瀏覽器
# 開發者工具追查後發現：Simplify 網站上的即時搜尋其實不是打自己的後端，
# 而是直接串 Typesense（第三方搜尋服務）的 js-ha.simplify.jobs，用的是
# 「範圍受限的公開搜尋金鑰」（x-typesense-api-key，Typesense 官方支援的機制，
# 設計上就是給前端網頁公開呼叫用的唯讀金鑰，不是 Dennis 個人的登入憑證，
# 不需要登入、也跟哪個使用者無關 —— 換了無痕視窗、沒登入都一樣能用，實測過）。
# 這組金鑰理論上可能因為 Simplify 改版重新產生而失效，但跟一般「登入 session
# 過期」是不同性質的問題（不是三不五時就要換，是等 Simplify 哪天真的改版才需要
# 重新用瀏覽器開發者工具抓一次新的）。
SIMPLIFY_SEARCH_URL = "https://js-ha.simplify.jobs/collections/jobs/documents/search"
SIMPLIFY_TYPESENSE_KEY = (
    "SWF1ODFZbzBkcVlVdnVwT2FqUE5EZ3JpSk5hVmdpUHg1SklXWEdGbHZVRT1POHJi"
    "eyJleGNsdWRlX2ZpZWxkcyI6ImNvbXBhbnlfdXJsLGNhdGVnb3JpZXMsYWRkaXRp"
    "b25hbF9yZXF1aXJlbWVudHMsY291bnRyaWVzLGRlZ3JlZXMsZ2VvbG9jYXRpb25z"
    "LGluZHVzdHJpZXMsaXNfc2ltcGxlX2FwcGxpY2F0aW9uLGpvYl9saXN0cyxsZWFk"
    "ZXJzaGlwX3R5cGUsc2VjdXJpdHlfY2xlYXJhbmNlLHNraWxscyx1cmwifQ=="
)

# ─── 評分關鍵字 ────────────────────────────────────────────────────────────────
CV_SKILLS = {
    # 直接命中核心經歷 — +8 分
    "high": [
        "reinforcement learning", "actor-critic", "ppo", "dqn", "rl",
        "computer vision", "object detection", "yolo", "image recognition",
        "machine learning", "deep learning", "neural network",
        "pytorch", "tensorflow", "keras",
        "python",
        "backend", "backend engineering",
        "data pipeline", "etl", "data engineering",
        "api", "rest api", "microservices",
        "trading", "quantitative", "quant", "algorithmic trading",
        "low latency", "high performance", "real-time",
        "autonomous", "autonomy", "robotics",
        "nlp", "natural language processing", "transformer", "llm",
        "automation", "automated testing",
        "agentic", "langchain", "langgraph",
    ],
    # 有但不是核心 — +4 分
    "medium": [
        "sql", "database",
        "docker", "kubernetes", "k8s",
        "aws", "gcp", "azure", "cloud",
        "distributed systems", "scalable",
        "c++", "java", "go", "golang",
        "linux", "unix", "bash",
        "git", "ci/cd",
        "data science", "data analysis", "statistics",
        "signal processing",
        "embedded", "firmware",
        "full stack", "fullstack",
        "javascript", "typescript", "node",
        "html", "css",
        "react", "angular", "vue",
    ],
    # 比較弱 — -5 分
    "weak": [
        "mobile", "ios", "android", "swift", "kotlin",
        "unity", "unreal", "game engine",
        "salesforce", "crm", "erp",
        "accounting", "finance operations",
    ],
    # 加分項（非技能） — +5 分
    "bonus": [
        "visa sponsorship", "sponsor visa", "we sponsor",
        "sponsorship available", "h-1b", "opt", "cpt",
        "san francisco", "los angeles", "seattle", "austin", "remote",
        "master", "ms ", "m.s.", "graduate student",
        "summer 2027", "summer2027",
        "spring 2027", "fall 2027",
    ],
}

# ─── 硬性排除（分數直接歸零）─────────────────────────────────────────────────
HARD_EXCLUDE = [
    # 身份限制
    "u.s. citizen", "us citizen", "united states citizen",
    "u.s. person", "us person",
    "permanent resident only",
    "security clearance", "secret clearance", "top secret",
    "itar", "export control",

    # 學歷不符
    "phd required", "ph.d. required", "doctorate required",
    "phd only", "doctoral candidates only",
    "phd students", "phd candidate",

    # 年資不符
    "5+ years", "5 or more years",
    "7+ years", "10+ years",

    # 明確不提供 sponsorship
    "does not offer sponsorship",
    "will not sponsor",
    "cannot sponsor",
    "no sponsorship",
    "not eligible for sponsorship",
]

# ─── Sponsorship 不確定偵測（不排除，只在 Notes 加註記）──────────────────────────
# "sponsor" 附近（前後 N 個字內）出現這些否定詞時，語意上「可能」是拒絕贊助，
# 但用詞太多變抓不完（見 HARD_EXCLUDE），又怕誤判把 EEO 標準問卷句
# （例如 "Will you require sponsorship now or in the future?"）當成排除，
# 所以不直接歸零，只標記出來讓使用者自己看 JD 確認。
VISA_NEGATION_WORDS = [
    "not", "no", "unable", "without", "cannot", "won't", "wont", "can't", "cant",
]
VISA_PROXIMITY_WINDOW = 6  # 前後幾個字以內算「附近」

# ─── Sponsorship 明確拒絕（直接排除，不寫進 Notion）────────────────────────────
# 跟上面那組不一樣：這裡是完整、無歧義的「公司明講不贊助簽證/只收美國公民」
# 片語，不是靠字詞距離猜測，誤判風險很低，直接排除。特別注意跟 EEO 標準問卷句
# 的差異——"Are you authorized to work without sponsorship now or in the
# future?" 是在問應徵者的狀態，不是公司拒絕贊助，這裡的片語都是公司用第一人稱
# 或絕對語氣明講「我們不贊助/必須是美國公民」，不會誤傷那種問卷句。
EXPLICIT_NO_SPONSOR_PHRASES = [
    # 拿掉「we」的通用版——很多 JD 用公司名稱代替「we」（例如 "Shure will
    # not sponsor..."），公司名稱有無限種列不完，這幾句本身就夠明確、不需要
    # 綁定主詞也不會誤判成問句（問句是 "Will you..."/"Are you..." 開頭）
    "will not sponsor", "does not sponsor", "is unable to sponsor", "cannot sponsor",
    "we do not sponsor", "we are unable to sponsor",
    "will not pursue visa sponsorship",
    "will not pursue sponsorship", "not sponsor visas",
    "unable to sponsor visas", "unable to provide visa sponsorship",
    "does not provide visa sponsorship", "no visa sponsorship is available",
    "no sponsorship is available", "visa sponsorship is not available",
    "sponsorship is not available", "not eligible for visa sponsorship",
    "not eligible for sponsorship", "this position is not eligible for sponsorship",
    "sponsorship will not be provided", "does not offer visa sponsorship",
    "must be a u.s. citizen", "must be a us citizen",
    "must be a united states citizen",
    "u.s. citizenship is required", "us citizenship is required",
    "united states citizenship is required", "u.s. citizenship required",
    # 聲明句型「...without sponsorship IS A REQUIREMENT」——這是公司把
    # 「不需要贊助的工作許可」直接列成職缺必要條件，跟 EEO 問卷句（"Are you
    # authorized to work without sponsorship now or in the future?"，
    # 問應徵者狀態，不是硬性條件）不一樣，這種聲明句本身就是明講不贊助。
    "without current or future sponsorship is a requirement",
    "without sponsorship is a requirement",
    "without current or future sponsorship is required",
    "without sponsorship is required",
    "sponsorship is a requirement",
    # "US Person"（ITAR/國防合約常見用語）是美國公民或綠卡持有人等特定身分
    # 的法律定義，不是「美國本土工作」的意思——F-1/OPT 簽證持有人不算 US
    # Person，效果跟要求美國公民一樣會排除掉需要贊助的人。
    "us person required", "u.s. person required",
    "must be a us person", "must be a u.s. person",
    "us persons only", "u.s. persons only",
    "requires a us person", "requires a u.s. person",
    "requires a us citizen", "requires a u.s. citizen",
    "requires us person status", "requires u.s. person status",
    "us person status is required", "u.s. person status is required",
    "require us person status", "require u.s. person status",
    "candidates must be a us person", "candidates must be a u.s. person",
    "applicants must be a us person", "applicants must be a u.s. person",
    "only us persons may apply", "only u.s. persons may apply",
    "only us citizens may apply", "only u.s. citizens may apply",
    "open only to us persons", "open only to u.s. persons",
    "open only to us citizens", "open only to u.s. citizens",
    "eligibility: must be a us person", "eligibility: must be a u.s. person",
    # 這兩句本身只是在「定義」U.S. Person 是什麼，不是直接講「需要」，但
    # 公司不會平白無故把整段 ITAR 法律定義塞進 JD——只要出現這段，代表
    # 別的地方一定有講這個職缺需要 U.S. Person，誤判風險很低
    "as defined in the itar", "certain protected individuals (e.g., refugees",
    # ITAR 常見的另一種鋪陳句：「這個職缺會碰到受出口管制的資訊/物項，需要
    # US Person 身分」，不特別依賴引號字元（不同 JD 來源引號渲染不一致，
    # 直式/彎式引號都有可能，避免比對失敗），只抓引號前面這段夠獨特的文字
    "require access to export-controlled information",
    "requires access to export-controlled information",
    # 另一種常見鋪陳：「存取權限只提供給被歸類為...的人」，一樣不依賴
    # 後面接的引號字元，只抓引號前這段夠獨特的文字
    "provided only to individuals who are classified as",
    # 聲明句型「Candidates MUST BE authorized to work ... without
    # sponsorship」——用「must be」講死是必要條件，跟 EEO 問卷句用「Are
    # you...?」「Will you...?」問應徵者狀態完全不同語氣，不會誤傷那種
    # 問卷句（問卷句不會用 "must be authorized" 這種片語開頭）。
    "must be authorized to work in the us without company sponsorship",
    "must be authorized to work in the us without sponsorship",
    "must be authorized to work in the united states without company sponsorship",
    "must be authorized to work in the united states without sponsorship",
]

# ─── 只收大學部（排除，不是碩士生的職缺）────────────────────────────────────────
# Dennis 是碩士生（grade_fit 的 prompt 也是這樣寫的），JD 明確限定只收大學部
# 學生的職缺對他來說完全不適用，直接排除、不寫進 Notion。
# 這幾個片語本身就很明確是「只收大學部」，不需要再判斷上下文
DEGREE_UNDERGRAD_ONLY_PHRASES = [
    "rising sophomore", "rising junior", "rising senior", "rising freshman",
    "college sophomore", "college junior", "college senior", "college freshman",
    "undergraduate students only", "undergraduates only",
    "undergraduate degree required", "must be an undergraduate",
]
# "bachelor" 附近出現這些字，代表是「必須」在讀/取得學士學位（不是隨口提到），
# 才需要再往下判斷是不是也接受碩士生
DEGREE_REQUIREMENT_WORDS = [
    "required", "require", "requires", "must", "pursuing", "enrolled", "seeking", "currently",
]
DEGREE_PROXIMITY_WINDOW = 10  # 原本 6 太窄，"PhD in Computer Science or related field required" 這種常見句型量出來有 7 個字的距離，會漏放進來
# 只要整篇 JD 任何地方出現這些字，就代表也收碩士生（或更高），不能排除，
# 就算前面判斷「必須是學士」也一樣要留著（多學歷並列常見寫法：
# "Bachelor's, Master's, or PhD" / "BS/MS" / "graduate student"）
DEGREE_GRAD_LEVEL_SIGNALS = [
    "master", "masters", "master's", "graduate student", "grad student",
    "phd", "ph.d", "doctoral", "bs/ms", "b.s./m.s.", "bs or ms",
]
# is_phd_required() 專用：這些片語代表「MS 也符合資格」，"master" 這個字
# 本身沒出現（寫成縮寫 MS），單純檢查 "master" in text 抓不到
DEGREE_MS_ACCEPTABLE_SIGNALS = [
    "ms/phd", "phd/ms", "ms or phd", "phd or ms", "m.s./ph.d", "ph.d./m.s.",
]

# ─── 分數門檻 ──────────────────────────────────────────────────────────────────
MIN_SCORE = 50  # 低於這個分數不寫進 Notion

# ─── Possibility 顯示分數：有 Fit Grade 就換算成分數，取代純關鍵字分數 ──────────────
# score_jd() 是逐字關鍵字比對，JD 寫得簡短（NVIDIA/Palantir 這種大公司常見）就會
# 卡在 baseline 附近，就算職缺本身完全對口也一樣；反過來冗長但不相關的 JD 靠字數
# 優勢可以衝到 90 幾分。2026-08 實測過這個落差（NVIDIA SWE Intern 只有 54 分
# 但 Fit Grade 是 A；Bravehealth 心理諮商實習卻有 88 分但 Fit Grade 是 E）。
# Fit Grade 是把履歷全文 + JD 一起丟給 Gemini 推理出來的，比關鍵字比對準確
# 很多，所以只要有評到 Fit Grade，寫進 Notion 的 Possibility 就改用這個對照表
# 換算，不再顯示原本的關鍵字分數；沒評到分（額度限制）才 fallback 回關鍵字分數。
GRADE_TO_POSSIBILITY = {"A": 95, "B": 80, "C": 60, "D": 35, "E": 10}

# ─── Track 判斷關鍵字 ──────────────────────────────────────────────────────────
TRACK_KEYWORDS = {
    "MLE": [
        "machine learning", "ml engineer", "deep learning", "ai engineer",
        "research scientist", "nlp", "computer vision", "reinforcement learning",
        "model", "training", "inference", "pytorch", "tensorflow",
    ],
    "DSE": [
        "data science", "data scientist", "data analyst", "quantitative",
        "quant", "analytics", "business intelligence", "etl", "data pipeline",
        "statistical", "research analyst",
    ],
    "SWE": [
        "software engineer", "software developer", "backend", "frontend",
        "full stack", "platform", "infrastructure", "systems",
        # 補一些更泛用的字，降低 has_track_signal() 誤殺風險——標題簡短、
        # 沒有詳細 JD 的正常 SWE 職缺（例如只寫 "Technology Intern" 但內文
        # 提到 "software"）不該因為湊不滿上面那些具體片語就被當成無關職缺排除
        "software", "developer", "programmer", "programming", "coding",
        "computer science", "devops", "site reliability", "cloud engineer",
        "cybersecurity", "security engineer",
    ],
}

# ─── Workable 公司清單（slug → 公司名稱）─────────────────────────────────────
WORKABLE_COMPANIES = {
    "openai": "OpenAI",
    "huggingface": "Hugging Face",
    "figma": "Figma",
    "notion": "Notion",
    "linear": "Linear",
    "airbyte": "Airbyte",
    "prefect": "Prefect",
}

# ─── SmartRecruiters 公司清單（identifier → 顯示名稱）───────────────────────────
# identifier 是 SmartRecruiters 的公司 slug，區分大小寫，不一定等於公司名稱去空白，
# 要逐家用 https://api.smartrecruiters.com/v1/companies/{identifier}/postings 驗證過才能用
SMARTRECRUITERS_COMPANIES = {
    "WesternDigital": "Western Digital",
    "ServiceNow": "ServiceNow",
    "BoschGroup": "Bosch",
    "AbbVie": "AbbVie",
    "Intuitive": "Intuitive Surgical",
}

# ─── Oracle Cloud HCM (Fusion Recruiting) 公司清單 ──────────────────────────────
# key → (host, siteNumber, 顯示名稱)。跟 Workday 不同，Oracle 沒有共用網域規則，
# host 是每個租戶各自的網址（有些是 *.fa.{region}.oraclecloud.com，有些是舊的
# *.fa.ocs.oraclecloud.com），siteNumber 也可能是自訂名稱（例如 Uber 的 UberCareers），
# 都要逐家實測過才能用，不能用公式猜。
ORACLE_HCM_COMPANIES = {
    "ti": ("edbz.fa.us2.oraclecloud.com", "CX", "Texas Instruments"),
    "jpmorgan": ("jpmc.fa.oraclecloud.com", "CX_1", "JPMorgan Chase"),
    "amex": ("egug.fa.us2.oraclecloud.com", "CX_1", "American Express"),
    "citizens": ("hcgn.fa.us2.oraclecloud.com", "CX_1", "Citizens Financial Group"),
    "onsemi": ("hctz.fa.us2.oraclecloud.com", "CX_1001", "onsemi"),
    # II-VI Incorporated 於 2022 併入 Coherent Corp，共用同一個 Oracle 租戶，
    # 職缺也會一起出現在這裡，不用另外加 II-VI 的 entry
    "coherent": ("hcwp.fa.us2.oraclecloud.com", "CX_1", "Coherent Corp"),
    "fortinet": ("edel.fa.us2.oraclecloud.com", "CX_1", "Fortinet"),
    "honeywell": ("ibqbjb.fa.ocs.oraclecloud.com", "CX_1", "Honeywell"),
    "uber": ("iaziqy.fa.ocs.oraclecloud.com", "UberCareers", "Uber"),
}

# ─── Greenhouse 擴充清單 ──────────────────────────────────────────────────────
GREENHOUSE_COMPANIES_EXTRA = {
    # === 原本誤放在 Workday 清單，實際上是用 Greenhouse ===
    "zscaler": "Zscaler",

    # === AI / ML 公司 ===
    "imbue": "Imbue",

    # === 科技新創 ===
    "brex": "Brex",
    "mercury": "Mercury",
    "chime": "Chime",
    "webflow": "Webflow",
    "vercel": "Vercel",
    "planetscale": "PlanetScale",

    # === 金融科技 ===
    "affirm": "Affirm",
    "marqeta": "Marqeta",
    "lithic": "Lithic",

    # === 大型科技 ===
    "reddit": "Reddit",
    "pinterest": "Pinterest",
    "dropbox": "Dropbox",
    "okta": "Okta",
    "datadog": "Datadog",
    "elastic": "Elastic",
    "mongodb": "MongoDB",
    "twilio": "Twilio",
    "duolingo": "Duolingo",
    "gitlab": "GitLab",
    "pagerduty": "PagerDuty",
    "newrelic": "New Relic",

    # === 電商 / 消費科技 ===
    "instacart": "Instacart",
    "lyft": "Lyft",
    "airbnb": "Airbnb",

    # === Quant / 金融 ===
    "jumptrading": "Jump Trading",
    "virtu": "Virtu Financial",

    # === 硬體 / 自動駕駛 ===
    "waymo": "Waymo",
    "lucidmotors": "Lucid Motors",
    "nuro": "Nuro",
    "motional": "Motional",

    # === 生技 / 醫療科技 ===
    "ginkgobioworks": "Ginkgo Bioworks",
}

# 合併到主清單
GREENHOUSE_COMPANIES.update(GREENHOUSE_COMPANIES_EXTRA)

# ─── 每次執行上限 ──────────────────────────────────────────────────────────────
MAX_JOBS_PER_RUN = 999  # 正式跑用 30，測試用改成 10

# ─── aggregator 公開清單分批 ────────────────────────────────────────────────────
# job-board-aggregator 補進來的公司池有上千到上萬家，每次全部掃一輪太吃時間跟
# CPU。這裡把「aggregator 額外補的公司」（不含你手動維護的 XXX_COMPANIES 清單，
# 那些每次都會全部照跑）切成 AGGREGATOR_BATCH_CHUNKS 等份，每次執行只跑其中一份，
# 跑完自動輪到下一份，幾次執行後就會循環涵蓋到所有公司。數字越大，單次跑得越
# 快、越省 CPU，但同一家公司要多等幾次執行才會被重新檢查一次。
AGGREGATOR_BATCH_CHUNKS = 10

# ─── 擴充清單（加到現有清單）────────────────────────────────────────────────

# Greenhouse 擴充
GREENHOUSE_COMPANIES.update({
    # === AI / ML 擴充 ===
    "labelbox": "Labelbox",
    "dataiku": "Dataiku",
    "vectara": "Vectara",

    # === 科技新創擴充 ===
    "fivetran": "Fivetran",
    "hightouch": "Hightouch",
    "amplitude": "Amplitude",
    "mixpanel": "Mixpanel",
    "launchdarkly": "LaunchDarkly",

    # === DevTools / Infrastructure ===
    "dagger": "Dagger",
    "buildkite": "Buildkite",
    "circleci": "CircleCI",
    "jfrog": "JFrog",

    # === 金融科技擴充 ===
    "adyen": "Adyen",
    "monzo": "Monzo",
    "nubank": "Nubank",
    "cleo": "Cleo",

    # === 醫療科技擴充 ===
    "cerebral": "Cerebral",
    "calm": "Calm",

    # === 教育科技 ===
    "coursera": "Coursera",
    "udemy": "Udemy",
    "datacamp": "DataCamp",

    # === 電商 / 消費科技擴充 ===
    "faire": "Faire",
    "vacasa": "Vacasa",
})

# Ashby 擴充
ASHBY_COMPANIES.update({
    # === AI / ML ===
    "factory": "Factory",
    "cursor": "Cursor",
    "sweep": "Sweep AI",
    "mintlify": "Mintlify",
    "readme": "ReadMe",

    # === 基礎設施 / 雲端 ===
    "render": "Render",
    "railway": "Railway",
    "neon": "Neon",
    "replit": "Replit",
    "coder": "Coder",

    # === 科技新創 ===
    "linear": "Linear",
    "plane": "Plane",
    "clickhouse": "ClickHouse",
    "motherduck": "MotherDuck",
    "lightdash": "Lightdash",
    "cube": "Cube",

    # === 安全 ===
    "semgrep": "Semgrep",
    "socket": "Socket",

    # === 機器人 / 硬體 ===
})

# Lever 擴充
LEVER_COMPANIES.update({
    # === 原本誤放在 Workday 清單，實際上是用 Lever ===
    "veeva": "Veeva Systems",

    # === AI / ML ===
    "clari": "Clari",
    "people-ai": "People.ai",

    # === 科技新創 ===

    # === 金融 ===
    "wealthfront": "Wealthfront",

    # === 電商 / 消費 ===

    # === 企業軟體 ===
    "lever": "Lever",
    "jobvite": "Jobvite",
    "trinet": "TriNet",
})

# Workday 擴充
WORKDAY_COMPANIES.update({
    # === 大型科技 ===
    "ibm": "IBM",
    "oracle": "Oracle",
    "sap": "SAP",
    "adobe": "Adobe",
    "paloaltonetworks": "Palo Alto Networks",
    "crowdstrike": "CrowdStrike",
    "paylocity": "Paylocity",
    "paycom": "Paycom",

    # === 半導體 / 硬體 擴充 ===
    "arm": "Arm",
    "marvell": "Marvell",
    "synopsys": "Synopsys",
    "cadence": "Cadence",
    "micron": "Micron",
    "seagate": "Seagate",
    "skyworks": "Skyworks",
    "qorvo": "Qorvo",
    "latticesemi": "Lattice Semiconductor",
    "maxlinear": "MaxLinear",
    "silabs": "Silicon Laboratories",
    "cree": "Wolfspeed",
    "lumentum": "Lumentum",
    "viavisolutions": "VIAVI Solutions",

    # === 航太 / 國防 ===
    "lockheedmartin": "Lockheed Martin",
    "boeing": "Boeing",
    "generaldynamics": "General Dynamics",
    "l3harris": "L3Harris",
    "bae-systems": "BAE Systems",
    "leidos": "Leidos",
    "saic": "SAIC",

    # === 電信 ===
    "att": "AT&T",
    "verizon": "Verizon",
    "tmobile": "T-Mobile",
    "comcast": "Comcast",
    "charter": "Charter Communications",
    "dish": "DISH Network",
    "motorolasolutions": "Motorola Solutions",
    "nokia": "Nokia",
    "ericsson": "Ericsson",

    # === 金融 ===
    "capitalone": "Capital One",
    "visa": "Visa",
    "mastercard": "Mastercard",
    "goldmansachs": "Goldman Sachs",
    "blackrock": "BlackRock",
    "schwab": "Charles Schwab",
    "td-ameritrade": "TD Ameritrade",
    "ally": "Ally Financial",
    "usbank": "U.S. Bank",
    "pnc": "PNC Financial",
    "regions": "Regions Financial",
    "citizens": "Citizens Financial",
    "keybank": "KeyBank",
    "huntington": "Huntington Bank",

    # === 零售 / 消費 ===
    "target": "Target",
    "nike": "Nike",
    "gapinc": "Gap Inc.",
    "underarmour": "Under Armour",
    "pvh": "PVH Corp",
    "tapestry": "Tapestry",
    "capri": "Capri Holdings",

    # === 醫療 ===
    "unitedhealth": "UnitedHealth Group",
    "elevancehealth": "Elevance Health (Anthem)",
    "cigna": "Cigna",
    "humana": "Humana",
    "cvshealth": "CVS Health",
    "mckesson": "McKesson",
    "abbvie": "AbbVie",
    "pfizer": "Pfizer",
    "jj": "Johnson & Johnson",
    "medtronic": "Medtronic",
    "stryker": "Stryker",
    "bdx": "Becton Dickinson",
    "baxter": "Baxter",
    "edwards": "Edwards Lifesciences",
    "zimmer": "Zimmer Biomet",
    "intuitive": "Intuitive Surgical",
    "danaher": "Danaher",
    "thermofisher": "Thermo Fisher Scientific",
    "illumina": "Illumina",
    "pacbio": "PacBio",
})

# ─── Big Tech API 擴充（只加有自建 career API 的公司）────────────────────────
BIG_TECH_APIS.update({
    # Meta 有自建 GraphQL API
    "Meta": "https://www.metacareers.com/graphql",

    # Nvidia 用 Workday（跟 scrape_big_tech 裡用同樣邏輯處理）
    "Nvidia": "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite/jobs",

    # Intel 用 Workday
    "Intel": "https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/External/jobs",

    # Qualcomm 用 Workday
    "Qualcomm": "https://qualcomm.wd5.myworkdayjobs.com/wday/cxs/qualcomm/External/jobs",

    # IBM 用 Workday
    "IBM": "https://ibm.wd3.myworkdayjobs.com/wday/cxs/ibm/IBMExternalSite/jobs",

    # Salesforce 用 Workday
    "Salesforce": "https://salesforce.wd12.myworkdayjobs.com/wday/cxs/salesforce/External_Career_Site/jobs",

    # Adobe 用 Workday
    "Adobe": "https://adobe.wd5.myworkdayjobs.com/wday/cxs/adobe/external_experienced/jobs",

    # Snap 用 Workday
    "Snap": "https://snap.wd1.myworkdayjobs.com/wday/cxs/snap/snap_jobs/jobs",

    # PayPal 用 Workday
    "PayPal": "https://paypal.wd1.myworkdayjobs.com/wday/cxs/paypal/jobs/jobs",
})