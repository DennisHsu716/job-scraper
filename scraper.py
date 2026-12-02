"""
scraper.py — 主執行入口
用法: python3 scraper.py
"""

import re
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

import requests

from config import MAX_JOBS_PER_RUN, GRADE_TO_POSSIBILITY
from scrapers import (
    scrape_github_lists,
    scrape_greenhouse,
    scrape_ashby,
    scrape_lever,
    scrape_workday,
    scrape_workable,
    scrape_smartrecruiters,
    scrape_oracle_hcm,
    scrape_remoteok,
    scrape_aijobs,
    scrape_big_tech,
    scrape_big_tech_extended,
    scrape_simplify,
    scrape_jobspy,
    discover_slugs_from_workatastartup,
    fetch_workday_description,
    fetch_smartrecruiters_description,
    fetch_oracle_hcm_description,
)
from scorer import should_include, is_intern, is_allowed_cycle, is_us_based, grade_fit, cycle_rank, determine_resume
from notion_writer import (
    write_job,
    build_why_it_fits,
    build_posted_note,
    is_big_tech,
    get_all_pages,
    archive_page,
)


_COMPANY_SUFFIXES = (" inc.", " inc", " llc", " corp.", " corp", " corporation", " co.", " ltd.", " ltd")


def _normalize_company(company: str) -> str:
    c = company.lower().strip()
    for suffix in _COMPANY_SUFFIXES:
        if c.endswith(suffix):
            c = c[: -len(suffix)].strip()
    return c


def _normalize_title(title: str) -> str:
    return title.lower().strip()


# 聚合器/GitHub 清單常常在轉貼別人的職缺連結時，自己加一段 utm_source=.../
# ref=... 這種純追蹤用的 query string（例如同一個 Greenhouse 職缺，直接來源
# 抓到的是乾淨網址，GitHub 清單轉貼的版本卻帶著 ?utm_source=github-vansh-ouckah）。
# 2026-10 實測發現 Scale AI 的同一個職缺因為這樣被當成兩筆不同網址寫進
# Notion 兩次：deduplicate() 的網址去重、跟「是不是已經在 Notion 裡」的比對
# 都是純字串比對，比對不出「這其實是同一個職缺」。這份清單只放「確定是純
# 追蹤、不影響職缺本身是哪一筆」的參數名——像 Indeed 的 jk=、Stripe 這類
# 把 job id 直接放在 query string 裡的 gh_jid= 絕對不能加進來，加了會讓
# 不同職缺被誤判成同一筆。
_TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref", "embed"}

# Ashby／Lever 的職缺頁除了上面那種純 query string 追蹤參數，另外還有一種
# 「直接申請」深連結，網址是同一個職缺頁後面多加一段路徑，跟原本的職缺頁是
# 同一筆（例如 .../skydio/{uuid} 跟 .../skydio/{uuid}/application 是同一個
# 職缺；Lever 則是 .../{uuid} 跟 .../{uuid}/apply）。2026-10 實測發現這種
# 漏網之魚躲過了純 query string 的清理，繼續用路徑比對會抓到的其他 ATS
# （如果以後發現類似情況）再加進這份清單，不要用更寬鬆的規則（例如整段
# path 砍到只剩第一段），那樣對 Greenhouse/Lever 這種「公司/job-id」就只有
# 兩段路徑的網址會直接砍掉 job id，誤判成同一家公司底下所有職缺都是同一筆。
_STRIPPABLE_PATH_SUFFIXES = {
    "jobs.ashbyhq.com": ("/application",),
    "jobs.lever.co": ("/apply",),
}


def _strip_tracking_params(url: str) -> str:
    """拿掉網址裡純追蹤用的 query 參數／已知的「直接申請」路徑後綴，讓同一個
    職缺不會因為來源不同、帶著不同的追蹤參數或深連結路徑而被當成不同網址，
    見上面 _TRACKING_PARAMS／_STRIPPABLE_PATH_SUFFIXES 的說明。"""
    if not url:
        return url
    parts = urlsplit(url)
    path = parts.path
    for suffix in _STRIPPABLE_PATH_SUFFIXES.get(parts.netloc, ()):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    if not parts.query:
        return urlunsplit((parts.scheme, parts.netloc, path, "", parts.fragment)) if path != parts.path else url
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in _TRACKING_PARAMS]
    new_query = urlencode(kept)
    return urlunsplit((parts.scheme, parts.netloc, path, new_query, parts.fragment))


