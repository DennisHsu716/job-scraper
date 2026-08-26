"""
check_links.py — 稽核 config.py 裡所有外部連結/API 的健康狀況
用法: python3 check_links.py

會檢查（平行加速 + 逾時保護，跑起來大概 1-3 分鐘）：
  1. GitHub 清單 (GITHUB_LISTS)
  2. Simplify API
  3. Greenhouse 公司清單
  4. Lever 公司清單
  5. Ashby 公司清單
  6. Workable 公司清單
  7. Workday（讀本地 workday_cache.json，因為 Workday 那段本來就有自動摸索
     + 快取機制，不像其他平台需要手動打 API 檢查）

只會印出「有問題」的項目 + 最後統計摘要，不會洗版印出全部正常的項目。
"""

import concurrent.futures
import json
import os
import time
import requests

from config import (
    GITHUB_LISTS, SIMPLIFY_SEARCH_URL, SIMPLIFY_TYPESENSE_KEY, ALLOWED_CYCLES,
    GREENHOUSE_COMPANIES, LEVER_COMPANIES, ASHBY_COMPANIES, WORKABLE_COMPANIES,
)

HEADERS_BROWSER = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}

TIMEOUT = 10


def check_github_lists():
    print("\n=== GitHub 清單 ===")
    bad = []
    for url in GITHUB_LISTS:
        try:
            resp = requests.get(url, timeout=TIMEOUT)
            if resp.status_code != 200 or len(resp.text) < 200:
                bad.append((url, resp.status_code, len(resp.text)))
        except Exception as e:
            bad.append((url, "EXCEPTION", str(e)))
    if bad:
        for url, status, info in bad:
            print(f"  ❌ {url}  status={status}  info={info}")
    else:
        print(f"  ✅ 全部 {len(GITHUB_LISTS)} 個正常")
    return bad


def check_simplify():
    print("\n=== Simplify API (Typesense) ===")
    try:
        seasons = ",".join(f"`{cycle.title()}`" for cycle in ALLOWED_CYCLES)
        filter_by = f"(countries:=[`United States`] && seasons:[{seasons}] && type:[`Internship`])"
        params = {
            "use_cache": "true",
            "query_by": "title,company_name,functions,locations",
            "per_page": 10,
            "sort_by": "promoted_rank:desc,_text_match:desc,shuffle_key:asc",
            "q": "*",
            "filter_by": filter_by,
            "page": 1,
            "group_by": "company_id",
            "group_limit": 5,
            "x-typesense-api-key": SIMPLIFY_TYPESENSE_KEY,
        }
        resp = requests.get(SIMPLIFY_SEARCH_URL, params=params, timeout=TIMEOUT, headers=HEADERS_BROWSER)
        print(f"  status: {resp.status_code}, content length: {len(resp.text)}")
        if resp.status_code == 200:
            try:
                data = resp.json()
                found_docs = data.get("found_docs", 0)
                groups = data.get("grouped_hits", [])
                total_hits = sum(len(g.get("hits", [])) for g in groups)
                print(f"  ✅ 正常，符合條件共 {found_docs} 筆職缺，本次抓到 {total_hits} 筆")
            except Exception:
                print(f"  ⚠️  status 200 但不是有效 JSON，前 300 字: {resp.text[:300]!r}")
        else:
            print(f"  ❌ 異常(可能是 Typesense 金鑰過期或改版了，需要重新用瀏覽器開發者工具抓一次)，前 300 字: {resp.text[:300]!r}")
    except Exception as e:
        print(f"  ❌ EXCEPTION: {e}")


def _run_checks(label, items, check_fn, max_workers=10):
    bad = []
    print(f"\n=== {label}（共 {len(items)} 家）===")
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
        for result in ex.map(check_fn, items.items()):
            if result:
                bad.append(result)
    if bad:
        for slug, name, info in bad:
            print(f"  ❌ {name} ({slug})  {info}")
    else:
        print(f"  ✅ 全部正常")
    return bad


def _check_greenhouse(item):
    slug, name = item
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    try:
        resp = requests.get(url, timeout=TIMEOUT, headers=HEADERS_BROWSER)
        if resp.status_code != 200:
            return (slug, name, f"status={resp.status_code}")
    except Exception as e:
        return (slug, name, f"EXCEPTION: {e}")
    return None


def _check_lever(item):
    slug, name = item
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    try:
        resp = requests.get(url, timeout=TIMEOUT, headers=HEADERS_BROWSER)
        if resp.status_code != 200:
            return (slug, name, f"status={resp.status_code}")
    except Exception as e:
        return (slug, name, f"EXCEPTION: {e}")
    return None


