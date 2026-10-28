"""
Tier 1 迴歸測試 — scraper.py

跟 test_scorer_regression.py 一樣的用意：每一條案例對應一次真實事故，
確保修過的去重 bug 不會被之後的改動悄悄改回去。
"""

from unittest.mock import MagicMock, patch

import scraper
import scrapers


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


# ─── SmartRecruiters／Oracle HCM 搜尋 API 不含 JD 全文 ─────────────────────
# 2026-10：跟 Workday 同一種問題（見 scrapers.fetch_workday_description()）。
# scrape_smartrecruiters()／scrape_oracle_hcm() 的搜尋 API 回應裡 description
# 永遠是空字串，導致簽證聲明/學歷限定/關鍵字黑名單這些篩選對這兩個來源的
# 職缺從來沒真的生效過。加了對應的 detail-fetch 函式，從職缺網址本身就能
# 解析出打 detail endpoint 需要的參數，不用額外存欄位。

def test_fetch_smartrecruiters_description_parses_url_and_joins_sections():
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "jobAd": {
            "sections": {
                "jobDescription": {"text": "<p>Build things.</p>"},
                "qualifications": {"text": "<p>CS degree.</p>"},
            }
        }
    }
    with patch.object(scrapers.requests, "get", return_value=fake_resp) as mock_get:
        desc = scrapers.fetch_smartrecruiters_description(
            "https://jobs.smartrecruiters.com/ServiceNow/744000158124415"
        )
    assert "Build things." in desc
    assert "CS degree." in desc
    called_url = mock_get.call_args[0][0]
    assert called_url == "https://api.smartrecruiters.com/v1/companies/ServiceNow/postings/744000158124415"


def test_fetch_oracle_hcm_description_parses_url_and_joins_fields():
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "items": [{
            "ExternalDescriptionStr": "Change the world.",
            "ExternalQualificationsStr": "Bachelor's degree required.",
        }]
    }
    with patch.object(scrapers.requests, "get", return_value=fake_resp) as mock_get:
        desc = scrapers.fetch_oracle_hcm_description(
            "https://edbz.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/25018736"
        )
    assert "Change the world." in desc
    assert "Bachelor's degree required." in desc
    called_url = mock_get.call_args[0][0]
    assert "edbz.fa.us2.oraclecloud.com" in called_url
    assert "Id=25018736" in called_url
    assert "siteNumber=CX" in called_url


# ─── self_heal_duplicates() — 2026-10：重複每次都要使用者發現、請人手動跑
# 一次性腳本才能清，這裡收進爬蟲本身每次執行自動跑一次，不用再手動要求 ──

def test_self_heal_duplicates_keeps_earliest_and_archives_rest():
    pages = [
        {"id": "newest", "url": "https://a.com/job/1", "created_time": "2026-10-28T00:00:00.000Z"},
        {"id": "oldest", "url": "https://a.com/job/1", "created_time": "2026-10-26T00:00:00.000Z"},
        {"id": "middle", "url": "https://a.com/job/1", "created_time": "2026-10-27T00:00:00.000Z"},
        {"id": "unrelated", "url": "https://a.com/job/2", "created_time": "2026-10-28T00:00:00.000Z"},
    ]
    archived_ids = []
    with patch.object(scraper, "get_all_pages", return_value=pages), patch.object(
        scraper, "archive_page", side_effect=lambda pid: archived_ids.append(pid) or True
    ):
        healed = scraper.self_heal_duplicates()

    assert healed == 2
    assert set(archived_ids) == {"newest", "middle"}


def test_self_heal_duplicates_resolves_workday_aliases_before_grouping():
    pages = [
        {
            "id": "alias",
            "url": "https://acme.wd1.myworkdayjobs.com/en-US/Acme/job/Remote/Engineer_R-1234",
            "created_time": "2026-10-28T00:00:00.000Z",
        },
        {
            "id": "original",
            "url": "https://acme.wd1.myworkdayjobs.com/acme_careers/job/Remote/Engineer_R-1234-1",
            "created_time": "2026-10-25T00:00:00.000Z",
        },
    ]
    archived_ids = []
    with patch.object(scraper, "get_all_pages", return_value=pages), patch.object(
        scraper, "archive_page", side_effect=lambda pid: archived_ids.append(pid) or True
    ):
        healed = scraper.self_heal_duplicates()

    assert healed == 1
    assert archived_ids == ["alias"]