# 2026-10 實測發現：有些 GitHub 清單自己做了短網址服務（例如 go.vansh.nyc），
# 網址本身完全看不出目的地是哪個職缺，跟直接來源抓到的同一個職缺網址（例如
# Ashby 的 jobs.ashbyhq.com/...）完全是不同字串，連公司名稱寫法都可能不一樣
# （"Rivian" vs "Rivian and Volkswagen Group Technologies"），純網址比對、
# (公司,標題) 比對都抓不到是同一筆。只對已知的短網址服務網域解開 redirect，
# 不對所有網址都做（太貴），失敗就用原網址，不讓整次執行卡住。
_SHORT_LINK_DOMAINS = {"go.vansh.nyc"}


def _resolve_short_link(url: str) -> str:
    if not url:
        return url
    parts = urlsplit(url)
    if parts.netloc not in _SHORT_LINK_DOMAINS:
        return url
    try:
        resp = requests.head(url, allow_redirects=True, timeout=5)
        # 原本要求 status_code < 400 才採用解開的網址，但 2026-10 實測發現
        # go.vansh.nyc 轉的某些目的地（像 Old Mission 的 Greenhouse 自訂網域）
        # 對 HEAD request 的反爬蟲機制會回 403，即使 redirect chain 本身已經
        # 正確走完、resp.url 已經是真正的職缺網址。只要 redirect 真的發生過
        # （resp.url 跟原網址不一樣），目的地本身的狀態碼就不重要——我們只是
        # 要那個網址字串，不是要它的內容。
        if resp.url and resp.url != url:
            return resp.url
    except requests.RequestException:
        pass
    return url


# 2026-10 實測發現：同一個 Workday 職缺常常被公司自己重複掛在不同的
# career site 別名底下——locale 前綴（/en-US/）有沒有加、site slug 大小寫
# 或名稱不同（Visa 底下 "Visa" vs "Visa_Early_Careers"、Cohesity 底下
# "Cohesity_Careers" vs "en-US/cohesity_careers"、KLA 底下 "search" vs
# "ur"），網址字面完全不同，純網址比對抓不到。但 Workday 的 requisition ID
# （網址最後 _R12345 這段）在同一個 tenant 底下是唯一的，重複掛的版本常常
# 只差在結尾多一個 "-1"（Workday 替代張貼版本號），所以用
# (subdomain, 去掉結尾 repost 版本號的 reqid) 當 key 就能把這些別名收斂成
# 同一筆。注意：reqid 本身常常就含有連字號（例如 Republic 的 "R-181783"），
# 不能直接把整段「-數字」都當成 repost 版本號砍掉，那樣會把不同城市、reqid
# 完全不同的真實職缺也誤判成同一筆（"R-181783" 跟 "R-181778" 都會被砍成
# 只剩 "R"）。只砍結尾 1~2 位數字的 repost 版本號（實測看到的都是 "-1"／
# "-2"），reqid 本身的數字段通常比這個長，不會被誤砍。
_WORKDAY_URL_RE = re.compile(
    r"^https://([^.]+)\.wd\d+\.myworkdayjobs\.com/"
    r"(?:[a-z]{2}-[A-Z]{2}/)?[^/]+/job/[^/]+/.+?_([A-Za-z0-9-]+)$"
)
_WORKDAY_REPOST_SUFFIX = re.compile(r"-\d{1,2}$")

# 2026-10 實測發現：Indeed 的 jk= 不是穩定的職缺識別碼——同一個真實職缺被
# JobSpy 在不同天重新爬到時，Indeed 常常給出完全不同的 jk（例如 Aurora
# Innovation 的同一個 intern 職缺，10/27 爬到 jk=7a57851db3d30273，10/28
# 爬到 jk=b2f69bc51cedd9dd）。這跟其他別名問題不一樣：不是「同一職缺有多種
# 網址寫法」，而是「網址本身每次爬都會變」，不管網址比對規則怎麼寫都不可能
# 靠網址抓到是同一筆。只能退回去用 (公司, 標題) 當識別——跨公司同職缺撞
# 名的風險比其他情況高一點（沒有地點可以一起比對，Notion 也沒存地點），
# 但 Indeed 這個識別碼完全不可靠，不這麼做的話同一個職缺只要持續在 Indeed
# 上開著，每天都會被重複寫入一次。
_INDEED_VIEWJOB_RE = re.compile(r"^https://(?:www\.)?indeed\.com/viewjob\b")


