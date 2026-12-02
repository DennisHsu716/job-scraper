"""
notion_writer.py — 寫入 Notion Job Applications 或 Big Tech Watchlist
"""

import time
import requests
from datetime import date
from config import NOTION_TOKEN, NOTION_DB_JOBS, NOTION_DB_BIGTECH, BIG_TECH_COMPANIES

HEADERS = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Content-Type": "application/json",
    "Notion-Version": "2022-06-28",
}

# 2026-10-26 實測：一次執行要寫幾百筆（當天 322 成功 + 56 失敗），迴圈裡完全
# 沒有節流，一口氣打過去很容易撞到 Notion API 的 rate limit（官方建議平均
# 每秒不超過 3 次請求）。write_job() 原本撞到任何非 200 狀態碼就直接回傳
# False、整筆職缺的資料就這樣丟了，不像 scorer.py 呼叫 Gemini 或 CI 的
# git push 那樣有重試機制。這裡補上同樣的作法：429/5xx 這種大概率是暫時性
# 的狀況才重試，其他狀態碼（例如 400 格式錯誤）重試也沒用，直接放棄。
_MAX_RETRIES = 4
_RETRY_BACKOFF_SECONDS = (1, 2, 4, 8)


def _post_with_retry(url: str, payload: dict):
    """POST 到 Notion API，429／5xx 這種暫時性錯誤就重試，其他狀態碼直接
    回傳（重試也沒用）。回傳最後一次的 response。"""
    resp = None
    for attempt in range(_MAX_RETRIES):
        resp = requests.post(url, headers=HEADERS, json=payload)
        if resp.status_code == 200:
            return resp
        if resp.status_code != 429 and resp.status_code < 500:
            return resp
        if attempt < _MAX_RETRIES - 1:
            retry_after = resp.headers.get("Retry-After")
            delay = float(retry_after) if retry_after else _RETRY_BACKOFF_SECONDS[attempt]
            time.sleep(delay)
    return resp


def _patch_with_retry(url: str, payload: dict):
    """跟 _post_with_retry() 同樣的重試邏輯，但給 PATCH（封存頁面用）。"""
    resp = None
    for attempt in range(_MAX_RETRIES):
        resp = requests.patch(url, headers=HEADERS, json=payload)
        if resp.status_code == 200:
            return resp
        if resp.status_code != 429 and resp.status_code < 500:
            return resp
        if attempt < _MAX_RETRIES - 1:
            retry_after = resp.headers.get("Retry-After")
            delay = float(retry_after) if retry_after else _RETRY_BACKOFF_SECONDS[attempt]
            time.sleep(delay)
    return resp


def is_big_tech(company: str) -> bool:
    company_lower = company.lower()
    return any(bt in company_lower for bt in BIG_TECH_COMPANIES)


def get_existing_urls() -> set:
    """從 Notion 抓出已存在的 Job URL，避免重複寫入（Job Applications + Big Tech Watchlist 都要完整分頁抓完）。

    2026-10 實測發現：9000+ 筆資料要分頁抓完需要 90+ 次連續請求，中途只要
    有一次打到 429／5xx 這種暫時性錯誤（舊版沒有重試，直接把錯誤回應當成
    正常回應處理），data.get("results", []) 跟 data.get("has_more", False)
    都會安全地回傳空值／False，整個分頁迴圈就在還沒抓完的情況下提早結束——
    不會噴錯，只是悄悄回傳一份不完整的「已存在網址」集合。後果比寫入階段的
    單筆失敗嚴重得多：當天幾乎每一筆新職缺都會被誤判成「不存在」，全部
    重複寫入一次（實測一天發生 97 筆一字不差的重複）。這裡改成跟 write_job()
    一樣的重試邏輯，而且如果重試完還是失敗，直接噴例外讓整次執行失敗，
    不要把不完整的結果當正常結果用——執行失敗、什麼都沒寫，也好過悄悄
    寫入幾百筆重複資料。"""
    existing = set()

    for db_id in (NOTION_DB_JOBS, NOTION_DB_BIGTECH):
        url = f"https://api.notion.com/v1/databases/{db_id}/query"
        has_more = True
        cursor = None

        while has_more:
            payload = {"page_size": 100}
            if cursor:
                payload["start_cursor"] = cursor
            resp = _post_with_retry(url, payload)
            if resp.status_code != 200:
                raise RuntimeError(
                    f"get_existing_urls() 查詢 {db_id} 失敗（重試後仍是 {resp.status_code}），"
                    f"拒絕用不完整的結果繼續，避免大量重複寫入：{resp.text[:300]}"
                )
            data = resp.json()

            for result in data.get("results", []):
                props = result.get("properties", {})
                job_url_prop = props.get("Job URL", {})
                job_url = job_url_prop.get("url", "")
                if job_url:
                    existing.add(job_url)

            has_more = data.get("has_more", False)
            cursor = data.get("next_cursor")

    return existing


