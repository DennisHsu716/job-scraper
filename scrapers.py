"""
scrapers.py — 各來源的爬蟲
每個 scraper 回傳 list of dict:
  {
    "title": str,
    "company": str,
    "url": str,
    "description": str,
  }
"""

import concurrent.futures
import html
import json
import os
import re
import time
from urllib.parse import urlencode
import requests
from config import (
    GITHUB_LISTS,
    GREENHOUSE_COMPANIES,
    WORKDAY_COMPANIES,
    WORKDAY_OVERRIDES,
    WORKDAY_SITE_GUESSES,
    ASHBY_COMPANIES,
    LEVER_COMPANIES,
    WORKABLE_COMPANIES,
    SMARTRECRUITERS_COMPANIES,
    ORACLE_HCM_COMPANIES,
    BIG_TECH_APIS,
    BIG_TECH_COMPANIES,
    SIMPLIFY_SEARCH_URL,
    SIMPLIFY_TYPESENSE_KEY,
    ALLOWED_CYCLES,
    AGGREGATOR_BATCH_CHUNKS,
)

HEADERS_BROWSER = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}

INTERN_KEYWORDS = ["intern", "internship", "co-op", "coop", "student"]
EXCLUDE_TITLE = ["senior", "staff", "principal", "lead", "manager", "director", "phd", "ph.d"]

# ─── 跨次執行的磁碟快取 ────────────────────────────────────────────────────────
# 之前 _discovered_ashby_slugs / _discovered_workday_slugs 只存在記憶體，
# 每次重跑程式就歸零，等於白做工。改成寫進 json，讓清單長期累積增長。
_CACHE_DIR = os.path.dirname(os.path.abspath(__file__))
_DISCOVERED_SLUGS_PATH = os.path.join(_CACHE_DIR, "discovered_slugs.json")
_WORKDAY_CACHE_PATH = os.path.join(_CACHE_DIR, "workday_cache.json")

# 探索失敗的公司，幾天內不用重新暴力搜尋（避免每次都浪費上百次 request）
_WORKDAY_RETRY_AFTER_DAYS = 14