def _dedup_key(url: str, company: str = "", title: str = "") -> str:
    """把網址（必要時搭配公司／標題）轉成去重比對用的 key（不是拿來寫入
    Notion 的顯示網址，那個還是用原本清理過的真實網址）。Workday 跟 Indeed
    需要特殊處理，見上面說明；其他來源網址本身就是唯一識別，直接原樣當
    key。"""
    if _INDEED_VIEWJOB_RE.match(url) and company and title:
        return f"indeed:{_normalize_company(company)}:{_normalize_title(title)}"

    m = _WORKDAY_URL_RE.match(url)
    if not m:
        return url
    subdomain, reqid = m.groups()
    base_reqid = _WORKDAY_REPOST_SUFFIX.sub("", reqid)
    return f"workday:{subdomain.lower()}:{base_reqid.lower()}"


# 聚合器來源：這些平台會把「別的公司自己的 ATS 上」的職缺重新索引一份，
# 網址是聚合器自己站內的深連結（Simplify 是 jobId 深連結、Indeed 是
# jk= 追蹤 ID），跟原始 ATS 的網址完全不同，純網址去重抓不到。2026-09
# 實測發現不只 Simplify 有這問題，JobSpy 抓的 Indeed 結果一樣會跟 Lever
# 直接抓到的同一個職缺重複（Immuta 的例子）。日後如果再發現新的聚合器
# 來源也有一樣的問題，加進這個集合就好，不用重寫比對邏輯。
_AGGREGATOR_SOURCES = {"Simplify", "Indeed + Google (JobSpy)"}


def deduplicate(jobs: list[dict]) -> list[dict]:
    """
    先照網址完全去重（跟以前一樣），再多做一層跨來源去重：_AGGREGATOR_SOURCES
    裡的來源常常跟直接的 ATS 來源（Workday/Greenhouse/Lever/...）抓到同一個
    真實職缺，但網址完全不同（聚合器是自己站內的深連結），純網址比對抓不到。

    只針對「聚合器來源版本 vs 非聚合器來源」比對 (公司, 標題)，命中就丟掉
    聚合器那筆，保留來源更完整的那筆（聚合器的 description 通常比較薄，
    直接來源的 JD 全文豐富很多，評分/Fit Grade 都更準）。不去比對「直接
    來源彼此之間」（例如 Workday vs Greenhouse）或「聚合器彼此之間」，因為
    同公司同標題的職缺在不同城市同時開缺很常見，那種是真的不同職缺，硬比對
    (公司, 標題) 會誤刪。
    """
    seen_urls = set()
    direct_source_keys = {
        (_normalize_company(job.get("company", "")), _normalize_title(job.get("title", "")))
        for job in jobs
        if job.get("_source") not in _AGGREGATOR_SOURCES
    }

    unique = []
    for job in jobs:
        url = _strip_tracking_params(_resolve_short_link(job.get("url", "")))
        if not url:
            continue
        dkey = _dedup_key(url, job.get("company", ""), job.get("title", ""))
        if dkey in seen_urls:
            continue
        if job.get("_source") in _AGGREGATOR_SOURCES:
            key = (_normalize_company(job.get("company", "")), _normalize_title(job.get("title", "")))
            if key in direct_source_keys:
                continue
        job["url"] = url  # 寫回去乾淨版網址，後面「是否已存在 Notion」的比對、寫入 Notion 都用這份
        seen_urls.add(dkey)
        unique.append(job)
    return unique


def self_heal_duplicates() -> int:
    """執行結尾自動跑一次：抓出兩個資料庫目前所有非封存頁面，用跟寫入時
    同一套 _dedup_key() 規則分組，每組只留建立時間最早那一筆，其餘自動
    封存（軟刪除，可逆）。

    2026-10 之前重複都是靠使用者發現、再請人跑一次性腳本手動清，每次都要
    重新診斷一遍。這裡把同一套邏輯收進爬蟲本身，每次執行都自動跑，往後
    不管是哪個原因造成的重複（正規化規則本身的邊界案例、網址被 ATS 改版、
    或任何目前還沒遇過的新模式），都會在下一次執行時被這個安全網自動抓到
    並清掉，不用再回來手動跑診斷腳本。只留最早那筆，永遠不會動到真正最舊
    的原始版本。"""
    pages = get_all_pages()

    by_key = {}
    for p in pages:
        url = _strip_tracking_params(_resolve_short_link(p["url"]))
        key = _dedup_key(url, p.get("company", ""), p.get("title", ""))
        if not key:
            continue
        by_key.setdefault(key, []).append(p)

    archived = 0
    for key, members in by_key.items():
        if len(members) < 2:
            continue
        members.sort(key=lambda m: m["created_time"])
        for victim in members[1:]:
            if archive_page(victim["id"]):
                archived += 1
            else:
                print(f"  ⚠️  自動清重複：封存失敗 {victim['id']}")

    return archived


