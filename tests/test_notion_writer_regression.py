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