def _load_json(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_json(path: str, data: dict) -> None:
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


_slug_cache = _load_json(_DISCOVERED_SLUGS_PATH)
# 動態發現的 slug（先從磁碟載入舊的，執行中會繼續增長，最後存回磁碟）
_discovered_ashby_slugs: dict[str, str] = dict(_slug_cache.get("ashby", {}))
_discovered_workday_slugs: dict[str, str] = dict(_slug_cache.get("workday", {}))
_discovered_greenhouse_slugs: dict[str, str] = dict(_slug_cache.get("greenhouse", {}))
_discovered_lever_slugs: dict[str, str] = dict(_slug_cache.get("lever", {}))
_discovered_workable_slugs: dict[str, str] = dict(_slug_cache.get("workable", {}))

# Workday (version, site) 探索結果快取：{subdomain: {"version":.., "site":.., "failed_at": ..}}
_workday_cache: dict[str, dict] = _load_json(_WORKDAY_CACHE_PATH)


def _save_discovered_slugs() -> None:
    _save_json(_DISCOVERED_SLUGS_PATH, {
        "ashby": _discovered_ashby_slugs,
        "workday": _discovered_workday_slugs,
        "greenhouse": _discovered_greenhouse_slugs,
        "lever": _discovered_lever_slugs,
        "workable": _discovered_workable_slugs,
    })


def _save_workday_cache() -> None:
    _save_json(_WORKDAY_CACHE_PATH, _workday_cache)


# ─── 公開 ATS 公司名單（job-board-aggregator）───────────────────────────────
# 自己手動維護的 GREENHOUSE_COMPANIES / LEVER_COMPANIES / ASHBY_COMPANIES /
# WORKDAY_COMPANIES 頂多幾十到上百家，範圍是刻意手動篩過的。這裡另外接一份
# 公開、免費、社群維護的公司名單（github.com/Feashliaa/job-board-aggregator），
# 規模大上百倍（Greenhouse 8000+、Lever 4000+、Ashby 3000+、Workday 12000+ 組
# 已經解好的 tenant|instance|site），當成候選池撒進去，符不符合條件還是靠
# should_include()（intern 關鍵字/週期/美國地區/簽證/分數）去篩，不是這裡決定。
# 24 小時內用快取，不用每次都重新下載這份名單。
_ATS_DIRECTORY_URL_BASE = "https://raw.githubusercontent.com/Feashliaa/job-board-aggregator/main/data"
_ATS_DIRECTORY_CACHE_PATH = os.path.join(_CACHE_DIR, "ats_directory_cache.json")
_ATS_DIRECTORY_REFRESH_HOURS = 24
_ats_directory_cache: dict = _load_json(_ATS_DIRECTORY_CACHE_PATH)


def _load_ats_directory(name: str) -> list:
    fetched_key = f"{name}_fetched_at"
    fetched_at = _ats_directory_cache.get(fetched_key, 0)
    if name in _ats_directory_cache and time.time() - fetched_at < _ATS_DIRECTORY_REFRESH_HOURS * 3600:
        return _ats_directory_cache[name]
    try:
        resp = requests.get(f"{_ATS_DIRECTORY_URL_BASE}/{name}_companies.json", timeout=30)
        data = resp.json() if resp.status_code == 200 else None
    except Exception:
        data = None
    if isinstance(data, list) and data:
        _ats_directory_cache[name] = data
        _ats_directory_cache[fetched_key] = time.time()
        _save_json(_ATS_DIRECTORY_CACHE_PATH, _ats_directory_cache)
    return _ats_directory_cache.get(name, [])


def _slug_to_name(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").title()


# ─── aggregator 額外公司分批執行 ─────────────────────────────────────────────
# 手動維護的 XXX_COMPANIES 清單（含你特別在意的公司）跟之前動態發現過的
# slug，每次都全部跑；只有 aggregator 補進來、數量龐大的那批額外公司才分批，
# 用 batch_state.json 記住上次跑到哪，下次自動接著跑下一批，循環涵蓋全部。
_BATCH_STATE_PATH = os.path.join(_CACHE_DIR, "batch_state.json")
_batch_state: dict = _load_json(_BATCH_STATE_PATH)


def _save_batch_state() -> None:
    _save_json(_BATCH_STATE_PATH, _batch_state)


def _take_batch(name: str, items: list, chunks: int) -> list:
    if chunks <= 1 or len(items) <= chunks:
        return items
    items = sorted(items, key=lambda kv: kv[0])
    total = len(items)
    batch_size = -(-total // chunks)  # 無條件進位，確保 chunks 輪後涵蓋全部
    start = _batch_state.get(name, 0) % total
    end = start + batch_size
    batch = items[start:end] if end <= total else items[start:] + items[:end - total]
    _batch_state[name] = end % total
    _save_batch_state()
    return batch


def _concurrent_map(fn, items: list, max_workers: int = 20) -> list[dict]:
    """
    平行呼叫 fn(item)，攤平所有結果回傳。公司池接上 job-board-aggregator 後
    一次要掃幾千家，原本序列 for-loop + sleep(0.3) 的寫法跑一輪要好幾小時，
    改成平行 request 才跑得完（單一 host 過度並發的問題，各平台自己的
    provider function 裡已經有 try/except 擋，失敗互不影響）。
    """
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(fn, item) for item in items]
        for future in concurrent.futures.as_completed(futures):
            try:
                results.extend(future.result() or [])
            except Exception:
                continue
    return results


# Workday 所有可能的版本（涵蓋常見的 pod 編號，不只 4 個）
WORKDAY_VERSIONS = (
    [f"wd{i}" for i in range(1, 13)] +      # wd1 ~ wd12
    [f"wd{i}" for i in range(101, 111)]     # wd101 ~ wd110
)


def _safe_get(url: str, **kwargs) -> requests.Response | None:
    try:
        resp = requests.get(url, timeout=10, headers=HEADERS_BROWSER, **kwargs)
        if resp.status_code == 200:
            return resp
    except Exception:
        pass
    return None


def _is_intern_title(title: str) -> bool:
    t = title.lower()
    if not any(kw in t for kw in INTERN_KEYWORDS):
        return False
    if any(kw in t for kw in EXCLUDE_TITLE):
        return False
    return True


def _clean_html(text: str) -> str:
    return re.sub(r'<[^>]+>', ' ', text or "")


# ─── 自動發現 Ashby / Workday / Greenhouse / Lever / Workable slug ──────────
# Greenhouse 的公開職缺頁面網址有兩種格式（舊的 boards.greenhouse.io/{slug}，
# 新的 job-boards.greenhouse.io/{slug}），兩種都要抓
_GREENHOUSE_URL_PATTERN = re.compile(r'(?:job-)?boards\.greenhouse\.io/([a-zA-Z0-9_-]+)')
_ASHBY_URL_PATTERN = re.compile(r'jobs\.ashbyhq\.com/([a-zA-Z0-9_-]+)')
_WORKDAY_URL_PATTERN = re.compile(r'([a-zA-Z0-9_-]+)\.(wd\d+)\.myworkdayjobs\.com')
_LEVER_URL_PATTERN = re.compile(r'jobs\.lever\.co/([a-zA-Z0-9_-]+)')
_WORKABLE_URL_PATTERN = re.compile(r'apply\.workable\.com/([a-zA-Z0-9_-]+)')

# 每個平台要用哪個 pattern、對照哪個既有清單、動態發現結果存哪個 dict
_DISCOVERY_TARGETS = [
    ("Greenhouse", _GREENHOUSE_URL_PATTERN, lambda: GREENHOUSE_COMPANIES, lambda: _discovered_greenhouse_slugs),
    ("Ashby", _ASHBY_URL_PATTERN, lambda: ASHBY_COMPANIES, lambda: _discovered_ashby_slugs),
    ("Lever", _LEVER_URL_PATTERN, lambda: LEVER_COMPANIES, lambda: _discovered_lever_slugs),
    ("Workable", _WORKABLE_URL_PATTERN, lambda: WORKABLE_COMPANIES, lambda: _discovered_workable_slugs),
]


def _record_discovered(pattern: re.Pattern, text: str, static_dict: dict, discovered_dict: dict, name_hint: str = "") -> int:
    """
    共用邏輯：用 pattern 從 text 裡找 slug，如果不在既有清單(static_dict)裡也還沒
    動態發現過(discovered_dict)，就記錄下來。回傳這次新發現的數量。
    """
    count = 0
    for match in pattern.finditer(text):
        slug = match.group(1).lower()
        if slug not in static_dict and slug not in discovered_dict:
            discovered_dict[slug] = name_hint or slug.replace("-", " ").title()
            count += 1
    return count


def discover_slugs_from_workatastartup() -> None:
    """
    自動發現 Greenhouse、Ashby、Lever、Workable、Workday 的 slug，
    來源：workatastartup.com、Simplify（目前失效但邏輯留著）、GitHub 清單。
    """
    print("  🔍 自動發現新的 Greenhouse / Ashby / Lever / Workable / Workday 公司...")
    counts = {name: 0 for name, *_ in _DISCOVERY_TARGETS}
    discovered_workday = 0

    def _scan(text: str) -> None:
        nonlocal discovered_workday
        for name, pattern, static_fn, discovered_fn in _DISCOVERY_TARGETS:
            counts[name] += _record_discovered(pattern, text, static_fn(), discovered_fn())
        for match in _WORKDAY_URL_PATTERN.finditer(text):
            subdomain = match.group(1).lower()
            if subdomain not in WORKDAY_COMPANIES and subdomain not in _discovered_workday_slugs:
                _discovered_workday_slugs[subdomain] = subdomain.replace("-", " ").title()
                discovered_workday += 1

    try:
        # workatastartup.com 職缺 API
        url = "https://www.workatastartup.com/jobs?tab=any&role=eng&remote=any&industry=any&usa_only=true&stage=any"
        resp = _safe_get(url)
        if resp:
            _scan(resp.text)
    except Exception:
        pass

    # 註：原本這裡還有一段「從 Simplify 發現新公司」的邏輯，但 Simplify 現在改用
    # Typesense 搜尋服務（見 scrape_simplify()），回傳的欄位裡刻意不包含
    # apply URL(公開搜尋金鑰的 exclude_fields 設定排除了 url 欄位)，沒有連結可以
    # 拿來解析 Ashby/Greenhouse/Lever/Workday 網址了，這段邏輯已經沒有作用，移除。

    # 從 GitHub 清單發現
    for github_url in GITHUB_LISTS:
        try:
            resp = _safe_get(github_url)
            if resp:
                _scan(resp.text)
        except Exception:
            pass

    if discovered_workday or any(counts.values()):
        _save_discovered_slugs()

    new_summary = " | ".join(f"{name}: {n} 家" for name, n in counts.items())
    total_summary = (
        f"Greenhouse: {len(_discovered_greenhouse_slugs)} 家 | Ashby: {len(_discovered_ashby_slugs)} 家 | "
        f"Lever: {len(_discovered_lever_slugs)} 家 | Workable: {len(_discovered_workable_slugs)} 家 | "
        f"Workday: {len(_discovered_workday_slugs)} 家"
    )
    print(f"  📌 新發現 {new_summary} | Workday: {discovered_workday} 家")
    print(f"  📌 累積 {total_summary}")


# ─── GitHub 清單 ──────────────────────────────────────────────────────────────
def _clean_github_cell(text: str) -> str:
    """
    把 markdown 連結 [文字](url) 或 HTML 標籤（<a>/<strong>/<img> 等）
    都清乾淨，只留下純文字。有些清單（例如 vanshb03、speedyapply）
    公司欄位是用 <a href="..."><strong>公司名</strong></a> 這種 HTML 格式，
    不是 markdown，之前只處理 markdown 格式導致抓不到。
    """
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)  # markdown [text](url) -> text
    text = _clean_html(text)  # 剩下的 HTML 標籤都清掉
    return text.strip()


def _extract_apply_url(line: str) -> str:
    """
    從整行找出真正的 apply 連結。支援兩種格式：
      1) markdown： [apply](https://...)
      2) HTML：     <a href="https://..."><img ... alt="Apply" ...></a>
                    （vanshb03、speedyapply 這類清單都是這種格式）

    注意：同一行常常還有另一個 <a href="..."> 是公司官網連結（包公司名稱用的），
    所以 HTML 這條規則要求 href 後面緊接著帶 alt="Apply" 的 <img>，
    避免誤抓成公司網站連結。
    """
    m = re.search(r'\[apply\]\(([^)]+)\)', line, re.IGNORECASE)
    if m:
        return m.group(1)
    m = re.search(r'<a\s+href="([^"]+)"[^>]*>\s*<img[^>]*alt=["\']apply["\']', line, re.IGNORECASE)
    if m:
        return m.group(1)
    return ""


# 公司欄位常用這個符號代表「跟上一列同一家公司」（同一家公司連續開很多缺時，
# 用箭頭省略重複打公司名），逐列處理的時候要記住上一個真正的公司名去補上，
# 不然職缺會被寫進 Notion 卻不知道是哪家公司（實測 SimplifyJobs 清單裡
# 這樣的職缺佔了 1/4 強）
_COMPANY_CONTINUATION_MARKERS = {"↳", "-", "—", ""}


def _parse_github_html_table(html_text: str) -> list[dict]:
    """
    解析用 HTML <table> 直接寫在 README 裡的職缺清單格式（SimplifyJobs 現在
    改用這種格式了，不是 markdown pipe table）。每個 <tr>...</tr> 會橫跨好幾
    行，跟下面逐行處理 markdown table 的邏輯不相容，所以整段 HTML 一起用
    DOTALL 抓，另外走一條路徑，共用 _clean_github_cell()/_extract_apply_url()
    （後者本來就支援 <a href="..."><img ... alt="Apply"></a> 這種格式，
    Application 欄位常常還有第二個 alt="Simplify" 的追蹤連結，靠 alt="Apply"
    這個條件才不會抓錯）。
    """
    jobs = []
    last_company = ""
    for row_match in re.finditer(r'<tr>(.*?)</tr>', html_text, re.S):
        row_html = row_match.group(1)
        if any(emoji in row_html for emoji in ["🔒", "🛂", "🇺🇸"]):
            continue
        cells = re.findall(r'<td[^>]*>(.*?)</td>', row_html, re.S)
        if len(cells) < 4:
            continue
        company = _clean_github_cell(cells[0])
        if company in _COMPANY_CONTINUATION_MARKERS:
            company = last_company
        elif company:
            last_company = company
        title = _clean_github_cell(cells[1])
        location = _clean_github_cell(cells[2])
        apply_url = _extract_apply_url(row_html)
        if not (company and title and apply_url):
            continue
        if not _is_intern_title(title):
            continue
        posted_days_ago = None
        if len(cells) >= 5:
            age_match = re.match(r'^(\d+)d$', _clean_github_cell(cells[4]))
            if age_match:
                posted_days_ago = int(age_match.group(1))
        jobs.append({
            "title": title, "company": company, "url": apply_url,
            "description": "", "location": location,
            "posted_days_ago": posted_days_ago,
        })
    return jobs


def scrape_github_lists() -> list[dict]:
    jobs = []
    for url in GITHUB_LISTS:
        short_name = url.split("/")[3] + "/" + url.split("/")[4]  # user/repo，方便看 log

        # 不用 _safe_get，因為它把所有失敗原因都吃掉了，先前 0 個結果查不出原因
        try:
            resp = requests.get(url, timeout=10, headers=HEADERS_BROWSER)
        except Exception as e:
            print(f"    ⚠️  GitHub 清單 {short_name} 抓取失敗（{type(e).__name__}: {e}）")
            continue

        if resp.status_code != 200:
            print(f"    ⚠️  GitHub 清單 {short_name} 回傳 HTTP {resp.status_code}（網址可能失效或分支/檔名改了）")
            continue

        if "<tbody>" in resp.text:
            html_jobs = _parse_github_html_table(resp.text)
            jobs.extend(html_jobs)
            print(f"    📄 GitHub 清單 {short_name}（HTML table 格式）：解析出 {len(html_jobs)} 筆符合條件的職缺")
            continue

        lines = resp.text.splitlines()
        found_this_source = 0
        last_company = ""
        # 診斷用計數器：0 筆結果時才印出來，找出到底卡在哪一關
        n_table_rows = 0       # 以 "|" 開頭、看起來像表格資料列的行數
        n_skip_emoji = 0       # 被 🔒/🛂/🇺🇸 篩掉
        n_skip_cols = 0        # 欄位數 < 3
        n_skip_nolink = 0      # 找不到 [apply](...) 連結
        n_skip_notintern = 0   # 標題不符合 intern 關鍵字

        for line in lines:
            if not line.startswith("|") or "---" in line or "Company" in line:
                continue
            n_table_rows += 1
            if any(emoji in line for emoji in ["🔒", "🛂", "🇺🇸"]):
                n_skip_emoji += 1
                continue
            cols = [c.strip() for c in line.split("|") if c.strip()]
            if len(cols) < 3:
                n_skip_cols += 1
                continue
            company = _clean_github_cell(cols[0])
            if company in _COMPANY_CONTINUATION_MARKERS:
                company = last_company
            elif company:
                last_company = company
            title = _clean_github_cell(cols[1])
            location = _clean_github_cell(cols[2])  # 第三欄固定是地點（兩種表格格式都是）
            # 不同清單的欄位數不一樣（有的是 Company|Role|Location|Apply，
            # 有的是 Company|Position|Location|Posting|Age，apply 連結不一定在最後一欄），
            # 所以整行都搜，不要假設連結一定在 cols[-1]
            apply_url = _extract_apply_url(line)
            if not apply_url:
                n_skip_nolink += 1
                continue
            if not (company and title and apply_url):
                continue
            if not _is_intern_title(title):
                n_skip_notintern += 1
                continue
            # 有些清單最後一欄是 "Age"（例如 "48d"、"0d"），可以拿來標註發布天數
            posted_days_ago = None
            age_match = re.match(r'^(\d+)d$', cols[-1]) if cols else None
            if age_match:
                posted_days_ago = int(age_match.group(1))
            jobs.append({
                "title": title, "company": company, "url": apply_url,
                "description": "", "location": location,
                "posted_days_ago": posted_days_ago,
            })
            found_this_source += 1

        print(f"    📄 GitHub 清單 {short_name}：抓到 {len(lines)} 行，解析出 {found_this_source} 筆符合條件的職缺")
        if found_this_source == 0 and n_table_rows > 0:
            print(f"       🔎 除錯：表格資料列 {n_table_rows} 行 中，"
                  f"emoji排除 {n_skip_emoji}、欄位不足 {n_skip_cols}、"
                  f"找不到apply連結 {n_skip_nolink}、非intern標題 {n_skip_notintern}")
        elif found_this_source == 0 and n_table_rows == 0:
            print(f"       🔎 除錯：完全沒有抓到任何以「|」開頭的表格列，"
                  f"可能抓到的不是預期的 markdown 內容（例如被導向錯誤頁面）")

    return jobs


# ─── Greenhouse ───────────────────────────────────────────────────────────────
def _scrape_greenhouse_single(slug: str, company_name: str) -> list[dict]:
    jobs = []
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    resp = _safe_get(url)
    if not resp:
        return jobs
    try:
        data = resp.json()
    except Exception:
        return jobs
    for job in data.get("jobs", []):
        title = job.get("title", "")
        if not _is_intern_title(title):
            continue
        job_url = job.get("absolute_url", "")
        description = _clean_html(job.get("content", "") or "")
        location = job.get("location", {}).get("name", "") if isinstance(job.get("location"), dict) else ""
        if title and job_url:
            jobs.append({"title": title, "company": company_name, "url": job_url, "description": description, "location": location})
    return jobs


def scrape_greenhouse() -> list[dict]:
    """爬 Greenhouse 公司：固定清單 + 動態發現的每次全跑；
    job-board-aggregator 公開清單數量龐大，分批輪流跑（見 _take_batch）"""
    core = dict(GREENHOUSE_COMPANIES)
    core.update(_discovered_greenhouse_slugs)
    extra = {slug: _slug_to_name(slug) for slug in _load_ats_directory("greenhouse") if slug not in core}
    batch = _take_batch("greenhouse", list(extra.items()), AGGREGATOR_BATCH_CHUNKS)

    return _concurrent_map(
        lambda item: _scrape_greenhouse_single(item[0], item[1]),
        list(core.items()) + batch,
    )


# ─── Ashby ────────────────────────────────────────────────────────────────────
def _scrape_ashby_single(slug: str, company_name: str) -> list[dict]:
    """爬單一 Ashby 公司

    原本打 jobs.ashbyhq.com 的內部 GraphQL endpoint，但 Ashby 把 isListed /
    jobPostingUrl 這兩個欄位從 schema 拿掉了，導致查詢一直回傳 GraphQL 錯誤、
    抓不到任何職缺（不只 Notion，所有 Ashby 公司都受影響）。改用 Ashby 官方
    文件記載的公開 REST API（posting-api），欄位穩定、不用碰內部 schema。
    """
    jobs = []
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    try:
        resp = requests.get(url, timeout=10, headers=HEADERS_BROWSER)
        postings = resp.json().get("jobs", [])
        for p in postings:
            if not p.get("isListed"):
                continue
            title = p.get("title", "")
            if not _is_intern_title(title):
                continue
            job_url = p.get("jobUrl", "")
            description = _clean_html(p.get("descriptionHtml", "") or "")
            if title and job_url:
                jobs.append({"title": title, "company": company_name, "url": job_url, "description": description})
    except Exception:
        pass
    return jobs


def scrape_ashby() -> list[dict]:
    """爬 Ashby 公司：固定清單 + 動態發現的每次全跑；
    job-board-aggregator 公開清單數量龐大，分批輪流跑（見 _take_batch）"""
    core = dict(ASHBY_COMPANIES)
    core.update(_discovered_ashby_slugs)
    extra = {slug: _slug_to_name(slug) for slug in _load_ats_directory("ashby") if slug not in core}
    batch = _take_batch("ashby", list(extra.items()), AGGREGATOR_BATCH_CHUNKS)

    return _concurrent_map(
        lambda item: _scrape_ashby_single(item[0], item[1]),
        list(core.items()) + batch,
    )


# ─── Lever ────────────────────────────────────────────────────────────────────
def _scrape_lever_single(slug: str, company_name: str) -> list[dict]:
    jobs = []
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    resp = _safe_get(url)
    if not resp:
        return jobs
    try:
        data = resp.json()
    except Exception:
        return jobs
    for job in data:
        title = job.get("text", "")
        if not _is_intern_title(title):
            continue
        job_url = job.get("hostedUrl", "")
        description = " ".join(_clean_html(item.get("content", "")) for item in job.get("lists", []))
        categories = job.get("categories", {})
        location = categories.get("location", "") if isinstance(categories, dict) else ""
        if title and job_url:
            jobs.append({"title": title, "company": company_name, "url": job_url, "description": description, "location": location})
    return jobs


def scrape_lever() -> list[dict]:
    """爬 Lever 公司：固定清單 + 動態發現的每次全跑；
    job-board-aggregator 公開清單數量龐大，分批輪流跑（見 _take_batch）"""
    core = dict(LEVER_COMPANIES)
    core.update(_discovered_lever_slugs)
    extra = {slug: _slug_to_name(slug) for slug in _load_ats_directory("lever") if slug not in core}
    batch = _take_batch("lever", list(extra.items()), AGGREGATOR_BATCH_CHUNKS)

    return _concurrent_map(
        lambda item: _scrape_lever_single(item[0], item[1]),
        list(core.items()) + batch,
    )


# ─── Workday ──────────────────────────────────────────────────────────────────
def _try_workday_combo(subdomain: str, version: str, site: str, company_name: str, timeout: float = 5):
    """
    嘗試單一 (version, site) 組合。
    回傳 (jobs, ok)：ok=True 代表這組合是有效的 Workday tenant（即使搜尋結果是空的），
    這樣才知道要不要把它寫進快取。
    """
    url = f"https://{subdomain}.{version}.myworkdayjobs.com/wday/cxs/{subdomain}/{site}/jobs"
    payload = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "intern"}
    # 公開職缺頁面網址一定要有 /en-US/{site}/ 這段前綴，externalPath 本身不包含它
    # （之前漏了這段，導致所有 Workday 職缺連結都是壞的，會被導到
    # community.workday.com/invalid-url）
    site_base = f"https://{subdomain}.{version}.myworkdayjobs.com/en-US/{site}"
    headers = {
        **HEADERS_BROWSER,
        "Accept": "application/json",
        # 部分 Workday tenant 的 WAF 會擋沒有合理 Referer 的請求
        "Referer": site_base,
    }
    try:
        resp = requests.post(url, json=payload, timeout=timeout, headers=headers)
        if resp.status_code != 200:
            return [], False
        data = resp.json()
        if "jobPostings" not in data:
            return [], False
        jobs = []
        for job in data.get("jobPostings", []):
            title = job.get("title", "")
            if not _is_intern_title(title):
                continue
            external_path = job.get("externalPath", "")
            job_url = f"{site_base}{external_path}" if external_path else ""
            # Workday 常見會回傳 locationsText（也可能沒有，.get() 拿不到就是空字串，不影響其他欄位）
            # 保守處理型別，萬一不是字串（例如是 list/dict）就直接轉字串，避免後面拼字串出錯
            _loc_raw = job.get("locationsText") or job.get("locations") or ""
            location = _loc_raw if isinstance(_loc_raw, str) else str(_loc_raw)
            # Workday 通常會回傳 postedOn，例如 "Posted Today"、"Posted 5 Days Ago"、
            # "Posted 30+ Days Ago"，可以拿來標註發布多久了
            posted_text = job.get("postedOn", "") or ""
            if not isinstance(posted_text, str):
                posted_text = str(posted_text)
            if title and job_url:
                jobs.append({
                    "title": title, "company": company_name, "url": job_url,
                    "description": "", "location": location,
                    "posted_text": posted_text,
                    # 搜尋 API 不會回傳 JD 全文，這裡先把拿全文要打的 detail
                    # endpoint 記下來，不在這裡就先抓——Workday 這個來源量太
                    # 大（單次執行常常有上千筆候選），對每一筆都多打一次
                    # request 太貴。改成呼叫端（scraper.py）在這筆已經通過
                    # 標題/週期/地區這些不需要 JD 全文的篩選之後，才用
                    # fetch_workday_description() 懶載入抓這筆的全文，見
                    # scraper.py 裡的說明。
                    "_wd_detail_url": f"https://{subdomain}.{version}.myworkdayjobs.com/wday/cxs/{subdomain}/{site}{external_path}" if external_path else "",
                })
        return jobs, True
    except Exception:
        return [], False


