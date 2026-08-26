"""
notion_writer.py — 寫入 Notion Job Applications 或 Big Tech Watchlist
"""

import requests
from datetime import date
from config import NOTION_TOKEN, NOTION_DB_JOBS, NOTION_DB_BIGTECH, BIG_TECH_COMPANIES

HEADERS = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Content-Type": "application/json",
    "Notion-Version": "2022-06-28",
}


def is_big_tech(company: str) -> bool:
    company_lower = company.lower()
    return any(bt in company_lower for bt in BIG_TECH_COMPANIES)


def get_existing_urls() -> set:
    """從 Notion 抓出已存在的 Job URL，避免重複寫入（Job Applications + Big Tech Watchlist 都要完整分頁抓完）"""
    existing = set()

    for db_id in (NOTION_DB_JOBS, NOTION_DB_BIGTECH):
        url = f"https://api.notion.com/v1/databases/{db_id}/query"
        has_more = True
        cursor = None

        while has_more:
            payload = {"page_size": 100}
            if cursor:
                payload["start_cursor"] = cursor
            resp = requests.post(url, headers=HEADERS, json=payload)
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

    resp = requests.post(
        "https://api.notion.com/v1/pages",
        headers=HEADERS,
        json=payload,
    )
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

    resp = requests.post(
        "https://api.notion.com/v1/pages",
        headers=HEADERS,
        json=payload,
    )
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