def _parse_role_title(role: str, company: str) -> str:
    """write_job() 把 Role 欄位存成 "{title} @ {company}"，這裡還原回純
    title，給需要拿標題去比對（例如 Indeed 的 (公司,標題) 去重）的地方用。
    還原不出來（格式跟預期不一樣）就回傳整個 role，寧可比對不到也不要猜錯。"""
    suffix = f" @ {company}"
    if company and role.endswith(suffix):
        return role[: -len(suffix)]
    return role


def get_all_pages() -> list[dict]:
    """抓出兩個資料庫目前所有「非封存」頁面的 id／Job URL／建立時間／公司／
    標題，給 scraper.py 的 self_heal_duplicates() 跟 run() 的「是否已存在」
    檢查共用——2026-10 發現使用者得自己手動開一次性腳本才能清重複，這裡把
    同一套邏輯收進爬蟲本身每次執行都自動跑一次，不用再手動要求。跟
    get_existing_urls() 一樣的分頁＋重試＋失敗就噴例外：漏頁會讓自動清重複
    漏掉真正的重複，寧可整次失敗也不要默默漏掉。"""
    pages = []

    for db_id in (NOTION_DB_JOBS, NOTION_DB_BIGTECH):
        url = f"https://api.notion.com/v1/databases/{db_id}/query"
        has_more = True
        cursor = None

        while has_more:
            payload = {"page_size": 100}
            if cursor:
                payload["start_cursor"] = cursor
            resp = _post_with_retry(url, payload)
            if resp.status_code != 200:
                raise RuntimeError(
                    f"get_all_pages() 查詢 {db_id} 失敗（重試後仍是 {resp.status_code}），"
                    f"拒絕用不完整的結果繼續，避免自動清重複誤判：{resp.text[:300]}"
                )
            data = resp.json()

            for result in data.get("results", []):
                if result.get("archived"):
                    continue
                props = result.get("properties", {})
                job_url = props.get("Job URL", {}).get("url", "") or ""
                if not job_url:
                    continue
                company = "".join(t.get("plain_text", "") for t in props.get("Company", {}).get("rich_text", []))
                role = "".join(t.get("plain_text", "") for t in props.get("Role", {}).get("title", []))
                pages.append({
                    "id": result["id"],
                    "url": job_url,
                    "created_time": result.get("created_time", ""),
                    "company": company,
                    "title": _parse_role_title(role, company),
                })

            has_more = data.get("has_more", False)
            cursor = data.get("next_cursor")

    return pages


def archive_page(page_id: str) -> bool:
    """把一筆頁面標成封存（軟刪除，可逆）。回傳 True = 成功。"""
    resp = _patch_with_retry(f"https://api.notion.com/v1/pages/{page_id}", {"archived": True})
    return resp.status_code == 200