def fetch_workday_description(detail_url: str, timeout: float = 8) -> str:
    """職缺搜尋 API 不含 JD 全文，這裡另外打 detail endpoint 抓完整描述。
    2026-10 實測發現：description 永遠是空字串，導致簽證聲明/學歷限定/
    關鍵字黑名單這些靠 JD 全文判斷的篩選對 Workday 職缺完全沒作用過（搜尋
    API 的回應裡本來就沒有這個欄位，不是漏抓）。失敗就回傳空字串，呼叫端
    退回「這筆職缺沒有 JD 全文」的既有 fallback 行為，不讓整次執行因為
    單一筆 Workday detail 抓取失敗而壞掉。"""
    if not detail_url:
        return ""
    try:
        resp = requests.get(detail_url, headers=HEADERS_BROWSER, timeout=timeout)
        if resp.status_code != 200:
            return ""
        data = resp.json()
        raw = data.get("jobPostingInfo", {}).get("jobDescription", "") or ""
        return _clean_html(raw)
    except Exception:
        return ""


_SMARTRECRUITERS_URL_RE = re.compile(r"^https://jobs\.smartrecruiters\.com/([^/]+)/([^/?]+)")


def fetch_smartrecruiters_description(job_url: str, timeout: float = 8) -> str:
    """跟 fetch_workday_description() 一樣的問題：scrape_smartrecruiters() 的
    搜尋 API 回應裡沒有 JD 全文（description 永遠是空字串），簽證聲明/學歷
    限定這些篩選對 SmartRecruiters 職缺從來沒真的生效過。這裡另外打一次
    posting detail endpoint 抓完整描述。"""
    m = _SMARTRECRUITERS_URL_RE.match(job_url)
    if not m:
        return ""
    identifier, job_id = m.groups()
    try:
        resp = requests.get(
            f"https://api.smartrecruiters.com/v1/companies/{identifier}/postings/{job_id}",
            headers=HEADERS_BROWSER, timeout=timeout,
        )
        if resp.status_code != 200:
            return ""
        sections = resp.json().get("jobAd", {}).get("sections", {}) or {}
        parts = [v.get("text", "") for v in sections.values() if isinstance(v, dict)]
        return _clean_html(" ".join(parts))
    except Exception:
        return ""


