"""
Tier 1 迴歸測試 — notion_writer.py

跟其他兩份迴歸測試一樣的用意：每一條案例對應一次真實事故。
"""

from unittest.mock import MagicMock, patch

import notion_writer


# ─── get_existing_urls() 分頁中途打到暫時性錯誤，悄悄回傳不完整結果 ────────
# 2026-10：9000+ 筆資料要分頁抓完需要 90+ 次連續請求，原本完全沒有重試，
# 中途只要打到一次 429／5xx，data.get("results", [])／data.get("has_more")
# 都會安全地回傳空值，分頁迴圈就在還沒抓完的情況下提早結束，不會噴錯。
# 後果是當天幾乎每一筆新職缺都被誤判成「不存在」，整批重複寫入一次
# （實測一天發生 97 筆一字不差的重複）。改成：暫時性錯誤先重試，重試完
# 還是失敗就直接噴例外，不用不完整的結果繼續跑。

def test_get_existing_urls_retries_transient_error_mid_pagination():
    page1 = MagicMock(status_code=200)
    page1.json.return_value = {
        "results": [{"properties": {"Job URL": {"url": "https://a.com/1"}}}],
        "has_more": True,
        "next_cursor": "c1",
    }
    rate_limited = MagicMock(status_code=429, headers={})
    page2 = MagicMock(status_code=200)
    page2.json.return_value = {
        "results": [{"properties": {"Job URL": {"url": "https://a.com/2"}}}],
        "has_more": False,
        "next_cursor": None,
    }
    empty_db = MagicMock(status_code=200)
    empty_db.json.return_value = {"results": [], "has_more": False, "next_cursor": None}

    with patch.object(notion_writer.time, "sleep"), patch.object(
        notion_writer.requests, "post", side_effect=[page1, rate_limited, page2, empty_db]
    ):
        urls = notion_writer.get_existing_urls()

    assert urls == {"https://a.com/1", "https://a.com/2"}


def test_get_existing_urls_raises_instead_of_returning_partial_result():
    always_fails = MagicMock(status_code=500, headers={}, text="server error")

    with patch.object(notion_writer.time, "sleep"), patch.object(
        notion_writer.requests, "post", return_value=always_fails
    ):
        try:
            notion_writer.get_existing_urls()
            assert False, "應該要噴例外，不能悄悄回傳不完整的結果"
        except RuntimeError:
            pass


# ─── get_all_pages() 給 self_heal_duplicates() 用，要跟 get_existing_urls()
# 一樣可靠：漏頁會讓自動清重複漏掉真正的重複，寧可整次失敗也不要悄悄漏掉 ──

def test_get_all_pages_skips_archived_and_parses_company_title():
    page1 = MagicMock(status_code=200)
    page1.json.return_value = {
        "results": [
            {
                "id": "page-a",
                "archived": False,
                "created_time": "2026-10-26T00:00:00.000Z",
                "properties": {
                    "Job URL": {"url": "https://a.com/1"},
                    "Company": {"rich_text": [{"plain_text": "Aurora Innovation"}]},
                    "Role": {"title": [{"plain_text": "ML Research Intern @ Aurora Innovation"}]},
                },
            },
            {
                "id": "page-b",
                "archived": True,
                "created_time": "2026-10-27T00:00:00.000Z",
                "properties": {"Job URL": {"url": "https://a.com/2"}},
            },
        ],
        "has_more": False,
        "next_cursor": None,
    }
    empty_db = MagicMock(status_code=200)
    empty_db.json.return_value = {"results": [], "has_more": False, "next_cursor": None}

    with patch.object(notion_writer.time, "sleep"), patch.object(
        notion_writer.requests, "post", side_effect=[page1, empty_db]
    ):
        pages = notion_writer.get_all_pages()

    assert pages == [{
        "id": "page-a",
        "url": "https://a.com/1",
        "created_time": "2026-10-26T00:00:00.000Z",
        "company": "Aurora Innovation",
        "title": "ML Research Intern",
    }]


def test_parse_role_title_strips_company_suffix():
    assert notion_writer._parse_role_title("ML Research Intern @ Aurora Innovation", "Aurora Innovation") == \
        "ML Research Intern"


def test_parse_role_title_falls_back_to_whole_role_on_mismatch():
    assert notion_writer._parse_role_title("ML Research Intern", "Aurora Innovation") == "ML Research Intern"


def test_get_all_pages_raises_instead_of_returning_partial_result():
    always_fails = MagicMock(status_code=500, headers={}, text="server error")

    with patch.object(notion_writer.time, "sleep"), patch.object(
        notion_writer.requests, "post", return_value=always_fails
    ):
        try:
            notion_writer.get_all_pages()
            assert False, "應該要噴例外，不能悄悄回傳不完整的結果"
        except RuntimeError:
            pass


def test_archive_page_retries_transient_error():
    rate_limited = MagicMock(status_code=429, headers={})
    ok = MagicMock(status_code=200)

    with patch.object(notion_writer.time, "sleep"), patch.object(
        notion_writer.requests, "patch", side_effect=[rate_limited, ok]
    ):
        assert notion_writer.archive_page("page-a") is True
