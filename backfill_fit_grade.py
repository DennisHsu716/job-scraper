"""
backfill_fit_grade.py — 一次性維護腳本

補救 Gemini 額度用完 / 中途壞掉時漏掉的 Fit Grade（scorer.py 的
retry/backoff 邏輯已經修好，這支是回頭幫「已經寫進 Notion 的舊資料」補分）。

同時處理：把新加進 exclude_domains 的晶片/硬體驗證職缺（is_intern() 現在
會擋掉的）從 Notion 移除（archived），這些是使用者明確說不要的職缺。

Notion 沒有存職缺全文（description），只能用 title + company 讓 grade_fit()
用比較保守的方式判斷（grade_fit 本來就支援這種「只有標題」的情況）。

2026-08-31：Notion 裡缺 Fit Grade 的總共有 3280 筆（含 Fit Grade 這個欄位
還沒存在之前的所有舊資料），遠超過單日額度，使用者決定先只補當天新增的，
所以這裡加上日期篩選（Job Applications 用 Applied Date、Big Tech Watchlist
用 Found Date），預設抓今天。

用法：python3 backfill_fit_grade.py [YYYY-MM-DD]（不帶參數預設今天）
"""

import sys
import time
from datetime import date

import requests

from config import NOTION_TOKEN, NOTION_DB_JOBS, NOTION_DB_BIGTECH
from scorer import grade_fit, is_intern

HEADERS = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Content-Type": "application/json",
    "Notion-Version": "2022-06-28",
}


def _query_missing_grade(db_id: str, date_property: str, date_value: str) -> list[dict]:
    pages = []
    cursor = None
    while True:
        payload = {
            "page_size": 100,
            "filter": {
                "and": [
                    {"property": "Fit Grade", "select": {"is_empty": True}},
                    {"property": date_property, "date": {"equals": date_value}},
                ]
            },
        }
        if cursor:
            payload["start_cursor"] = cursor
        resp = requests.post(
            f"https://api.notion.com/v1/databases/{db_id}/query",
            headers=HEADERS,
            json=payload,
        )
        data = resp.json()
        pages.extend(data.get("results", []))
        if not data.get("has_more"):
            break
        cursor = data.get("next_cursor")
    return pages


def _extract(page: dict) -> tuple[str, str, str, str]:
    """回傳 (title, company, existing_notes, role_full_text)"""
    props = page.get("properties", {})
    role_title = props.get("Role", {}).get("title", [])
    role_text = role_title[0]["plain_text"] if role_title else ""
    company_rt = props.get("Company", {}).get("rich_text", [])
    company = company_rt[0]["plain_text"] if company_rt else ""
    notes_rt = props.get("Notes", {}).get("rich_text", [])
    notes = notes_rt[0]["plain_text"] if notes_rt else ""
    # Role 存的格式是 "title @ company"
    title = role_text.rsplit(f"@ {company}", 1)[0].strip() if company else role_text
    return title, company, notes, role_text


def _archive(page_id: str) -> bool:
    resp = requests.patch(
        f"https://api.notion.com/v1/pages/{page_id}",
        headers=HEADERS,
        json={"archived": True},
    )
    return resp.status_code == 200


def _update_grade(page_id: str, grade: str, reason: str, existing_notes: str) -> bool:
    new_notes = f"🎯 {reason} {existing_notes}".strip() if reason else existing_notes
    properties = {"Fit Grade": {"select": {"name": grade}}}
    if new_notes:
        properties["Notes"] = {"rich_text": [{"text": {"content": new_notes[:2000]}}]}
    resp = requests.patch(
        f"https://api.notion.com/v1/pages/{page_id}",
        headers=HEADERS,
        json={"properties": properties},
    )
    return resp.status_code == 200


def run():
    target_date = sys.argv[1] if len(sys.argv) > 1 else date.today().isoformat()
    print(f"📅 只補 {target_date} 這天新增的職缺")
    stats = {"graded": 0, "archived_verification": 0, "no_grade": 0, "failed": 0}

    # Job Applications 用 Applied Date、Big Tech Watchlist 用 Found Date
    # （notion_writer.write_job() 寫入時就是分別用這兩個日期欄位）
    dbs = [
        ("Job Applications", NOTION_DB_JOBS, "Applied Date"),
        ("Big Tech Watchlist", NOTION_DB_BIGTECH, "Found Date"),
    ]
    for db_name, db_id, date_property in dbs:
        pages = _query_missing_grade(db_id, date_property, target_date)
        print(f"\n📂 {db_name}：{len(pages)} 筆缺 Fit Grade（{target_date}）")

        for page in pages:
            page_id = page["id"]
            title, company, notes, role_text = _extract(page)
            if not title:
                stats["failed"] += 1
                continue

            if not is_intern(title):
                # 現在的 is_intern() 會擋掉（新加的晶片驗證等排除詞），使用者
                # 明確說不要這類職缺，直接從 Notion 移除
                if _archive(page_id):
                    stats["archived_verification"] += 1
                    print(f"  🗑️  移除（不符合新排除規則）: {role_text}")
                else:
                    stats["failed"] += 1
                continue

            grade, reason = grade_fit(title, company, "")
            if grade:
                if _update_grade(page_id, grade, reason, notes):
                    stats["graded"] += 1
                    print(f"  ✅ [{grade}] {role_text} — {reason}")
                else:
                    stats["failed"] += 1
            else:
                stats["no_grade"] += 1
                print(f"  ⚠️  沒評到分（額度限制），先跳過: {role_text}")

            time.sleep(0.3)  # 避免瞬間炸開每分鐘請求數限制

    print("\n" + "=" * 50)
    print("📊 補分結果")
    print(f"  補上 Fit Grade: {stats['graded']}")
    print(f"  移除（晶片驗證類）: {stats['archived_verification']}")
    print(f"  仍未評到分（額度限制，可再跑一次這支腳本補）: {stats['no_grade']}")
    print(f"  失敗: {stats['failed']}")
    print("=" * 50)


if __name__ == "__main__":
    run()