_ORACLE_HCM_URL_RE = re.compile(
    r"^https://([^/]+)/hcmUI/CandidateExperience/en/sites/([^/]+)/job/([^/?]+)"
)


def fetch_oracle_hcm_description(job_url: str, timeout: float = 8) -> str:
    """跟 fetch_workday_description() 一樣的問題：scrape_oracle_hcm() 的搜尋
    API 回應裡 ExternalQualificationsStr/ExternalResponsibilitiesStr 這些欄位
    雖然存在，但實測對 intern 職缺一律是空的，JD 全文要另外打
    recruitingCEJobRequisitionDetails 這個 detail endpoint 才抓得到。"""
    m = _ORACLE_HCM_URL_RE.match(job_url)
    if not m:
        return ""
    host, site, job_id = m.groups()
    try:
        resp = requests.get(
            f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
            f"?onlyData=true&finder=ById;Id={job_id},siteNumber={site}",
            headers={**HEADERS_BROWSER, "Accept": "application/json"}, timeout=timeout,
        )
        if resp.status_code != 200:
            return ""
        items = resp.json().get("items", [])
        if not items:
            return ""
        item = items[0]
        parts = [
            item.get("ExternalDescriptionStr") or "",
            item.get("CorporateDescriptionStr") or "",
            item.get("OrganizationDescriptionStr") or "",
            item.get("ExternalQualificationsStr") or "",
            item.get("ExternalResponsibilitiesStr") or "",
        ]
        return _clean_html(" ".join(parts))
    except Exception:
        return ""


def _search_workday_combos(subdomain: str, company_name: str, combos: list[tuple[str, str]], max_workers: int = 8):
    """
    平行嘗試一批 (version, site) 組合。
    回傳 (jobs, version, site)：
      - 只要找到「有實際 intern 職缺」的組合，馬上回傳（不等其他 request）。
      - 如果只找到「合法但目前搜不到 intern」的組合（可能是公司真的沒開缺，
        也可能這不是真正給實習生看的 career site），先記下來當 fallback，
        但繼續讓其他 combo 跑完，因為同一家公司常常會有不只一個 Workday site
        （例如一個是一般職缺、一個是校園/實習專用），選錯就會漏掉真正有缺的那個。
      - 全部都沒有合法組合，回傳 (None, None, None)。
    """
    if not combos:
        return None, None, None

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)
    future_to_combo = {
        executor.submit(_try_workday_combo, subdomain, v, s, company_name): (v, s)
        for v, s in combos
    }
    fallback = None  # 合法但 0 筆 intern 結果的組合
    result = (None, None, None)
    try:
        for future in concurrent.futures.as_completed(future_to_combo):
            version, site = future_to_combo[future]
            try:
                jobs, ok = future.result()
            except Exception:
                continue
            if not ok:
                continue
            if jobs:
                # 找到真正有 intern 職缺的組合，這是最可靠的答案，直接用
                result = (jobs, version, site)
                break
            elif fallback is None:
                fallback = (jobs, version, site)
    finally:
        # 不等剩下的 request 跑完，找到答案就直接放手（Python 3.9+）
        executor.shutdown(wait=False, cancel_futures=True)

    if result[0] is not None:
        return result
    if fallback is not None:
        return fallback
    return None, None, None


def _scrape_workday_single(subdomain: str, company_name: str) -> list[dict]:
    """
    找出 subdomain 對應的正確 (version, site)，抓職缺。
    優先順序：已知 override → 磁碟快取（上次找到的組合）→ 平行搜尋。
    找到後存進快取，下次直接用，不用重新搜尋。
    """
    # 1. 已知特例，直接用，不用搜尋
    if subdomain in WORKDAY_OVERRIDES:
        version, site = WORKDAY_OVERRIDES[subdomain]
        jobs, ok = _try_workday_combo(subdomain, version, site, company_name)
        if ok:
            return jobs

    # 2. 上次成功找到的組合，先試這個（最快，通常 1 個 request 就好）
    cached = _workday_cache.get(subdomain)
    if cached and "version" in cached and "site" in cached:
        jobs, ok = _try_workday_combo(subdomain, cached["version"], cached["site"], company_name)
        if ok:
            return jobs
        # 快取失效了（公司可能換了 career site），清掉重新搜尋

    # 3. 太近期已經搜尋失敗過，先跳過，別浪費上百次 request
    if cached and cached.get("failed_at"):
        if time.time() - cached["failed_at"] < _WORKDAY_RETRY_AFTER_DAYS * 86400:
            return []

    print(f"  🔍 探索 Workday 版本: {company_name} ({subdomain}) ...")

    # 4. 平行搜尋，分兩階段：
    #    階段一：最常見的 "External" path，跑遍所有版本（大多數公司這階段就找到了）
    phase1 = [(v, "External") for v in WORKDAY_VERSIONS]
    jobs, version, site = _search_workday_combos(subdomain, company_name, phase1)

    #    階段二：階段一沒找到「有實際 intern 職缺」的組合時才進行
    #    （包含階段一完全沒找到合法組合，或只找到合法但 0 筆結果的情況——
    #     後者常常代表真正的實習專用 site 是別的名字，值得再找一次）
    if not jobs:
        other_sites = [s for s in WORKDAY_SITE_GUESSES if s != "External"]
        phase2 = [(v, s) for v in WORKDAY_VERSIONS for s in other_sites]
        jobs2, version2, site2 = _search_workday_combos(subdomain, company_name, phase2)
        if jobs2:
            # 階段二找到真正有職缺的組合，優先用這個
            jobs, version, site = jobs2, version2, site2
        elif jobs is None and version2 is not None:
            # 階段一完全沒有合法組合，階段二至少找到一個合法的（即使 0 筆），拿來當備援
            jobs, version, site = jobs2, version2, site2

    if jobs is not None:
        _workday_cache[subdomain] = {"version": version, "site": site}
        _save_workday_cache()
        return jobs

    # 找不到，記錄失敗時間，一段時間內不再重試
    _workday_cache[subdomain] = {"failed_at": time.time()}
    _save_workday_cache()
    return []


def _seed_workday_cache_from_directory() -> dict[str, str]:
    """
    job-board-aggregator 的 Workday 清單格式是 "tenant|instance|site"
    （例如 "23andme|wd5|23"），版本號跟 site path 已經解好了，不用再讓
    _scrape_workday_single 暴力搜尋 330 種組合。直接寫進 _workday_cache，
    下面 scrape_workday() 一樣呼叫 _scrape_workday_single，它會在第 2 步
    （讀快取）就直接命中，跳過整個暴力搜尋流程。

    只在該 tenant 目前沒有「已驗證成功」的組合時才覆蓋，避免蓋掉今天手動
    查證過、已經確定可用的組合（有些跟 aggregator 給的不一樣，例如公司
    换了 career site）。
    回傳 {tenant: 猜測的公司顯示名稱}，給 scrape_workday() 併入公司清單用。
    """
    tenants = {}
    for entry in _load_ats_directory("workday"):
        parts = entry.split("|")
        if len(parts) != 3:
            continue
        tenant, version, site = parts
        if not tenant:
            continue
        tenants[tenant] = _slug_to_name(tenant)
        existing = _workday_cache.get(tenant)
        if not existing or "version" not in existing:
            _workday_cache[tenant] = {"version": version, "site": site}
    _save_workday_cache()
    return tenants