_ASHBY_URL = "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobBoardWithTeams"
_ASHBY_QUERY = """
    query ApiJobBoardWithTeams($organizationHostedJobsPageName: String!) {
        jobBoard: jobBoardWithTeams(
            organizationHostedJobsPageName: $organizationHostedJobsPageName
        ) {
            jobPostings { id }
        }
    }
"""


def _check_ashby(item):
    slug, name = item
    payload = {
        "operationName": "ApiJobBoardWithTeams",
        "variables": {"organizationHostedJobsPageName": slug},
        "query": _ASHBY_QUERY,
    }
    # 429 代表被限速，不代表 slug 錯誤 —— 遇到就等一下重試，最多 3 次，
    # 避免平行打太快把「真的有效」的公司誤判成失效
    for attempt in range(3):
        try:
            resp = requests.post(_ASHBY_URL, json=payload, timeout=TIMEOUT, headers=HEADERS_BROWSER)
            if resp.status_code == 429:
                time.sleep(2 * (attempt + 1))
                continue
            if resp.status_code != 200:
                return (slug, name, f"status={resp.status_code}")
            data = resp.json()
            job_board = data.get("data", {}).get("jobBoard")
            if job_board is None:
                return (slug, name, "jobBoard is null（slug 錯誤或公司沒用 Ashby）")
            return None
        except Exception as e:
            return (slug, name, f"EXCEPTION: {e}")
    return (slug, name, "status=429（重試 3 次後仍被限速，無法判斷 slug 是否正確）")


def _check_workable(item):
    slug, name = item
    url = f"https://apply.workable.com/api/v1/widget/accounts/{slug}"
    try:
        resp = requests.get(url, timeout=TIMEOUT, headers=HEADERS_BROWSER)
        if resp.status_code != 200:
            return (slug, name, f"status={resp.status_code}")
    except Exception as e:
        return (slug, name, f"EXCEPTION: {e}")
    return None


def check_workday_cache():
    print("\n=== Workday（讀取本地快取 workday_cache.json）===")
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workday_cache.json")
    if not os.path.exists(path):
        print("  ⚠️  還沒有快取檔案，代表 scrape_workday() 還沒跑過。"
              "先執行一次 python3 scraper.py，跑完再重跑這支腳本就能看到 Workday 的稽核結果"
              "（Workday 那段本來就有自動摸索 + 快取機制，不像其他平台需要手動檢查 API）。")
        return
    with open(path, "r", encoding="utf-8") as f:
        cache = json.load(f)
    failed = {k: v for k, v in cache.items() if v.get("failed_at")}
    ok = {k: v for k, v in cache.items() if v.get("version")}
    print(f"  已知有效: {len(ok)} 家 / 已知失敗(找不到有效組合): {len(failed)} 家 / 快取裡總共 {len(cache)} 家")
    if failed:
        print("  失敗清單:")
        for subdomain in failed:
            print(f"    ❌ {subdomain}")


if __name__ == "__main__":
    totals = {
        "GitHub 清單": len(GITHUB_LISTS),
        "Greenhouse": len(GREENHOUSE_COMPANIES),
        "Lever": len(LEVER_COMPANIES),
        "Ashby": len(ASHBY_COMPANIES),
        "Workable": len(WORKABLE_COMPANIES),
    }
    results = {}
    results["GitHub 清單"] = check_github_lists()
    check_simplify()
    results["Greenhouse"] = _run_checks("Greenhouse", GREENHOUSE_COMPANIES, _check_greenhouse)
    results["Lever"] = _run_checks("Lever", LEVER_COMPANIES, _check_lever)
    results["Ashby"] = _run_checks("Ashby", ASHBY_COMPANIES, _check_ashby, max_workers=4)
    results["Workable"] = _run_checks("Workable", WORKABLE_COMPANIES, _check_workable)
    check_workday_cache()

    print("\n" + "=" * 50)
    print("📊 稽核摘要")
    for platform, bad in results.items():
        print(f"  {platform}: {len(bad)} 個異常 / 總共 {totals[platform]} 家")
    print("=" * 50)

    # 把壞掉的 slug 存成 JSON，方便之後寫程式自動從 config.py 裡砍掉，
    # 不用靠人工從終端機輸出裡謄寫（謄寫 200+ 筆很容易打錯字）
    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "link_check_results.json")
    dump = {
        platform: [{"slug": slug, "name": name, "info": info} for slug, name, info in bad]
        for platform, bad in results.items()
        if platform != "GitHub 清單"
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(dump, f, indent=2, ensure_ascii=False)
    print(f"\n詳細結果已存到 {out_path}（給下一步自動清理用）")
