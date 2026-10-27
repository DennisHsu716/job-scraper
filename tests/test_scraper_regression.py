"""
Tier 1 迴歸測試 — scraper.py

跟 test_scorer_regression.py 一樣的用意：每一條案例對應一次真實事故，
確保修過的去重 bug 不會被之後的改動悄悄改回去。
"""

import scraper


# ─── Workday 同一個職缺被掛在不同 career site 別名底下 ─────────────────────
# 2026-10：Visa/Cohesity/HPE/KLA/Zillow 的同一個 requisition 被公司自己
# 重複掛在不同 site slug（"Visa" vs "Visa_Early_Careers"）、不同 locale
# 前綴（有無 "/en-US/"）底下，網址字面完全不同，純網址比對抓不到，造成
# Notion 裡出現大量「同公司同標題」的重複筆數。改成用
# (subdomain, 去掉結尾 repost 版本號的 reqid) 當去重 key。

def test_workday_same_requisition_different_site_alias_is_duplicate():
    a = (
        "https://visa.wd5.myworkdayjobs.com/Visa_Early_Careers/job/US---Austin-TX/"
        "Software-Engineer--Intern---2027-Austin--TX_REF089918W"
    )
    b = (
        "https://visa.wd5.myworkdayjobs.com/Visa/job/US---Austin-TX/"
        "Software-Engineer--Intern---2027-Austin--TX_REF089918W-1"
    )
    assert scraper._dedup_key(a) == scraper._dedup_key(b)


def test_workday_reqid_with_internal_hyphen_not_mistaken_for_repost_suffix():
    """reqid 本身可能就含有連字號（例如 "R-181783"），不能把整段
    「-數字」都當成 repost 版本號砍掉，否則不同城市的真實職缺
    （reqid 完全不同）會被誤判成同一筆。"""
    a = (
        "https://republic.wd5.myworkdayjobs.com/en-US/republic/job/Rahway-NJ-USA/"
        "MBA-Intern_R-181783"
    )
    b = (
        "https://republic.wd5.myworkdayjobs.com/en-US/republic/job/Delano-MN-USA/"
        "MBA-Intern_R-181778"
    )
    assert scraper._dedup_key(a) != scraper._dedup_key(b)


# ─── go.vansh.nyc 短網址的目的地對 HEAD request 回 403 ─────────────────────
# 2026-10：短網址解析原本要求目的地 status_code < 400 才採用解開的網址，
# 但某些目的地（例如 Old Mission 的 Greenhouse 自訂網域）的反爬蟲機制對
# HEAD request 一律回 403，即使 redirect chain 本身已經正確走完。改成只要
# redirect 真的發生過（resp.url 跟原網址不同）就採用，不管目的地狀態碼。

def test_short_link_resolved_even_when_destination_blocks_head_request(monkeypatch):
    class FakeResp:
        status_code = 403
        url = "https://www.oldmissioncapital.com/careers/?gh_jid=7796180003"

    monkeypatch.setattr(scraper.requests, "head", lambda *a, **kw: FakeResp())
    resolved = scraper._resolve_short_link("https://go.vansh.nyc/4C?s=y")
    assert resolved == "https://www.oldmissioncapital.com/careers/?gh_jid=7796180003"