def scrape_workday() -> list[dict]:
    """爬 Workday 公司：固定清單 + 動態發現的每次全跑；job-board-aggregator
    已解好 tenant|instance|site 的 12000+ 組公開清單數量龐大，分批輪流跑
    （見 _take_batch）。注意 _seed_workday_cache_from_directory() 本身
    （寫 _workday_cache）不受影響，還是每次幫全部 tenant 記錄好版本/site，
    只有實際打 API 掃職缺這步才分批。"""
    core = dict(WORKDAY_COMPANIES)
    core.update(_discovered_workday_slugs)
    aggregator_tenants = _seed_workday_cache_from_directory()
    extra = {t: n for t, n in aggregator_tenants.items() if t not in core}
    batch = _take_batch("workday", list(extra.items()), AGGREGATOR_BATCH_CHUNKS)

    return _concurrent_map(
        lambda item: _scrape_workday_single(item[0], item[1]),
        list(core.items()) + batch,
    )


# ─── Workable ────────────────────────────────────────────────────────────────
def scrape_workable() -> list[dict]:
    """爬所有 Workable 公司（固定清單 + 動態發現的）"""
    jobs = []

    all_workable = dict(WORKABLE_COMPANIES)
    all_workable.update(_discovered_workable_slugs)

    for slug, company_name in all_workable.items():
        url = f"https://apply.workable.com/api/v1/widget/accounts/{slug}"
        resp = _safe_get(url)
        if not resp:
            continue
        try:
            data = resp.json()
        except Exception:
            continue
        for job in data.get("jobs", []):
            title = job.get("title", "")
            if not _is_intern_title(title):
                continue
            job_id = job.get("shortcode", "")
            job_url = f"https://apply.workable.com/{slug}/j/{job_id}" if job_id else ""
            description = _clean_html(job.get("full_description", "") or job.get("description", "") or "")
            location = job.get("location", {})
            location_str = f"{location.get('city', '')} {location.get('country', '')}" if isinstance(location, dict) else ""
            if title and job_url:
                jobs.append({
                    "title": title,
                    "company": company_name,
                    "url": job_url,
                    "description": description + " " + location_str,
                })
        time.sleep(0.3)
    return jobs


# ─── SmartRecruiters ─────────────────────────────────────────────────────────
def scrape_smartrecruiters() -> list[dict]:
    """爬所有 SmartRecruiters 公司（固定清單）"""
    jobs = []

    for identifier, company_name in SMARTRECRUITERS_COMPANIES.items():
        url = f"https://api.smartrecruiters.com/v1/companies/{identifier}/postings?limit=100&offset=0&q=intern"
        resp = _safe_get(url)
        if not resp:
            continue
        try:
            data = resp.json()
        except Exception:
            continue
        for job in data.get("content", []):
            title = job.get("name", "")
            if not _is_intern_title(title):
                continue
            job_id = job.get("id", "")
            # 職缺網址不用帶標題 slug 也會 200（已手動驗證過），省一次 detail request
            job_url = f"https://jobs.smartrecruiters.com/{identifier}/{job_id}" if job_id else ""
            location_raw = job.get("location", {})
            location = location_raw.get("fullLocation", "") if isinstance(location_raw, dict) else ""
            posted_text = job.get("releasedDate", "") or ""
            if title and job_url:
                jobs.append({
                    "title": title, "company": company_name, "url": job_url,
                    "description": "", "location": location, "posted_text": posted_text,
                })
        time.sleep(0.3)
    return jobs


# ─── Oracle Cloud HCM (Fusion Recruiting) ──────────────────────────────────────
def scrape_oracle_hcm() -> list[dict]:
    """爬所有 Oracle Cloud HCM 公司（固定清單，host/site 每個租戶都不一樣，不能用公式猜）"""
    jobs = []
    headers = {**HEADERS_BROWSER, "Accept": "application/json"}

    for key, (host, site, company_name) in ORACLE_HCM_COMPANIES.items():
        url = (
            f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
            f"?onlyData=true&expand=requisitionList&finder=findReqs;siteNumber={site},limit=50,keyword=intern"
        )
        try:
            resp = requests.get(url, headers=headers, timeout=10)
            if resp.status_code != 200:
                continue
            data = resp.json()
        except Exception:
            continue
        # items 是包一層的陣列，實際搜尋結果（含 requisitionList）在 items[0]
        items = data.get("items", [])
        if not items:
            continue
        for job in items[0].get("requisitionList", []):
            title = job.get("Title", "")
            if not _is_intern_title(title):
                continue
            job_id = job.get("Id", "")
            job_url = f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{job_id}" if job_id else ""
            location = job.get("PrimaryLocation", "") or ""
            posted_text = job.get("PostedDate", "") or ""
            if title and job_url:
                jobs.append({
                    "title": title, "company": company_name, "url": job_url,
                    "description": "", "location": location, "posted_text": posted_text,
                })
        time.sleep(0.3)
    return jobs


# ─── RemoteOK ────────────────────────────────────────────────────────────────
def scrape_remoteok() -> list[dict]:
    jobs = []
    try:
        resp = _safe_get("https://remoteok.com/api?tag=intern")
        if not resp:
            return jobs
        data = resp.json()
        for job in data:
            if not isinstance(job, dict):
                continue
            title = job.get("position", "")
            if not _is_intern_title(title):
                continue
            company = job.get("company", "")
            job_url = job.get("url", "") or job.get("apply_url", "")
            description = _clean_html(job.get("description", "") or "")
            tags = " ".join(job.get("tags", []))
            if title and job_url:
                jobs.append({
                    "title": title,
                    "company": company,
                    "url": job_url,
                    "description": description + " " + tags,
                })
    except Exception:
        pass
    return jobs


# ─── aijobs.net ──────────────────────────────────────────────────────────────
def scrape_aijobs() -> list[dict]:
    jobs = []
    try:
        resp = _safe_get("https://aijobs.net/feed/json/")
        if not resp:
            return jobs
        data = resp.json()
        items = data.get("items", []) if isinstance(data, dict) else data
        for job in items:
            title = job.get("title", "") or job.get("position", "")
            if not _is_intern_title(title):
                continue
            company = job.get("company", "") or ""
            job_url = job.get("url", "") or job.get("id", "")
            description = _clean_html(job.get("content_html", "") or job.get("summary", "") or "")
            if title and job_url:
                jobs.append({
                    "title": title,
                    "company": company,
                    "url": job_url,
                    "description": description,
                })
    except Exception:
        pass
    return jobs


# ─── Google 徵才網站（2026 改版，見 _scrape_google_jobs()）────────────────────
def _slugify_google_title(title: str) -> str:
    """
    組出 Google Careers 新網站的職缺網址 slug。
    觀察到的規則：冒號、單引號等符號直接刪除(不留 hyphen)，
    其他非英數字元(空格、逗號...)才換成 hyphen。
    例：「Entwickler:in EFZ」→「entwicklerin-efz」（冒號消失，沒留 hyphen）
    """
    t = title.lower()
    t = re.sub(r"[:'’]", "", t)
    t = re.sub(r"[^a-z0-9]+", "-", t)
    return t.strip("-")


def _scrape_google_jobs() -> list[dict]:
    """
    Google 已經把整個徵才網站從 careers.google.com 搬到
    google.com/about/careers/applications/，舊的 API 網址(careers.google.com/api/...)
    已經失效，這也是之前 Google 職缺一直抓不到的原因。

    新網站是伺服器端渲染（SSR），職缺資料直接內嵌在 HTML 裡的
    <script>AF_initDataCallback({key: 'ds:1', ..., data:[...]})</script>
    區塊，不需要執行 JS、也不需要另外呼叫 API，直接抓 HTML 用正規表示式
    取出這段 JSON 資料就好（用真實瀏覽器驗證過這個結構）。
    """
    jobs = []
    url = (
        "https://www.google.com/about/careers/applications/jobs/results/"
        "?company=Google&company=YouTube&employment_type=INTERN_AND_APPRENTICE"
        "&target_level=INTERN_AND_APPRENTICE&hl=en_US"
    )
    try:
        resp = _safe_get(url)
        if not resp:
            return jobs

        html = resp.text
        script_blocks = re.findall(r"<script[^>]*>(.*?)</script>", html, re.DOTALL)
        ds1_block = next(
            (s for s in script_blocks if "AF_initDataCallback" in s and "key: 'ds:1'" in s),
            None,
        )
        if not ds1_block:
            return jobs

        m = re.search(r"data:(\[.*\]),\s*sideChannel", ds1_block, re.DOTALL)
        if not m:
            return jobs

        data = json.loads(m.group(1))
        jobs_raw = data[0] if data and isinstance(data[0], list) else []

        base_url = "https://www.google.com/about/careers/applications/jobs/results/"
        for entry in jobs_raw[:60]:
            try:
                job_id = entry[0]
                title = entry[1]
            except (IndexError, TypeError):
                continue
            if not title or not job_id or not _is_intern_title(title):
                continue

            # index 3、4 通常是 [null, html內容]（職責 / 資格要求）
            desc_parts = []
            for i in (3, 4):
                if len(entry) > i and isinstance(entry[i], list) and len(entry[i]) > 1:
                    desc_parts.append(_clean_html(entry[i][1] or ""))
            description = " ".join(desc_parts)

            # index 9 通常是地點清單: [[顯示名稱, [地址], 城市, 郵遞區號, 州, 國家], ...]
            location = ""
            if len(entry) > 9 and isinstance(entry[9], list) and entry[9]:
                loc_names = [loc[0] for loc in entry[9] if isinstance(loc, list) and loc]
                location = "; ".join(loc_names)

            # 只用職缺數字 ID 組網址，不要加 title 組成的 slug。
            # 原因：Google 同一個職缺在不同時間抓到的 title 文字格式會變
            # （例如「- BS - Summer 2027」vs「, BS, Summer 2027」)，
            # slug 跟著變就會讓同一個職缺每次產生不同網址，被誤判成新職缺重複寫入
            # Notion（實測過：Google 官網自己也是用純數字 ID 當 canonical 網址，
            # 加不加 slug 都能正確導到同一個職缺頁面）。
            job_url = f"{base_url}{job_id}"

            jobs.append({
                "title": title,
                "company": "Google",
                "url": job_url,
                "description": description,
                "location": location,
            })
    except Exception:
        pass

    return jobs