def run():
    print("\n🔍 Job Scraper 啟動\n" + "=" * 50)

    # 0. 自動發現新的 Ashby / Workday / Greenhouse 公司
    discover_slugs_from_workatastartup()

    # 1. 抓所有來源
    print("📡 爬取各來源...")
    all_jobs = []

    sources = [
        ("GitHub 清單", scrape_github_lists),
        ("Greenhouse", scrape_greenhouse),
        ("Ashby", scrape_ashby),
        ("Lever", scrape_lever),
        ("Workday", scrape_workday),
        ("Workable", scrape_workable),
        ("SmartRecruiters", scrape_smartrecruiters),
        ("Oracle Cloud HCM", scrape_oracle_hcm),
        ("RemoteOK", scrape_remoteok),
        ("AI Jobs", scrape_aijobs),
        ("Big Tech", scrape_big_tech),
        ("Big Tech 擴充", scrape_big_tech_extended),
        ("Indeed + Google (JobSpy)", scrape_jobspy),
        ("Simplify", scrape_simplify),
    ]

    for name, scraper in sources:
        try:
            results = scraper()
            print(f"  ✓ {name}: {len(results)} 個原始職缺")
            for job in results:
                job["_source"] = name  # 給 deduplicate() 做跨來源比對用，不是要收錄的職缺欄位
            all_jobs.extend(results)
        except Exception as e:
            print(f"  ✗ {name}: 失敗 ({e})")

    # 2. 去重
    all_jobs = deduplicate(all_jobs)
    print(f"\n📋 去重後共 {len(all_jobs)} 個職缺")

    # 3. 抓 Notion 已存在的職缺
    print("📂 檢查 Notion 已存在職缺...")
    # 現有存進 Notion 的舊資料裡有些是帶著追蹤參數的網址（修這個 bug之前寫
    # 進去的），這裡也要正規化成一樣的乾淨版，不然新抓到的乾淨網址對不到
    # 舊的帶參數網址，還是會被當成新職缺重複寫一次。同樣道理，也要套一次
    # _dedup_key() 做 Workday 別名收斂／Indeed (公司,標題) 收斂（見上面
    # 說明），不然同一個 requisition 今天用 site slug A 寫進 Notion，明天
    # 爬蟲抓到 site slug B 的版本，或是同一個 Indeed 職缺明天被爬到的 jk=
    # 又不一樣，還是會被當成新職缺。用 get_all_pages() 而不是
    # get_existing_urls()，因為 Indeed 這個 key 需要公司／標題，光網址不夠。
    existing_keys = {
        _dedup_key(_strip_tracking_params(p["url"]), p.get("company", ""), p.get("title", ""))
        for p in get_all_pages()
    }
    print(f"  已存在 {len(existing_keys)} 筆")

    # 4. 先評分所有候選
    print("\n🔢 評分中...")
    stats = {
        "written_jobs": 0,
        "written_bigtech": 0,
        "skipped_existing": 0,
        "skipped_low_score": 0,
        "skipped_not_intern": 0,
        "skipped_wrong_cycle": 0,
        "skipped_not_us": 0,
        "skipped_bachelor_only": 0,
        "skipped_phd_required": 0,
        "skipped_no_track_signal": 0,
        "skipped_no_sponsor": 0,
        "skipped_hard_exclude": 0,
        "failed": 0,
    }

    bigtech_jobs = []   # Big Tech 職缺（優先寫入）
    normal_jobs = []    # 一般職缺（按分數排序）

    for job in all_jobs:
        title = job["title"]
        company = job["company"]
        url = job["url"]
        description = job["description"]
        location = job.get("location", "")

        # 跳過已存在
        if _dedup_key(url, company, title) in existing_keys:
            stats["skipped_existing"] += 1
            continue

        # Workday／SmartRecruiters／Oracle HCM 的搜尋 API 都不含 JD 全文
        # （description 永遠是空字串），導致簽證聲明/學歷限定/關鍵字黑名單
        # 這些靠 JD 全文判斷的篩選對這三個來源的職缺從來沒真的生效過（2026-10
        # 實測發現，見 fetch_workday_description() 的說明；SmartRecruiters／
        # Oracle HCM 是同一類問題，另外打 detail endpoint 才抓得到全文）。
        # 這裡先用不需要 JD 全文的三項（標題/週期/地區）篩過一輪，只有這三項
        # 都過了才去額外打一次 request 抓 JD 全文——候選量太大，對每一筆都
        # 抓全文太貴，but 已經被這三項擋掉的職缺本來就不會收錄，不需要全文。
        if not description and is_intern(title, description) and is_allowed_cycle(title, description) \
                and is_us_based(title, description, location, url):
            if job.get("_wd_detail_url"):
                description = fetch_workday_description(job["_wd_detail_url"])
            elif "jobs.smartrecruiters.com" in url:
                description = fetch_smartrecruiters_description(url)
            elif "/hcmUI/CandidateExperience/" in url:
                description = fetch_oracle_hcm_description(url)

        # 評分（location 有的話會拿去檢查是不是美國職缺；url 也會一起檢查，
        # 因為 Workday 多地點職缺常常 location 欄位只顯示「2 Locations」，
        # 抓不到真正地名，但網址本身通常有內嵌地點 slug）
        include, score, track, reason, visa_uncertain = should_include(title, description, location, url)

        if not include:
            if reason == "wrong_cycle":
                stats["skipped_wrong_cycle"] += 1
            elif reason == "not_us":
                stats["skipped_not_us"] += 1
            elif reason == "bachelor_only":
                stats["skipped_bachelor_only"] += 1
            elif reason == "phd_required":
                stats["skipped_phd_required"] += 1
            elif reason == "no_track_signal":
                stats["skipped_no_track_signal"] += 1
            elif reason == "no_sponsor":
                stats["skipped_no_sponsor"] += 1
            elif reason == "hard_exclude":
                stats["skipped_hard_exclude"] += 1
            elif reason == "low_score":
                stats["skipped_low_score"] += 1
            else:
                stats["skipped_not_intern"] += 1
            continue

        # 分流：Big Tech 優先，其他按分數
        if is_big_tech(company):
            bigtech_jobs.append((score, job, track, visa_uncertain))
        else:
            normal_jobs.append((score, job, track, visa_uncertain))

    # 評分前先排序：優先週期（ALLOWED_CYCLES 順序，目前是 summer 2027 >
    # spring 2027 > fall 2027，rolling/沒提到週期的排最後），同週期內再按
    # 關鍵字分數高到低排。這樣如果 Gemini 當天額度有限、評到一半打不動了，
    # 被跳過沒評到分的會是比較不優先的週期/分數較低的職缺，不是隨機卡在
    # 抓取順序裡的普通職缺。免費版每日額度大概只有幾十筆
    # （2026-08 實測約 20~40），這個順序能讓有限的名額優先花在使用者最在意
    # 的週期跟最有機會的候選人身上。
    def _pre_grade_sort_key(item):
        score, job, _track, _visa = item
        return (cycle_rank(job["title"], job["description"]), -score)

    bigtech_jobs.sort(key=_pre_grade_sort_key)
    normal_jobs.sort(key=_pre_grade_sort_key)

    # career-ops 風格的推理式評分（A-E）。先在最終排序之前打完，讓寫入順序
    # 可以照 Fit Grade 排（A 最先），不是只看關鍵字分數——分數高不代表
    # Gemini 推理過後真的適合（例如晶片驗證職缺關鍵字分數可能不低，但
    # Fit Grade 會給 E）。
    print("\n🎯 Fit Grade 評分中（按分數高到低排序，額度有限時優先評分數最高的）...")

    def _with_grade(item):
        score, job, track, visa_uncertain = item
        fit_grade, fit_reason = grade_fit(job["title"], job["company"], job["description"])
        return (score, job, track, visa_uncertain, fit_grade, fit_reason)

    bigtech_jobs = [_with_grade(x) for x in bigtech_jobs]
    normal_jobs = [_with_grade(x) for x in normal_jobs]

    _GRADE_RANK = {"A": 0, "B": 1, "C": 2, "D": 3, "E": 4}

    def _sort_key(item):
        score, job, _track, _visa, fit_grade, _reason = item
        # 沒評到分（額度限制/呼叫失敗）排在所有有評分的後面，避免跟真正拿到
        # E 的職缺混在一起、也避免因為排序不穩定而蓋掉本來該優先寫入的職缺。
        # Fit Grade 還是最優先（適不適合投比週期重要），同 Grade 內再看週期
        # 優先度（summer 2027 優先），最後才是關鍵字分數。
        return (_GRADE_RANK.get(fit_grade, 5), cycle_rank(job["title"], job["description"]), -score)

    bigtech_jobs.sort(key=_sort_key)
    normal_jobs.sort(key=_sort_key)

    # 合併：Big Tech 優先，再接一般職缺
    sorted_jobs = bigtech_jobs + normal_jobs

    print(f"  符合條件: {len(sorted_jobs)} 個")
    print(f"  Big Tech: {len(bigtech_jobs)} 個（優先寫入）")
    print(f"  一般職缺: {len(normal_jobs)} 個（按 Fit Grade → 分數排序）")
    print(f"\n✍️  寫入 Notion（上限 {MAX_JOBS_PER_RUN} 筆）...\n")

    # 5. 寫入
    for score, job, track, visa_uncertain, fit_grade, fit_reason in sorted_jobs:
        total_written = stats["written_jobs"] + stats["written_bigtech"]
        if total_written >= MAX_JOBS_PER_RUN:
            print(f"\n⏹️  已達上限 {MAX_JOBS_PER_RUN} 筆，停止寫入")
            break

        title = job["title"]
        company = job["company"]
        url = job["url"]

        # Possibility 優先用 Fit Grade 換算（推理過，比純關鍵字準），只有沒
        # 評到分（額度限制）才 fallback 回關鍵字+語意分數。「Why it fits」
        # 裡描述的還是關鍵字分數本身，維持跟原本文字（"via keyword matching"）
        # 一致，不要混在一起看不懂它在講哪個數字。
        possibility = GRADE_TO_POSSIBILITY.get(fit_grade, score)

        why = build_why_it_fits(title, company, track, score)
        notes = build_posted_note(job)
        if visa_uncertain:
            visa_note = "❓ JD 提到 sponsor 附近有否定詞，可能不贊助簽證，投之前務必確認"
            notes = f"{visa_note} {notes}".strip() if notes else visa_note

        resume = determine_resume(title, job.get("description", ""), track)

        success = write_job(
            role=f"{title} @ {company}",
            company=company,
            job_url=url,
            track=track,
            possibility=possibility,
            why_it_fits=why,
            notes=notes,
            fit_grade=fit_grade,
            fit_reason=fit_reason,
            resume=resume,
        )

        if success:
            destination = "Big Tech Watchlist" if is_big_tech(company) else "Job Applications"
            tag = "🏢" if is_big_tech(company) else "✅"
            grade_tag = f" [{fit_grade}]" if fit_grade else ""
            print(f"  {tag} [{track}] {possibility}分{grade_tag} | {company} — {title} → {destination}")
            if is_big_tech(company):
                stats["written_bigtech"] += 1
            else:
                stats["written_jobs"] += 1
        else:
            print(f"  ❌ 寫入失敗: {company} — {title}")
            stats["failed"] += 1

    # 6. 摘要
    print("\n" + "=" * 50)
    print("📊 執行結果摘要")
    print(f"  新增職缺 (Job Applications): {stats['written_jobs']}")
    print(f"  新增職缺 (Big Tech Watchlist): {stats['written_bigtech']}")
    print(f"  跳過 (已存在): {stats['skipped_existing']}")
    print(f"  跳過 (非 intern / 標題不符): {stats['skipped_not_intern']}")
    print(f"  跳過 (週期不符): {stats['skipped_wrong_cycle']}")
    print(f"  跳過 (非美國地區): {stats['skipped_not_us']}")
    print(f"  跳過 (限大學部): {stats['skipped_bachelor_only']}")
    print(f"  跳過 (要求PhD): {stats['skipped_phd_required']}")
    print(f"  跳過 (無 SWE/MLE/DSE 訊號): {stats['skipped_no_track_signal']}")
    print(f"  跳過 (明講不贊助簽證): {stats['skipped_no_sponsor']}")
    print(f"  跳過 (硬性排除關鍵字): {stats['skipped_hard_exclude']}")
    print(f"  跳過 (分數不足): {stats['skipped_low_score']}")
    print(f"  寫入失敗: {stats['failed']}")
    print("=" * 50 + "\n")

    # 7. 自動清重複（安全網，見 self_heal_duplicates() 說明）
    print("🧹 自動檢查並清除重複職缺...")
    try:
        healed = self_heal_duplicates()
        print(f"  自動封存 {healed} 筆重複職缺\n")
    except Exception as e:
        print(f"  ⚠️  自動清重複失敗（不影響這次已寫入的職缺）: {e}\n")


if __name__ == "__main__":
    run()