def write_job(
    role: str,
    company: str,
    job_url: str,
    track: str,
    possibility: int,
    why_it_fits: str,
    notes: str = "",
    fit_grade: str = "",
    fit_reason: str = "",
    resume: str = "",
) -> bool:
    """
    寫一筆職缺到 Notion
    Big Tech → Big Tech Watchlist
    其他 → Job Applications
    回傳 True = 成功
    """
    today = date.today().isoformat()
    big_tech = is_big_tech(company)
    db_id = NOTION_DB_BIGTECH if big_tech else NOTION_DB_JOBS

    if big_tech:
        # Big Tech Watchlist 欄位
        # 注意：Status 欄位（原本叫 Applied?）故意不給預設值，新職缺留空白，
        # 等 Dennis 自己實際有動作（投了/收到 OA/面試/offer/被拒/覺得不相關）
        # 才手動選 Submitted / OA / Interview / Offer / Rejected / Not relevant，
        # 2026-08 跟 Dennis 確認過採用這個做法（原本的 "Not yet" 選項已經拿掉）
        properties = {
            "Role": {"title": [{"text": {"content": role}}]},
            "Company": {"rich_text": [{"text": {"content": company}}]},
            "Job URL": {"url": job_url},
            "Track": {"select": {"name": track}},
            "Possibility": {"number": possibility},
            "Why it fits": {"rich_text": [{"text": {"content": why_it_fits}}]},
            "Found Date": {"date": {"start": today}},
        }
    else:
        # Job Applications 欄位
        properties = {
            "Role": {"title": [{"text": {"content": role}}]},
            "Company": {"rich_text": [{"text": {"content": company}}]},
            "Job URL": {"url": job_url},
            "Track": {"select": {"name": track}},
            "Possibility": {"number": possibility},
            "Why it fits": {"rich_text": [{"text": {"content": why_it_fits}}]},
            "Status": {"select": {"name": "Ready to Submit"}},
            "Applied Date": {"date": {"start": today}},
        }

    if notes:
        properties["Notes"] = {"rich_text": [{"text": {"content": notes}}]}

    # 爬蟲用 scorer.determine_resume() 猜的預設履歷版本（AI/SWE/Robotic），
    # 只是個起點，Dennis 自己在 Notion 上可以隨時改掉，猜錯不是不可逆的事。
    if resume:
        properties["Resume"] = {"select": {"name": resume}}

    # career-ops 風格的推理式 CV 契合度評分（見 scorer.grade_fit()），A-E 等第，
    # 只在有評到分（grade_fit 沒失敗）時才寫，失敗就留空白，不寫錯誤值進去
    if fit_grade:
        properties["Fit Grade"] = {"select": {"name": fit_grade}}
        if fit_reason:
            properties["Notes"] = {
                "rich_text": [{"text": {"content": f"🎯 {fit_reason} {notes}".strip()}}]
            }

    payload = {
        "parent": {"database_id": db_id},
        "properties": properties,
    }

    resp = _post_with_retry("https://api.notion.com/v1/pages", payload)
    return resp.status_code == 200


def log_applied_job(
    role: str,
    company: str,
    job_url: str,
    track: str = "SWE",
    notes: str = "",
) -> bool:
    """
    記錄一筆「你自己在外面申請」的職缺（不是爬蟲抓到的），直接寫進 Job Applications。
    Status 直接設成 Applied、Current Status 設成 Submitted、Applied Date 填今天。
    這筆的 Job URL 之後也會被 get_existing_urls() 抓到，
    所以爬蟲不會再重複把同一個職缺當成新職缺寫進去。
    回傳 True = 成功
    """
    today = date.today().isoformat()
    properties = {
        "Role": {"title": [{"text": {"content": role}}]},
        "Company": {"rich_text": [{"text": {"content": company}}]},
        "Job URL": {"url": job_url},
        "Track": {"select": {"name": track}},
        "Status": {"select": {"name": "Applied"}},
        "Current Status": {"select": {"name": "Submitted"}},
        "Applied Date": {"date": {"start": today}},
    }
    if notes:
        properties["Notes"] = {"rich_text": [{"text": {"content": notes}}]}

    payload = {
        "parent": {"database_id": NOTION_DB_JOBS},
        "properties": properties,
    }

    resp = _post_with_retry("https://api.notion.com/v1/pages", payload)
    return resp.status_code == 200


def build_why_it_fits(title: str, company: str, track: str, score: int) -> str:
    return (
        f"Auto-scored {score}/100 via keyword matching. "
        f"Track: {track}. "
        f"Role: {title} at {company}. "
        f"Verify sponsorship and eligibility before applying."
    )


def build_posted_note(job: dict) -> str:
    """
    根據職缺的發布天數資訊，組出提示文字放進 Notes 欄位。
    不排除職缺，只是標註「已發布 N 天」讓使用者自己判斷要不要投。
    30 天以上才特別標註（加驚嘆號提醒），30 天以內就不寫，避免每筆都塞一樣的文字。
    """
    days = job.get("posted_days_ago")
    if isinstance(days, int):
        if days >= 30:
            return f"⚠️ 已發布 {days} 天，可能已經收得差不多了，投之前確認一下還開放"
        return ""

    posted_text = (job.get("posted_text") or "").strip()
    if not posted_text:
        return ""
    t = posted_text.lower()
    if "30+" in t or "60+" in t or "90+" in t or "+" in t:
        return f"⚠️ Workday 標示：{posted_text}"
    return ""