# ─── Apple 徵才網站（舊 API jobs.apple.com/api/role/search 已失效，見 _scrape_apple_jobs()）──
def _scrape_apple_jobs() -> list[dict]:
    """
    舊的 jobs.apple.com/api/role/search POST API 已經找不到對應的呼叫方式了
    （用真實瀏覽器監看網路請求，整個搜尋頁面載入過程都沒有打這支 API）。
    但 Apple 的職缺搜尋結果頁本身是伺服器端渲染，職缺卡片直接以完整的
    <a aria-label="職稱 職缺編號" href="/en-us/details/...">連結存在 HTML 裡，
    不需要呼叫任何 API，直接抓 HTML 用正規表示式解析就好（用真實瀏覽器驗證過結構）。
    """
    jobs = []
    url = "https://jobs.apple.com/en-us/search?search=software+engineer+intern&sort=relevance"
    try:
        resp = _safe_get(url)
        if not resp:
            return jobs

        html = resp.text
        # 職缺卡片標題連結長這樣：
        # <a ... aria-label="職稱 職缺編號" href="/en-us/details/職缺編號-其他編號/slug?team=XXXX">
        card_pattern = re.compile(r'aria-label="([^"]+?)\s+(\d{6,})"\s+href="(/en-us/details/[^"]+)"')
        for m in card_pattern.finditer(html):
            title, href = m.group(1), m.group(3)
            if not title or not _is_intern_title(title):
                continue
            job_url = f"https://jobs.apple.com{href}"

            # 地點資訊在卡片內接下來的一小段 HTML 裡
            snippet = html[m.end(): m.end() + 1500]
            loc_m = re.search(r'search-store-name-container-\d+">([^<]*)</span>', snippet)
            location = loc_m.group(1) if loc_m else ""

            jobs.append({
                "title": title,
                "company": "Apple",
                "url": job_url,
                "description": "",
                "location": location,
            })
    except Exception:
        pass

    return jobs


# ─── Microsoft 徵才網站（舊 API gcsservices.careers.microsoft.com 已失效，見下方）──
def _scrape_microsoft_jobs() -> list[dict]:
    """
    舊的 gcsservices.careers.microsoft.com/search/api/v1/search 打開直接是
    瀏覽器層級的 SSL/Privacy error，網域已經不能用了。
    用真實瀏覽器追查發現 Microsoft 現在把徵才網站架在 Eightfold.ai 這個
    第三方招募平台上（新網域 apply.careers.microsoft.com），職缺列表一樣是
    伺服器端渲染，職缺卡片是 <a href="/careers/job/{position_id}">...</a>，
    不需要呼叫任何 API，直接抓 HTML 用正規表示式解析就好
    （用真實瀏覽器監看網路請求 + 檢查 DOM 結構驗證過）。
    """
    jobs = []
    seen_urls = set()
    # 2026-12：原本只查 "software engineer intern" 這一組字，機器人相關職缺
    # （標題可能是 "Robotics Software Engineer Intern" 之類）如果這組字沒湊到
    # 足夠比重，可能擠不進單頁搜尋結果，所以另外補一組 "robotics engineer
    # intern" 分開查、結果合併（用 job_url 去重，避免兩組字都查到同一筆）。
    queries = ["software+engineer+intern", "robotics+engineer+intern", "computer+vision+intern"]
    for query in queries:
        url = f"https://apply.careers.microsoft.com/careers?query={query}&sort_by=timestamp"
        try:
            resp = _safe_get(url)
            if not resp:
                continue

            html = resp.text
            # 職缺卡片：<a href="/careers/job/{position_id}...">...<div class="title-XXX">職稱</div>
            # ...<div class="fieldValue-XXX">地點</div>...</a>
            # class 後面的 hash 是編譯出來的，之後版本可能會變，所以只認 class 前綴
            card_pattern = re.compile(r'<a\s+href="([^"]*?/careers/job/(\d+)[^"]*)"[^>]*>(.*?)</a>', re.DOTALL)
            for m in card_pattern.finditer(html):
                href, inner = m.group(1), m.group(3)
                title_m = re.search(r'class="[^"]*\btitle-\w+\b[^"]*"[^>]*>([^<]+)<', inner)
                if not title_m:
                    continue
                title = title_m.group(1).strip()
                if not title or not _is_intern_title(title):
                    continue

                loc_m = re.search(r'class="[^"]*\bfieldValue-\w+\b[^"]*"[^>]*>([^<]+)<', inner)
                location = loc_m.group(1).strip() if loc_m else ""

                job_url = href if href.startswith("http") else f"https://apply.careers.microsoft.com{href}"
                if job_url in seen_urls:
                    continue
                seen_urls.add(job_url)

                jobs.append({
                    "title": title,
                    "company": "Microsoft",
                    "url": job_url,
                    "description": "",
                    "location": location,
                })
        except Exception:
            continue

    return jobs


# ─── Tesla 徵才網站（舊 API tesla.com/.../careers/search/api 已失效，見下方）─────
def _scrape_tesla_jobs() -> list[dict]:
    """
    舊的 tesla.com/en_US/careers/search/api 現在打開直接 404，網址結構換了。
    用真實瀏覽器追查發現新的徵才頁面在 tesla.com/careers/search/，一樣是
    伺服器端渲染，職缺標題本身就是 <a class="...TitleLink...">連結，後面
    緊接著 3 個 <strong> 依序是部門/職缺類型/地點，不需要呼叫任何 API，
    直接抓 HTML 用正規表示式解析就好（用真實瀏覽器驗證過結構）。
    """
    jobs = []
    seen_urls = set()
    # 2026-12：原本只查 "software engineer intern"，另外補一組 "robotics
    # engineer intern" 分開查、結果合併（用 job_url 去重），機器人相關職缺
    # 標題可能湊不進單一關鍵字的單頁搜尋結果。
    queries = ["software+engineer+intern", "robotics+engineer+intern", "computer+vision+intern"]
    for query in queries:
        url = f"https://www.tesla.com/careers/search/?query={query}&site=US"
        try:
            resp = _safe_get(url)
            if not resp:
                continue

            html_text = resp.text
            card_pattern = re.compile(r'<a[^>]*class="[^"]*TitleLink[^"]*"[^>]*href="([^"]+)"[^>]*>([^<]+)</a>')
            for m in card_pattern.finditer(html_text):
                href, title = m.group(1), html.unescape(m.group(2)).strip()
                if not title or not _is_intern_title(title):
                    continue

                tail = html_text[m.end(): m.end() + 600]
                strongs = re.findall(r'<strong>([^<]*)</strong>', tail)
                location = html.unescape(strongs[2]).strip() if len(strongs) >= 3 else (html.unescape(strongs[-1]).strip() if strongs else "")

                job_url = href if href.startswith("http") else f"https://www.tesla.com{href}"
                if job_url in seen_urls:
                    continue
                seen_urls.add(job_url)

                jobs.append({
                    "title": title,
                    "company": "Tesla",
                    "url": job_url,
                    "description": "",
                    "location": location,
                })
        except Exception:
            continue

    return jobs


# ─── Netflix 徵才網站（舊 API jobs.netflix.com/api/search 已失效，見下方）────────
def _scrape_netflix_jobs() -> list[dict]:
    """
    舊的 jobs.netflix.com/api/search 現在整個回傳 404，網域結構整個換了。
    用真實瀏覽器追查發現 Netflix 現在也是把徵才網站架在 Eightfold.ai
    平台上（跟 Microsoft 同一家平台，只是不同客製化設定），新網域是
    explore.jobs.netflix.net。這個版本的職缺卡片本身沒有真的 <a href>
    連結（用 JS onClick 做前端路由），但職缺搜尋結果整包內嵌在頁面
    一段 <code> 標籤的 JSON 裡（data.positions 陣列），每筆職缺自帶
    canonicalPositionUrl 可以直接拿來當作 job_url，不需要自己組網址。
    """
    jobs = []
    seen_urls = set()
    # 2026-12：原本只查 "software engineer intern"，另外補一組 "robotics
    # engineer intern" 分開查、結果合併（用 job_url 去重），機器人相關職缺
    # 標題可能湊不進單一關鍵字的單頁搜尋結果。
    queries = ["software+engineer+intern", "robotics+engineer+intern", "computer+vision+intern"]
    for query in queries:
        url = f"https://explore.jobs.netflix.net/careers?query={query}"
        try:
            resp = _safe_get(url)
            if not resp:
                continue

            html_text = resp.text
            code_blocks = re.findall(r"<code[^>]*>(.*?)</code>", html_text, re.DOTALL)
            data = None
            for block in code_blocks:
                # <code> 標籤裡的內容可能被 HTML entity 編碼過（例如 &quot;），
                # 要先 unescape 才能正確判斷跟解析 JSON
                unescaped = html.unescape(block)
                if '"positions"' in unescaped:
                    try:
                        data = json.loads(unescaped)
                        break
                    except Exception:
                        continue
            if not data:
                continue

            for p in data.get("positions", [])[:60]:
                title = p.get("name", "")
                if not title or not _is_intern_title(title):
                    continue

                job_url = p.get("canonicalPositionUrl", "")
                if not job_url:
                    pid = p.get("id", "")
                    job_url = f"https://explore.jobs.netflix.net/careers/job/{pid}" if pid else ""
                if not job_url or job_url in seen_urls:
                    continue
                seen_urls.add(job_url)

                location = p.get("location", "") or ""
                description = _clean_html(p.get("job_description", "") or "")

                jobs.append({
                    "title": title,
                    "company": "Netflix",
                    "url": job_url,
                    "description": description,
                    "location": location,
                })
        except Exception:
            continue

    return jobs


def _scrape_meta_jobs() -> list[dict]:
    """
    Meta 的徵才網站是純前端 React SPA，職缺資料完全不在原始 HTML 裡
    （用真實瀏覽器檢查過，`requests.get()` 拿到的原始 HTML 只有 meta
    tag，沒有任何職缺內容或內嵌 JSON），跟 Google/Apple/Microsoft/Netflix/
    Tesla 那種「SSR，資料就內嵌在初始 HTML 裡」的模式完全不同。

    職缺資料是瀏覽器載入頁面後，前端自己去打 https://www.metacareers.com/graphql
    （用 Meta 內部的 persisted query / doc_id 機制，不接受自訂 query 文字，
    刻意防爬），拿到回應後才在前端組出畫面。試過兩種在頁面內注入 JS 攔截的
    方法：(1) 覆寫 window.fetch (2) 覆寫 Response.prototype.json/text，
    兩種都攔截不到任何東西 — 即使用瀏覽器確認真的有 5 筆成功的 /graphql
    POST 請求（狀態碼 200），我的 hook 還是 0 次攔截成功。原因是 Meta 的
    前端 bundle 在頁面載入當下就已經把 fetch/Response 的原生參照存起來了，
    事後才注入的 hook 完全攔不到 — 這是結構性問題，不是 timing bug。

    唯一可靠的做法是用真正的無頭瀏覽器在「網路層」被動監聽真實送出的
    /graphql 回應內容（不用自己組 query，就只是觀察瀏覽器自己打出去的
    請求，跟 Playwright/Selenium 測試工具監看網路流量原理一樣，這種攔截
    發生在 CDP 協定層，不受頁面 JS 影響）。這裡用 Playwright 做這件事。

    實際欄位名稱（用真實瀏覽器攔截驗證過，2026-07）：
    data.job_search_with_featured_jobs_v2.all_jobs，每筆職缺長這樣：
    {"id": "...", "title": "...", "locations": ["Redmond, WA"],
     "teams": [...], "sub_teams": [...]}
    — 沒有現成的 url 欄位（要自己用 id 組 https://www.metacareers.com/jobs/{id}），
    locations 是純字串陣列（不是 dict）。同一個欄位名稱 job_search_with_featured_jobs_v2
    在不同次 GraphQL 呼叫可能只回傳 {"job_count": N}（用於畫面上的「N Items」文字），
    要挑有 "all_jobs" 的那次回應才是真正的職缺清單。

    需要額外安裝（使用者的機器上要跑一次）：
        pip install playwright
        playwright install chromium
    如果沒安裝，這裡會印出提示並回傳空清單，不會讓整支爬蟲掛掉。
    """
    jobs = []
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  ⚠️  Meta 爬蟲需要 Playwright，尚未安裝，先跳過。"
              "安裝方式: pip install playwright && playwright install chromium")
        return jobs

    captured = {}

    def _handle_response(response):
        try:
            if "graphql" not in response.url or response.request.method != "POST":
                return
            data = response.json()
            js_field = (data or {}).get("data", {}).get("job_search_with_featured_jobs_v2")
            if isinstance(js_field, dict) and js_field.get("all_jobs"):
                captured["results"] = js_field["all_jobs"]
        except Exception:
            pass

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.on("response", _handle_response)
            page.goto(
                "https://www.metacareers.com/jobsearch/?q=intern",
                wait_until="networkidle",
                timeout=30000,
            )
            page.wait_for_timeout(3000)  # 保險起見多等一下非同步回應跑完
            browser.close()
    except Exception as e:
        print(f"  ⚠️  Meta Playwright 爬取失敗: {e}")
        return jobs

    for j in captured.get("results", [])[:60]:
        try:
            title = j.get("title", "")
            if not title or not _is_intern_title(title):
                continue

            job_id = j.get("id", "")
            if not job_id:
                continue
            job_url = f"https://www.metacareers.com/jobs/{job_id}"

            locations = j.get("locations") or []
            if locations and isinstance(locations[0], dict):
                location = "; ".join(loc.get("location", "") for loc in locations if loc.get("location"))
            elif locations:
                location = "; ".join(str(loc) for loc in locations)
            else:
                loc_obj = j.get("location")
                location = loc_obj.get("location", "") if isinstance(loc_obj, dict) else (loc_obj or "")

            teams = j.get("teams") or []
            sub_teams = j.get("sub_teams") or []
            description = ", ".join(teams + sub_teams)

            jobs.append({
                "title": title,
                "company": "Meta",
                "url": job_url,
                "description": description,
                "location": location,
            })
        except Exception:
            continue

    return jobs


# ─── Big Tech 各家自建 API ────────────────────────────────────────────────────
def scrape_big_tech() -> list[dict]:
    jobs = []

    # Google（新網站是 SSR，見 _scrape_google_jobs()）
    jobs.extend(_scrape_google_jobs())

    # Apple（舊 API 已失效，新版見 _scrape_apple_jobs()）
    jobs.extend(_scrape_apple_jobs())

    # Microsoft（舊 API gcsservices.careers.microsoft.com 已失效，見 _scrape_microsoft_jobs()）
    jobs.extend(_scrape_microsoft_jobs())

    # Meta（純前端 SPA，需要 Playwright 監聽網路層回應，見 _scrape_meta_jobs()）
    jobs.extend(_scrape_meta_jobs())

    # Amazon
    try:
        resp = _safe_get(BIG_TECH_APIS["Amazon"])
        if resp:
            for job in resp.json().get("jobs", [])[:30]:
                title = job.get("title", "")
                if not _is_intern_title(title):
                    continue
                job_id = job.get("id_icims", "")
                job_url = f"https://www.amazon.jobs/en/jobs/{job_id}" if job_id else ""
                description = _clean_html(job.get("description", "") or "")
                if title and job_url:
                    jobs.append({"title": title, "company": "Amazon", "url": job_url, "description": description})
    except Exception:
        pass

    # Netflix（舊 API jobs.netflix.com/api/search 已 404，見 _scrape_netflix_jobs()）
    jobs.extend(_scrape_netflix_jobs())

    # Tesla（舊 API tesla.com/.../careers/search/api 已 404，見 _scrape_tesla_jobs()）
    jobs.extend(_scrape_tesla_jobs())

    return jobs


# ─── Simplify ──────────────────────────────────────────────────────────────────
def scrape_simplify() -> list[dict]:
    """
    Simplify 網站的即時搜尋其實是直接打第三方搜尋服務 Typesense
    (js-ha.simplify.jobs)，用的是「範圍受限的公開搜尋金鑰」——不需要登入，
    用真實瀏覽器截取過實際的請求驗證過(無痕視窗、沒登入一樣抓得到，
    找到的職缺數量跟網站上顯示的一致)。

    這組公開金鑰刻意排除了 url 欄位(exclude_fields 設定)，回傳資料裡沒有
    真正的申請連結，所以這裡改用職缺自己的 id 組成 Simplify 網站上的
    深連結(https://simplify.jobs/jobs?jobId=...)，可以直接點進去看該職缺、
    再從那邊連到真正的申請頁面。

    注意：實測發現只帶 jobId 這一個參數，Simplify 網站會抓不到該職缺、
    退回顯示別的職缺（真實發生過：點 Palantir 的連結卻顯示 Tesla 的職缺）。
    必須額外帶上跟篩選條件一致的 state / country / seasons / jobType，
    網站才能正確定位到該職缺（用瀏覽器實測驗證過，不需要 query 參數）。
    """
    jobs = []
    try:
        # seasons 篩選條件跟 config.py 的 ALLOWED_CYCLES 保持一致
        # （Typesense 這邊要 Title Case，例如 "summer 2027" -> "Summer 2027"）
        allowed_season_titles = [cycle.title() for cycle in ALLOWED_CYCLES]
        seasons = ",".join(f"`{s}`" for s in allowed_season_titles)
        filter_by = (
            f"(countries:=[`United States`] && seasons:[{seasons}] && type:[`Internship`])"
        )
        params = {
            "use_cache": "true",
            "query_by": "title,company_name,functions,locations",
            "per_page": 100,
            "sort_by": "promoted_rank:desc,_text_match:desc,shuffle_key:asc",
            "q": "*",
            "filter_by": filter_by,
            "page": 1,
            "group_by": "company_id",
            "group_limit": 5,
            "x-typesense-api-key": SIMPLIFY_TYPESENSE_KEY,
        }
        resp = requests.get(SIMPLIFY_SEARCH_URL, params=params, timeout=10, headers=HEADERS_BROWSER)
        if resp.status_code != 200:
            return jobs
        data = resp.json()
        seen_company_title_location = set()

        for group in data.get("grouped_hits", []):
            for hit in group.get("hits", []):
                doc = hit.get("document", {})
                title = doc.get("title", "")
                if not title or not _is_intern_title(title):
                    continue

                company = doc.get("company_name", "")
                job_id = doc.get("id", "")
                if not company or not job_id:
                    continue

                # 從該職缺自己的 seasons 清單裡，挑一個有在 ALLOWED_CYCLES 內的
                # 值放進深連結，讓網址跟篩選條件一致（不然會抓不到、跳成別的職缺）
                doc_seasons = doc.get("seasons") or []
                matched_season = next(
                    (s for s in doc_seasons if s in allowed_season_titles),
                    allowed_season_titles[0] if allowed_season_titles else "",
                )
                job_url = (
                    "https://simplify.jobs/jobs?"
                    + urlencode({
                        "state": "United States",
                        "country": "United States",
                        "seasons": matched_season,
                        "jobId": job_id,
                        "jobType": "Internship",
                    })
                )

                locations = doc.get("locations") or []
                location = "; ".join(locations)
                functions = doc.get("functions") or []
                majors = doc.get("majors") or []
                description = ", ".join(functions + majors)

                # 2026-08 實測發現 Simplify 自己的索引偶爾會把同一個職缺存成
                # 好幾筆不同 id（例如 Jones Lang LaSalle 的 Capital Markets
                # Intern 重複了 4 次），用「公司+標題+地點」擋掉——同公司同
                # 標題但地點不同（很多城市都開的實習）還是視為不同職缺保留。
                dedup_key = (company.lower().strip(), title.lower().strip(), location.lower().strip())
                if dedup_key in seen_company_title_location:
                    continue
                seen_company_title_location.add(dedup_key)

                jobs.append({
                    "title": title,
                    "company": company,
                    "url": job_url,
                    "description": description,
                    "location": location,
                })
    except Exception:
        pass
    return jobs


def scrape_big_tech_extended() -> list[dict]:
    """
    擴充的 Big Tech 爬蟲

    註：原本這裡有 Meta 的舊 GraphQL 呼叫方式（直接 POST 自訂 query 文字），
    但 Meta 的 /graphql 現在只接受內部 persisted query（doc_id），不接受
    自訂 query 文字，這段舊碼一直是回傳空清單。Meta 已改用 Playwright
    監聽網路層回應的方式，移到 scrape_big_tech() 的 _scrape_meta_jobs()，
    這裡不再重複處理。

    註：原本這裡也有一段重複的 Workday 大公司清單（Nvidia/Intel/Qualcomm/IBM/
    Salesforce/Adobe/Snap/PayPal），會跟 scrape_workday() 重複抓兩次。
    現已統一移進 config.py 的 WORKDAY_COMPANIES + WORKDAY_OVERRIDES，
    交給 scrape_workday() 處理，這裡不用重複做。
    """
    return []


# ─── JobSpy (Indeed + Google + LinkedIn) ──────────────────────────────────────
def _jobspy_rows_to_jobs(results, seen_company_title_location: set) -> list[dict]:
    """把 JobSpy 回傳的 DataFrame 轉成內部 job dict，Indeed/Google/LinkedIn
    共用同一套標題篩選／Big Tech 排除／(公司,標題,地點) 去重邏輯。"""
    jobs = []
    for _, row in results.iterrows():
        title = str(row.get("title", "") or "")
        company = str(row.get("company", "") or "")
        job_url = str(row.get("job_url", "") or "")
        description = str(row.get("description", "") or "")
        location = str(row.get("location", "") or "")

        if not _is_intern_title(title):
            continue
        if not title or not job_url or job_url == "nan":
            continue

        # Big Tech 公司已經有專屬官方爬蟲(scrape_big_tech() 等)直接
        # 打官網 API/SSR 頁面，資料更完整也更即時。Indeed/Google Jobs/
        # LinkedIn 上同一個官方職缺常被轉貼成幾十筆不同 job_url(同一職缺、
        # 不同 jk= ID)，混進來只會造成同一份工作在 Notion 裡重複一堆筆，
        # 所以這裡直接跳過，交給專屬爬蟲處理就好。
        if any(bt in company.lower() for bt in BIG_TECH_COMPANIES):
            continue

        # 上面那個「同一職缺、不同 jk= ID」的問題其實不只發生在 Big
        # Tech：search_terms 裡 5 個關鍵字互有重疊（"software
        # engineer intern" 跟 "software developer intern" 常常
        # 搜到同一批職缺），同一個真實職缺被不同關鍵字搜到時，
        # Indeed 常給不同的 job_url，光靠外層 deduplicate() 的
        # 網址比對抓不出來。2026-08 實測 L3Harris 一個職缺重複到
        # 7 筆。這裡用「公司+標題+地點」在這次執行內先做一輪去重
        # （不用網址，因為網址本來就是問題所在）——同公司同標題但
        # 地點不同的職缺（例如很多城市都開的實習）還是視為不同職缺，
        # 不會被誤刪。這個 set 是三個來源（indeed/google/linkedin）共用的，
        # 同一職缺被不同站重複抓到時也會在這裡先擋掉一輪。
        dedup_key = (company.lower().strip(), title.lower().strip(), location.lower().strip())
        if dedup_key in seen_company_title_location:
            continue
        seen_company_title_location.add(dedup_key)

        jobs.append({
            "title": title,
            "company": company,
            "url": job_url,
            "description": description,
            "location": location,
        })
    return jobs


def scrape_jobspy() -> list[dict]:
    """
    用 JobSpy 爬 Indeed、Google Jobs、LinkedIn。

    LinkedIn 跟 Indeed/Google 分開成兩個獨立的 scrape_jobs() 呼叫、各自
    try/except，刻意不放進同一次呼叫：JobSpy 內部用 ThreadPoolExecutor
    平行爬多個站，裡面任何一個站拋出例外（LinkedIn 訪客頁被限流時會拋
    LinkedInException）都會讓 future.result() 往外炸、直接吃掉同一次呼叫
    裡其他站（Indeed/Google）本來已經抓到的結果。分開呼叫可以保證 LinkedIn
    不穩時不會連帶拖累原本穩定的 Indeed/Google。

    LinkedIn 本身是爬公開訪客頁 HTML（不登入，見 jobspy/linkedin/__init__.py），
    不會有帳號停權風險，但訪客頁有頻率限制，爬多了會被暫時封 IP。這裡故意
    量壓低（比 Indeed/Google 少搜尋關鍵字、results_wanted 也比較小），先觀察
    一段時間穩不穩，之後有需要再調整。
    """
    jobs = []
    seen_company_title_location = set()
    try:
        from jobspy import scrape_jobs
        import pandas as pd

        search_terms = [
            "software engineer intern",
            "machine learning intern",
            "data science intern",
            "software developer intern",
            "AI engineer intern",
            "robotics engineer intern",
            "computer vision intern",
        ]

        for term in search_terms:
            try:
                results = scrape_jobs(
                    site_name=["indeed", "google"],
                    search_term=term,
                    location="United States",
                    results_wanted=50,
                    hours_old=168,  # 7 天內
                    country_indeed="USA",
                )

                if results is not None and not results.empty:
                    jobs.extend(_jobspy_rows_to_jobs(results, seen_company_title_location))

                time.sleep(3)  # 避免觸發 rate limit

            except Exception:
                continue

        linkedin_terms = [
            "software engineer intern",
            "machine learning intern",
            "data science intern",
            "robotics engineer intern",
            "computer vision intern",
        ]

        # 2026-12：LinkedIn 訪客頁在 GitHub Actions 的機房 IP 上幾乎每次都被
        # 429 擋掉（"blocked: use a proxy"）。改用 Webshare 免費方案的機房
        # proxy（10 組，GitHub Secret WEBSHARE_PROXIES 存成逗號分隔的
        # "user:pass@ip:port" 清單）繞過去——不保證一定有用（還是機房 IP，
        # 只是換一個供應商），但至少不是跟 GitHub 自己共用、已經被大量濫用
        # 到全部拉黑的那個 IP 池。沒設這個 secret 就維持原本不帶 proxy 的行為。
        linkedin_proxies = [
            p.strip() for p in os.environ.get("WEBSHARE_PROXIES", "").split(",") if p.strip()
        ] or None

        for term in linkedin_terms:
            try:
                results = scrape_jobs(
                    site_name=["linkedin"],
                    search_term=term,
                    location="United States",
                    results_wanted=25,
                    hours_old=168,  # 7 天內
                    proxies=linkedin_proxies,
                )

                if results is not None and not results.empty:
                    jobs.extend(_jobspy_rows_to_jobs(results, seen_company_title_location))

                time.sleep(5)  # LinkedIn 訪客頁限流比 Indeed/Google 更敏感，延遲拉長一點

            except Exception:
                continue

    except ImportError:
        print("  ⚠️  JobSpy 未安裝，跳過 Indeed/Google/LinkedIn 來源")
    except Exception:
        pass

    return jobs