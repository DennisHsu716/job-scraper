"""
scorer.py — 關鍵字評分 + track 判斷 + semantic scoring
"""

import hashlib
import json
import math
import os
import re
import time
import requests

from config import (
    CV_SKILLS, HARD_EXCLUDE, MIN_SCORE, TRACK_KEYWORDS, RESUME_ROBOTIC_KEYWORDS, ALLOWED_CYCLES, INTERN_KEYWORDS,
    GEMINI_API_KEYS, GEMINI_EMBEDDING_URL, GEMINI_EMBEDDING_MODEL,
    GEMINI_GENERATIVE_URL,
    SEMANTIC_WEIGHT, DENNIS_PROFILE_TEXT, DENNIS_RESUME_TEXT,
    VISA_NEGATION_WORDS, VISA_PROXIMITY_WINDOW, EXPLICIT_NO_SPONSOR_PHRASES,
    DEGREE_UNDERGRAD_ONLY_PHRASES, DEGREE_REQUIREMENT_WORDS,
    DEGREE_PROXIMITY_WINDOW, DEGREE_GRAD_LEVEL_SIGNALS, DEGREE_MS_ACCEPTABLE_SIGNALS,
)

# ─── Semantic scoring（Gemini embedding）──────────────────────────────────────
_PROFILE_EMBEDDING_CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "profile_embedding_cache.json")

# 如果這次執行 API 掛了（全部 key 都失敗、網路問題...），就整次直接停用語意評分，
# 不要每一筆職缺都重試一次浪費時間，直接 fallback 回純關鍵字分數
_semantic_disabled = False
_profile_embedding_vec = None  # 這次執行內的記憶體快取，避免重複讀檔


_RETRY_DELAY_RE = re.compile(r"retry in ([\d.]+)s", re.IGNORECASE)
_MAX_BACKOFF_ROUNDS = 2  # 第一輪失敗後，最多再重試這麼多輪（都是每把 key 都試過一遍才算一輪）
_MAX_BACKOFF_SECONDS = 15  # 單次等待上限，避免免費版建議的秒數異常長時整個卡住

# 這次執行「總共」願意為了重試燒多少秒在 sleep 上——這是真正的安全閥。
# 2026-08 第一次加重試時只設了單次上限，沒設總量上限，結果用真實 JD 全文
# 打分（prompt 很大，容易撞到免費版的 tokens-per-minute 上限，不是單純的
# request 數上限）時，幾百筆職缺每一筆都要付出重試等待的代價，疊加起來
# 讓評分階段直接快逼近 GitHub Actions 120 分鐘的 timeout。有這個總量上限，
# 一旦燒完額度，後面的呼叫會直接跳過等待、快速判定失敗，不會再拖時間，
# 犧牲的是「這次執行剩下的職缺沒有語意分數/Fit Grade」，不是整個 run 卡死。
_SEMANTIC_BACKOFF_BUDGET_SECONDS = 60.0
_GRADING_BACKOFF_BUDGET_SECONDS = 60.0
_semantic_backoff_remaining = [_SEMANTIC_BACKOFF_BUDGET_SECONDS]
_grading_backoff_remaining = [_GRADING_BACKOFF_BUDGET_SECONDS]


_last_call_at: dict = {}
_key_rotation: dict = {}
_MIN_CALL_INTERVAL_SECONDS = 1.5  # 主動節流：兩把 key 輪流用，抓合計約 40 次/分鐘的保守節奏


def _post_gemini_with_fallback(url: str, payload: dict, timeout: float, backoff_budget: list = None):
    """
    依序嘗試 GEMINI_API_KEYS 裡的每一把 key（config.py 裡設定，目前是
    GEMINI_API_KEY + GEMINI_API_KEY_2，兩個不同 Google 帳號申請的，額度
    互相獨立）。400 是請求本身有問題，換哪把 key 都一樣會壞，直接回傳、
    不用浪費其他 key 的額度重試。

    429/5xx 這兩種其實常常只是「免費版每分鐘請求數/token 數」這種短暫流量
    限制（Gemini 錯誤訊息會附上 "Please retry in 31s" 這種秒數），不是額度
    真的整天用完了——如果兩把 key 剛好同時撞到這種暫時性限制，等個幾秒重試
    就會好，不該直接判定「整個服務掛了」。2026-08 實測過，一次執行大量寫入
    時因為誤判把 fit grading 整次直接停用，導致 553 筆裡只有 23 筆真的評到
    分；後來加了重試又因為沒設總量上限，反而讓整個評分階段拖了快 1 小時；
    再加了總量上限之後時間有控制住，但變成大部分職缺一撞到限制就直接放棄，
    624 筆裡只有 8 筆評到分——事後重試治標不治本，免費版的量真的撐不住
    一次燒 600 多筆。

    改成兩件事主動出手，而不是等失敗了才補救：
    1. 每次呼叫前主動間隔 _MIN_CALL_INTERVAL_SECONDS 秒，貼著免費版的安全
       速度走，盡量不要觸發 429，而不是觸發了才重試。
    2. 每個 url（embedding / 生成模型，各自獨立的額度）輪流從不同的 key
       開始試，讓兩把 key 平均分攤流量，不要每次都先炸 key1 再退到 key2。

    401/403 才是真正「這把 key 本身失效」的持續性錯誤，退避重試沒有意義。

    backoff_budget：呼叫端傳進來的「這次執行還剩多少秒可以花在重試等待上」
    （一個長度 1 的 list，當可變的計數器用）。額度歸零之後就不再 sleep，
    直接當這一輪失敗處理，避免無限期拖時間——節流之後應該很少會用到，
    留著當保險。

    回傳 (resp, None)：拿到一個值得往下解析的回應（200 或 400）
    回傳 (None, "AUTH:...")：至少一把 key 是 401/403，呼叫端可以判斷為
                             持續性失敗，考慮整次執行都停用這個功能
    回傳 (None, "TRANSIENT:...")：全部都是暫時性錯誤（429/5xx/連線問題），
                             重試過還是失敗（或額度已經花完不再等），呼叫端
                             應該只跳過這一筆，不要整次執行都停用
    """
    last = _last_call_at.get(url, 0.0)
    wait = _MIN_CALL_INTERVAL_SECONDS - (time.time() - last)
    if wait > 0:
        time.sleep(wait)
    _last_call_at[url] = time.time()

    n = len(GEMINI_API_KEYS)
    offset = _key_rotation.get(url, 0) % n if n else 0
    _key_rotation[url] = offset + 1
    ordered_keys = GEMINI_API_KEYS[offset:] + GEMINI_API_KEYS[:offset]

    last_errors = []
    for attempt in range(_MAX_BACKOFF_ROUNDS + 1):
        errors = []
        saw_auth_failure = False
        retry_after = 0.0
        for i, key in enumerate(ordered_keys):
            try:
                resp = requests.post(
                    url,
                    headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                    json=payload,
                    timeout=timeout,
                )
            except requests.exceptions.Timeout:
                raise  # 逾時是暫時性的，交給呼叫端自己決定要不要整個跳過，不在這裡吃掉
            if resp.status_code == 200 or resp.status_code == 400:
                return resp, None
            if resp.status_code in (401, 403):
                saw_auth_failure = True
            m = _RETRY_DELAY_RE.search(resp.text or "")
            if m:
                retry_after = max(retry_after, float(m.group(1)))
            errors.append(f"key{i+1}: HTTP {resp.status_code}")
        last_errors = errors
        if saw_auth_failure:
            # key 本身失效，不是流量限制，重試沒有意義，直接回報持續性失敗
            return None, "AUTH:" + "; ".join(errors)
        has_budget = backoff_budget is None or backoff_budget[0] > 0
        if attempt < _MAX_BACKOFF_ROUNDS and has_budget:
            wait = min(retry_after, _MAX_BACKOFF_SECONDS) if retry_after else 5.0
            if backoff_budget is not None:
                wait = min(wait, backoff_budget[0])
                backoff_budget[0] -= wait
            time.sleep(wait)
        elif not has_budget:
            break  # 這次執行的重試等待額度已經燒完，不要再拖時間，直接判定失敗
    return None, "TRANSIENT:" + ("; ".join(last_errors) if last_errors else "沒有設定任何 GEMINI_API_KEY")


def _embed_text(text: str, timeout: float = 10):
    """呼叫 Gemini embedding API，回傳向量（list[float]）。失敗回傳 None。"""
    global _semantic_disabled
    if _semantic_disabled or not GEMINI_API_KEYS:
        return None
    try:
        resp, error = _post_gemini_with_fallback(
            GEMINI_EMBEDDING_URL,
            {"model": GEMINI_EMBEDDING_MODEL, "content": {"parts": [{"text": text[:8000]}]}},
            timeout,
            backoff_budget=_semantic_backoff_remaining,
        )
        if resp is None:
            if error.startswith("AUTH:"):
                print(f"  ⚠️  Gemini embedding API key 失效（{error}），這次執行改用純關鍵字分數")
                _semantic_disabled = True
            else:
                print(f"  ⚠️  Gemini embedding API 暫時性錯誤，重試過仍失敗，跳過這一筆（{error}）")
            return None
        if resp.status_code != 200:
            print(f"  ⚠️  Gemini embedding API 回傳 HTTP {resp.status_code}，這次執行改用純關鍵字分數")
            print(f"       {resp.text[:300]}")
            _semantic_disabled = True
            return None
        values = resp.json().get("embedding", {}).get("values")
        if not values:
            print("  ⚠️  Gemini embedding API 回傳格式跟預期不同，這次執行改用純關鍵字分數")
            _semantic_disabled = True
            return None
        return values
    except (requests.exceptions.Timeout, requests.exceptions.ConnectionError,
            requests.exceptions.ChunkedEncodingError):
        # 連線層級的暫時性問題，跟 grade_fit() 同樣的教訓——不代表整個 API
        # 掛了，只跳過這一筆語意分數（fallback 回純關鍵字），不要整次執行
        # 都停用，不然一次網路瞬斷就會讓後面全部職缺都拿不到語意分數修正
        return None
    except Exception as e:
        print(f"  ⚠️  Gemini embedding API 呼叫失敗（{type(e).__name__}: {e}），這次執行改用純關鍵字分數")
        _semantic_disabled = True
        return None


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def _load_profile_cache() -> dict:
    try:
        with open(_PROFILE_EMBEDDING_CACHE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_profile_cache(data: dict) -> None:
    try:
        with open(_PROFILE_EMBEDDING_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception:
        pass


def _get_profile_embedding():
    """
    取得 Dennis 的 profile embedding。
    優先用磁碟快取（履歷/DENNIS_PROFILE_TEXT 沒改的話不用重打 API），
    內容一變（用文字的 hash 判斷）就自動重新計算。
    """
    global _profile_embedding_vec
    if _profile_embedding_vec is not None:
        return _profile_embedding_vec

    text_hash = hashlib.sha256(DENNIS_PROFILE_TEXT.encode("utf-8")).hexdigest()
    cache = _load_profile_cache()
    if cache.get("text_hash") == text_hash and cache.get("embedding"):
        _profile_embedding_vec = cache["embedding"]
        return _profile_embedding_vec

    embedding = _embed_text(DENNIS_PROFILE_TEXT)
    if embedding:
        _profile_embedding_vec = embedding
        _save_profile_cache({"text_hash": text_hash, "embedding": embedding})
    return _profile_embedding_vec


_JOB_SCORE_CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "job_score_cache.json")
_job_score_cache = None  # 這次執行內只讀一次檔，記憶體快取


def _job_key(title: str, description: str) -> str:
    return hashlib.sha256(f"{title}|{description[:2000]}".encode("utf-8")).hexdigest()


def _load_job_score_cache() -> dict:
    """
    快取「職缺內容 hash → 語意分數 / 推理評分」，避免同一個職缺每次重跑都
    重打一次 Gemini API。

    背景：should_include() 裡 semantic_score() 排在分數門檻(MIN_SCORE)之前，
    只要職缺通過 intern/週期/美國地區/硬性排除這四關就會打一次 embedding，
    不管最後有沒有真的達標。「通過前四關但分數不到門檻」的職缺永遠不會被
    寫進 Notion，也就永遠不會被 get_existing_urls() 那層去重擋掉——沒有這層
    快取的話，這種職缺會一直、每次重跑都被重複打 API，公司池擴大之後
    （job-board-aggregator 幾千家）這個成本會愈來愈明顯。grade_fit() 的結果
    也一併快取，理由類似（雖然它主要靠 existing_urls 擋掉重複，但 Notion
    寫入失敗那種邊界情況還是可能重打）。

    scores 用 DENNIS_PROFILE_TEXT 的 hash 當命名空間，grades 用
    PROFILE+RESUME 兩份文字的 hash——履歷或摘要一改，對應那部分快取就整包
    作廢重算，不會用到跟新內容對不上的舊分數。兩個命名空間各自獨立失效，
    互不影響。
    """
    global _job_score_cache
    if _job_score_cache is not None:
        return _job_score_cache

    try:
        with open(_JOB_SCORE_CACHE_PATH, "r", encoding="utf-8") as f:
            cache = json.load(f)
    except Exception:
        cache = {}

    profile_hash = hashlib.sha256(DENNIS_PROFILE_TEXT.encode("utf-8")).hexdigest()
    if cache.get("profile_hash") != profile_hash:
        cache["profile_hash"] = profile_hash
        cache["scores"] = {}

    grade_profile_hash = hashlib.sha256((DENNIS_PROFILE_TEXT + DENNIS_RESUME_TEXT).encode("utf-8")).hexdigest()
    if cache.get("grade_profile_hash") != grade_profile_hash:
        cache["grade_profile_hash"] = grade_profile_hash
        cache["grades"] = {}

    cache.setdefault("scores", {})
    cache.setdefault("grades", {})
    _job_score_cache = cache
    return cache


def _save_job_score_cache() -> None:
    try:
        with open(_JOB_SCORE_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(_job_score_cache, f)
    except Exception:
        pass


def semantic_score(title: str, description: str):
    """
    回傳 0-100 的語意相似度分數（職缺內容 vs 你的技能/經歷）。
    API 用不了就回傳 None，外層要自動退回純關鍵字分數，不能讓整支程式壞掉。
    結果會依職缺內容快取起來，見 _load_job_score_cache() 的說明。
    """
    profile_vec = _get_profile_embedding()
    if not profile_vec:
        return None

    cache = _load_job_score_cache()
    key = _job_key(title, description)
    if key in cache["scores"]:
        return cache["scores"][key]

    job_vec = _embed_text(f"{title}. {description[:2000]}" if description else title)
    if not job_vec:
        return None
    similarity = _cosine_similarity(profile_vec, job_vec)
    score = max(0, min(100, round(similarity * 100)))

    cache["scores"][key] = score
    _save_job_score_cache()
    return score


_fit_grading_disabled = False
_VALID_GRADES = {"A", "B", "C", "D", "E"}


def grade_fit(title: str, company: str, description: str) -> tuple[str, str]:
    """
    借鑑 career-ops 的做法：不是關鍵字/向量比對，是把職缺內容跟履歷摘要一起
    丟給會推理的生成模型，讓它判斷「這個人適不適合投這個職缺」，回傳單一
    A-E 等第 + 一句話理由，寫進 Notion 給 Dennis 自己判斷要不要投。
    這跟 score_jd() / semantic_score() 是互補、不是取代——那兩個決定「收不
    收錄」，這個只在職缺已經通過篩選、準備寫進 Notion 時才呼叫，多一個訊號。

    很多來源（Workday/SmartRecruiters/Oracle HCM）為了省 request 沒有回傳
    description，這種情況只能靠 title + company 判斷，準確度會比較低，
    prompt 裡有明講這個限制，讓模型自己拿捏保守給分。

    失敗（額度用完、網路問題、回傳格式不對）回傳 ("", "")，呼叫端要能接受
    「這次沒有評分」，不能讓整支程式壞掉；失敗一次之後這次執行就不再重試，
    邏輯跟 _embed_text() 的 _semantic_disabled 一樣。
    """
    global _fit_grading_disabled
    if _fit_grading_disabled or not GEMINI_API_KEYS:
        return "", ""

    cache = _load_job_score_cache()
    key = _job_key(f"{company}|{title}", description)
    if key in cache["grades"]:
        cached = cache["grades"][key]
        return cached["grade"], cached["reason"]

    jd_text = description[:4000].strip() if description else "(這個來源沒有附職缺全文，只能看標題判斷)"
    prompt = f"""你是一個幫美國碩士生篩選實習職缺的助理。這個人的求職意圖：

{DENNIS_PROFILE_TEXT}

完整履歷：

{DENNIS_RESUME_TEXT}

現在要評估這個職缺是否值得投遞：
職稱：{title}
公司：{company}
職缺內容：{jd_text}

請用推理判斷（不是關鍵字比對）這個人的背景跟這個職缺的契合度，考慮：技能/經歷
是否對得上、資歷等級是否合適（不要是資深職缺）、這個 track 是否符合他想找的
方向。給一個 A-E 的等第：
A = 非常適合，強烈建議投
B = 適合，值得投
C = 普通，有空再投
D = 契合度低，優先度低
E = 明顯不合適（等級不符、領域差太多），建議跳過

只輸出 JSON，格式：{{"grade": "A", "reason": "一句話中文理由，20字以內"}}"""

    try:
        resp, error = _post_gemini_with_fallback(
            GEMINI_GENERATIVE_URL,
            {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json"},
            },
            timeout=45,
            backoff_budget=_grading_backoff_remaining,
        )
        # 全部 key 都失敗（額度都用完/都設定錯）就整次執行停用，不用每一筆都
        # 重新把所有 key 試一遍浪費時間；單一 key 額度用完但還有備援可用的
        # 情況已經在 _post_gemini_with_fallback() 裡自動換下一把處理掉了
        if resp is None:
            if error.startswith("AUTH:"):
                print(f"  ⚠️  Gemini 評分 API key 失效（{error}），這次執行停用 fit grading")
                _fit_grading_disabled = True
            else:
                print(f"  ⚠️  Gemini 評分 API 暫時性錯誤，重試過仍失敗，跳過這一筆（{error}）")
            return "", ""
        if resp.status_code != 200:
            return "", ""
        body = resp.json()
        candidates = body.get("candidates", []) if isinstance(body, dict) else []
        if not candidates:
            return "", ""
        raw = candidates[0]["content"]["parts"][0]["text"]
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            # 模型偶爾（尤其輕量模型）不遵守 responseMimeType 的 schema，
            # 回傳陣列或其他型別而不是 {"grade":..,"reason":..} 物件——
            # 這是「這一筆回應格式不對」，不是 API 掛了，只跳過這一筆就好
            return "", ""
        grade = str(parsed.get("grade", "")).strip().upper()
        reason = str(parsed.get("reason", "")).strip()
        if grade not in _VALID_GRADES:
            return "", ""
        cache["grades"][key] = {"grade": grade, "reason": reason}
        _save_job_score_cache()
        return grade, reason
    except (requests.exceptions.Timeout, requests.exceptions.ConnectionError,
            requests.exceptions.ChunkedEncodingError):
        # 連線層級的暫時性問題（逾時、連線被對方中斷、傳輸中斷...），這些
        # 都發生在還沒拿到回應內容之前，不代表整個 API 掛了——2026-09 實測
        # 一次 ConnectionError（RemoteDisconnected）就被舊邏輯誤判成
        # 「API 全壞」，導致當天 179 筆候選裡 0 筆評到分。只跳過這一筆，
        # 不要整次執行都停用，讓後面的職缺繼續正常評分。
        return "", ""
    except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as e:
        # 這些都是「這一筆回應內容解析失敗」（缺欄位、型別不對、JSON 壞掉），
        # 是單筆回應的問題，不代表整個 API 掛了——2026-08 實測換成輕量模型
        # 之後，某一筆回傳格式不對就被舊邏輯誤判成「API 全壞」，導致 93 筆
        # 候選裡只有 10 筆評到分（前一天用同一套邏輯是 43/43 全部評到分）。
        # 只跳過這一筆，讓後面的職缺繼續正常評分。
        print(f"  ⚠️  Gemini 評分 API 回應格式不對，跳過這一筆（{type(e).__name__}: {e}）")
        return "", ""
    except Exception as e:
        print(f"  ⚠️  Gemini 評分 API 呼叫失敗（{type(e).__name__}: {e}），這次執行停用 fit grading")
        _fit_grading_disabled = True
        return "", ""


def _has_word(text: str, keywords: list) -> bool:
    """
    用 word-boundary 比對是不是有出現「整個字」，而不是純子字串比對。
    純子字串比對(`kw in text`)會把 "intern" 誤判成 "international" 的一部分、
    "sales" 誤判成 "salesforce" 的一部分、"lead" 誤判成 "leadership" 的一部分，
    造成一堆該收的職缺被誤刪、不該收的職缺卻通過。
    """
    return any(re.search(r"\b" + re.escape(kw) + r"\b", text) for kw in keywords)


def is_intern(title: str, description: str = "") -> bool:
    """判斷是不是 intern 職缺 — 只看 title"""
    title_lower = title.lower()

    # title 裡有 intern 關鍵字才算
    intern_title_keywords = [
        "intern", "internship", "co-op", "coop", "student"
    ]
    if not _has_word(title_lower, intern_title_keywords):
        return False

    # 職位層級排除
    exclude_seniority = [
        "senior", "staff", "principal", "lead", "manager",
        "director", "head of", "vp", "vice president",
        "engineer ii", "engineer iii", "engineer iv",
        "sde ii", "sde iii", "l4", "l5", "l6",
        "phd", "ph.d",  # 標題本身就寫明要 PhD 的職缺不要
    ]
    if _has_word(title_lower, exclude_seniority):
        return False

    # 職能領域排除（非技術類）
    exclude_domains = [
        # 財務/會計
        "accounting", "accountant", "finance", "financial", "audit",
        "tax", "treasury", "bookkeeping", "controller",
        # 法務/合規
        "legal", "compliance", "paralegal", "attorney", "counsel",
        "regulatory",
        # 人資/行政
        "human resources", "hr", "recruiting", "talent acquisition",
        "payroll", "benefits", "office admin", "administrative",
        "executive assistant",
        # 行銷/銷售
        "marketing", "sales", "business development", "account executive",
        "copywriting", "content writer", "social media", "seo",
        "public relations", "pr",
        # 其他非技術
        "graphic design", "graphic designer", "ux writer",
        "customer success", "customer support", "customer service",
        "operations analyst", "supply chain", "logistics",
        "healthcare", "clinical", "nursing", "nurse", "pharmacy", "pharmacist",
        "radiology", "radiologic", "respiratory therapy", "surgical tech",
        "medical laboratory", "phlebotomist", "dietitian", "physical therapy",
        "occupational therapy",
        # 學生事務/行政類（跟前面「人資/行政」是同一種性質，但這些是校園/
        # 醫院常見的職稱型態，另外列出來比較好維護）
        "student success", "student affairs", "student advisor",
        "scholar intern",
        # 非軟體工程領域（機械/土木/化工/環工/工業/材料/生醫/航太...），
        # 用完整詞比對不會誤傷「machine learning」（machine ≠ mechanical，
        # 沒有共用單字），也不會誤傷含 "hardware" 但其實是軟體職缺的標題
        # （例如 "Software Engineer Intern - AI Hardware Infrastructure"
        # 不會命中 "hardware engineer" 這個完整片語）
        "mechanical engineer", "mechanical engineering",
        "civil engineer", "civil engineering", "civil engineering technician",
        "civil drafting", "land surveyor", "surveying technician",
        # CAD/製圖類——標題常常不會出現「civil engineer」這種完整片語，
        # 而是直接寫 CAD/drafting，同一種非軟體工程領域，這裡直接補上
        "cad", "computer-aided design", "computer aided design",
        "drafting", "drafter", "draftsperson",
        "chemical engineer", "chemical engineering",
        "process engineer", "process engineering", "process innovation",
        "environmental engineer", "environmental engineering",
        "environmental science", "environmental health",
        "industrial engineer", "industrial engineering",
        "manufacturing engineer", "manufacturing technician",
        "materials engineer", "materials science",
        "biomedical engineer", "biomedical engineering",
        "aerospace engineer", "aerospace engineering",
        "structural engineer", "structural engineering",
        "hardware engineer", "electrical engineer", "electronics engineer",
        "controls engineer", "instrumentation engineer",
        "plant engineer", "facilities engineer",
        "mining engineer", "petroleum engineer", "agricultural engineer",
        # 晶片/硬體驗證（design/formal/RTL/ASIC verification）——半導體業的
        # 硬體工程職能，跟軟體工程的「verification and validation」測試工作
        # 是完全不同領域，關鍵字比對容易誤放（標題有 CS 通用字眼但其實是硬體
        # 職缺）。2026-08 實測 Tenstorrent 的 Design/Formal Verification
        # Intern 就是這種情況，Fit Grade 給了 E 但沒有在收錄階段被擋下來。
        "design verification", "formal verification", "verification engineer",
        "rtl verification", "asic verification", "chip verification",
        "hardware verification", "dv engineer",
        # 標題出現「verification」這個字，實務上幾乎都是上面這種晶片驗證職缺
        # （"XX Verification Intern"），軟體業測試職缺標題習慣講 QA/Test/
        # SDET，不會用這個字，所以直接排整個字風險很低，順便擋掉沒對到上面
        # 那些明確片語的變體（例如 "Performance Verification Intern"）。
        "verification",
    ]
    if _has_word(title_lower, exclude_domains):
        return False

    return True


_BARE_CYCLE_WORD = re.compile(r"\b(summer|spring|fall|autumn|winter)\b")


def is_allowed_cycle(title: str, description: str = "") -> bool:
    """判斷週期是否在允許範圍內"""
    text = (title + " " + description).lower()

    # 明確是 Fall 2026 → 直接排除
    if "fall 2026" in text or "autumn 2026" in text:
        return False

    # 如果完全沒提到特定週期，預設允許（rolling 職缺）。注意：這裡只能用
    # 「季節」詞當觸發條件，不能把單獨出現的年份數字（"2026"／"2027"／
    # "2028"）也算進去——2026-10 實測發現 Workday／Oracle HCM 的 detail API
    # 回傳的 JD 全文常常帶著 "Date Posted: 2026-10-27" 這種跟職缺週期完全
    # 無關的日期戳記，裡面的 "2026" 被誤判成「這份 JD 有提到週期」，但 JD
    # 正文其實完全沒提到任何季節＋年份組合（RTX 的 Summer 2027 職缺就是這樣
    # 被誤判成 wrong_cycle 排除掉，年份只出現在網址 slug，JD 全文裡沒有）。
    # 單獨的年份數字不構成「提到了某個週期」，只有「季節」詞出現時才需要
    # 進一步比對 ALLOWED_CYCLES。
    if not _BARE_CYCLE_WORD.search(text):
        return True

    return any(cycle in text for cycle in ALLOWED_CYCLES)


def cycle_rank(title: str, description: str = "") -> int:
    """
    回傳這個職缺對應到 ALLOWED_CYCLES 裡第幾個位置（數字越小越優先），
    ALLOWED_CYCLES 的順序（目前是 summer 2027 > spring 2027 > fall 2027）
    本來就寫在註解裡說是優先度，但 is_allowed_cycle() 只拿它當允許清單用、
    完全沒用到順序，等於白寫。這裡補上真正拿順序去排序用的地方。

    完全沒提到任何週期的職缺（rolling，is_allowed_cycle() 會放行）排在
    ALLOWED_CYCLES 列出的所有週期之後——使用者要找的是特定週期，比較沒把握
    的 rolling 職缺不該排到指定週期前面。
    """
    text = (title + " " + description).lower()
    for i, cycle in enumerate(ALLOWED_CYCLES):
        if cycle in text:
            return i
    return len(ALLOWED_CYCLES)


US_STATE_CODES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID",
    "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS",
    "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
    "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV",
    "WI", "WY", "DC",
}

# 網址常用完整州名而不是縮寫（例如 .../job/Overland-Park-Kansas/...），
# 縮寫清單比對不到，要另外準備一份完整州名清單。
# 不放 "georgia"：跟國家喬治亞同名，會把 Tbilisi, Georgia 這種職缺誤判成
# 美國喬治亞州；真正的喬治亞州職缺幾乎都還有 "GA" 縮寫或 "United States"
# 可以比對到，拿掉全名不影響收錄率，卻能避開這個誤判。
US_STATE_NAMES = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado",
    "connecticut", "delaware", "florida", "hawaii", "idaho",
    "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana",
    "maine", "maryland", "massachusetts", "michigan", "minnesota",
    "mississippi", "missouri", "montana", "nebraska", "nevada",
    "new hampshire", "new jersey", "new mexico", "new york",
    "north carolina", "north dakota", "ohio", "oklahoma", "oregon",
    "pennsylvania", "rhode island", "south carolina", "south dakota",
    "tennessee", "texas", "utah", "vermont", "virginia", "washington",
    "west virginia", "wisconsin", "wyoming",
}

_UNINFORMATIVE_LOCATION = re.compile(r"^\s*\d+\s*locations?\s*$", re.I)

# 墨西哥的下加利福尼亞州（Baja California / Baja California Sur）字面上包含
# "California"，會被誤判成美國加州，比對前先置換掉（跟原本 is_us_based
# 舊版就有的 New Mexico / Indianapolis 那種guard是同一種手法，只是方向相反：
# 這次是「外國地名剛好包含美國州名」，不是「美國地名剛好包含外國關鍵字」）
_MEXICO_BAJA_GUARD = re.compile(r"\bbaja california( sur)?\b", re.I)

# Workday 的職缺網址不管職缺實際在哪個國家，路徑裡一定有 /en-US/ 這段（網站
# 介面語系代碼，不是職缺地點）。2026-10 實測發現：德國 Mercedes-Benz 的
# Workday 職缺（地點在 Ulm）因為網址裡的 "/en-US/" 被誤判成美國訊號而收錄。
# 比對前先置換掉，跟上面 Baja California 的 guard 同一種手法。
_LOCALE_CODE_GUARD = re.compile(r"\ben us\b", re.I)


def _has_us_signal(text: str) -> bool:
    # 把常見分隔符號換成空格，這樣「-TX-」「/TX/」這種夾在網址裡的州名縮寫
    # 也能用同一套 word-boundary 規則比對到（見下面 url fallback 的說明）
    normalized = re.sub(r"[-_/]", " ", text)
    normalized = _MEXICO_BAJA_GUARD.sub(" ", normalized)
    normalized = _LOCALE_CODE_GUARD.sub(" ", normalized)
    if re.search(r"\bunited states\b|\busa\b|\bu\.s\.a?\.\b|\bremote\b", normalized, re.I):
        return True
    for name in US_STATE_NAMES:
        if re.search(rf"\b{re.escape(name)}\b", normalized, re.I):
            return True
    # 州名縮寫要用原始大小寫比對（不能 lower）：像 IN／OR／CO／HI／MA／PA／DE
    # 這些州名縮寫剛好也是常見英文單字，全部轉小寫比對會大量誤判
    for code in US_STATE_CODES:
        if re.search(rf"\b{code}\b", normalized):
            return True
    # 裸的 "US"（沒有句點，例如 "Onsite in the US"）同樣的道理要用大小寫
    # 比對——"us" 是常見代名詞（"join us"、"contact us"），小寫比對會大量
    # 誤判，只認全大寫的 US 才安全（GitHub Issue #2）
    if re.search(r"\bUS\b", normalized):
        return True
    return False


def is_us_based(title: str, description: str, location: str = "", url: str = "") -> bool:
    """
    只接受美國本土或 Remote。

    改用白名單邏輯：要找到明確的美國訊號（州名縮寫、"United States"、"Remote"）
    才收，而不是列一份「不是美國的地方」的清單去排除。原本是黑名單排除法，
    但這份清單永遠列不完（實測發現漏了 Malaysia、Thailand、Philippines、
    Vietnam、Israel、Belgium、Portugal、Sweden、UAE、Chile、Colombia、
    Costa Rica、Türkiye、Slovakia... 一堆），沒中黑名單的職缺就會被當成
    「預設是美國」而誤收。加了 SmartRecruiters / Oracle HCM 這種本身就是
    跨國大公司的來源後問題特別明顯——實測 Western Digital / onsemi / Bosch
    抓到的職缺有一半以上其實是海外據點。白名單「找不到美國訊號就排除」更穩，
    不用一直追加國家清單。

    location 抓不到明確地名時（例如 Workday 常見的 locationsText: "2 Locations"
    這種完全看不出實際地點的通用字串），退回檢查 url——job 詳細頁的網址本身
    （externalPath）通常會內嵌真實地點 slug，例如
    .../job/Laval-Quebec/Process-Innovation-Design-Intern_R102755，
    比 location 欄位本身更準（實測案例：Altasciences 一個職缺同時列在
    Laval, Quebec 跟 Overland Park, Kansas，locationsText 只顯示
    「2 Locations」，靠 url 才抓到 quebec）。
    """
    loc = (location or "").strip()
    if loc and not _UNINFORMATIVE_LOCATION.match(loc):
        return _has_us_signal(loc)

    return _has_us_signal(f"{title} {description} {url}")


def has_uncertain_visa_language(title: str, description: str) -> bool:
    """
    寬鬆偵測："sponsor" 前後 VISA_PROXIMITY_WINDOW 個字內出現否定詞
    （not/no/unable/without/cannot/won't...），語意上可能是拒絕贊助。

    不會拿來排除職缺（誤殺風險太高，常見的 EEO 標準問卷句也會命中），
    只回傳 True/False，讓呼叫端自己決定要不要標記在 Notes 提醒使用者確認。
    """
    words = re.findall(r"[a-z']+", (title + " " + description).lower())
    sponsor_idxs = [i for i, w in enumerate(words) if w.startswith("sponsor")]
    if not sponsor_idxs:
        return False

    negation_set = set(VISA_NEGATION_WORDS)
    negation_idxs = [i for i, w in enumerate(words) if w in negation_set]
    if not negation_idxs:
        return False

    for si in sponsor_idxs:
        for ni in negation_idxs:
            if abs(si - ni) <= VISA_PROXIMITY_WINDOW:
                return True
    return False


_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
# EEO 標準問卷句（"Will you now or in the future require sponsorship for
# employment visa status?"／"Do you require sponsorship...?"）是在問應徵者
# 自己的狀態，不是公司明講拒絕贊助，不能排除。這種問卷句的共通特徵是「對
# 應徵者發問」：要嘛以 do/does/are/is/will/would/can/could/have/has + you
# 開頭，要嘛整句以問號結尾。公司自己聲明「不贊助」的句子永遠是陳述句，不會
# 符合這個特徵，用這個規則來分辨兩者，不需要每句話自己判斷是不是問卷句。
_QUESTION_LEAD_RE = re.compile(r"^(?:do|does|are|is|will|would|can|could|have|has)\s+you\b")


def _has_declarative_sponsor_negation(description: str) -> bool:
    """
    2026-11 實測發現：公司明講不贊助簽證的句子用詞變化多到列不完固定片語
    （"our company is unable to provide employment sponsorship"／"this role
    is not eligible for immigration sponsorship"／"we do not offer visa
    sponsorship for this role"／"without requiring current or future
    sponsorship from {公司名}"...），光維護 EXPLICIT_NO_SPONSOR_PHRASES
    的固定片語清單永遠追不完，一週內就漏掉 75 筆（CME Group／Samsung／
    Highmark Health／PTC／NBCUniversal／Vertiv 各自用詞都不一樣）。

    改成逐句掃描：任何一句話裡「sponsor」附近出現否定詞（跟
    has_uncertain_visa_language() 同一套 VISA_NEGATION_WORDS／
    VISA_PROXIMITY_WINDOW），而且那句話不是在問應徵者問題（見
    _QUESTION_LEAD_RE 說明），就當作公司自己的陳述句，直接排除。這樣不管
    公司怎麼換字眼表達「不贊助」，只要還是陳述句就抓得到，不用每發現一種
    新講法就回來加一條片語。
    """
    negation_set = set(VISA_NEGATION_WORDS)
    for sentence in _SENTENCE_SPLIT_RE.split(description):
        s = sentence.strip()
        if not s or "sponsor" not in s.lower():
            continue
        if s.endswith("?") or _QUESTION_LEAD_RE.match(s.lower()):
            continue
        words = re.findall(r"[a-z']+", s.lower())
        sponsor_idxs = [i for i, w in enumerate(words) if w.startswith("sponsor")]
        negation_idxs = [i for i, w in enumerate(words) if w in negation_set]
        for si in sponsor_idxs:
            for ni in negation_idxs:
                if abs(si - ni) <= VISA_PROXIMITY_WINDOW:
                    return True
    return False


def has_explicit_no_sponsor(description: str) -> bool:
    """
    偵測 JD 有沒有清楚、無歧義地講明「公司不贊助簽證」或「只收美國公民」。
    跟 has_uncertain_visa_language() 不一樣：那個不分句子、不分陳述句或
    問句，故意保守、只標記不排除；這裡先比對固定片語（涵蓋「必須是美國
    公民」這種跟 sponsor 無關、沒有否定詞可抓的情況），再用
    _has_declarative_sponsor_negation() 抓陳述句裡所有「sponsor 附近有
    否定詞」的情況——兩者都訊號清楚到可以直接排除，不需要人工確認。
    """
    text_lower = description.lower()
    if any(phrase in text_lower for phrase in EXPLICIT_NO_SPONSOR_PHRASES):
        return True
    return _has_declarative_sponsor_negation(description)


def _find_requirement_idxs(words: list[str]) -> list[int]:
    """
    找出 DEGREE_REQUIREMENT_WORDS 裡的字在 words 出現的位置，排除掉被
    「not」否定掉的（例如 "preferred but not required" 裡的 required
    其實是「不要求」的意思，不該被當成有要求）。
    """
    requirement_set = set(DEGREE_REQUIREMENT_WORDS)
    idxs = []
    for i, w in enumerate(words):
        if w not in requirement_set:
            continue
        if any(words[j] == "not" for j in range(max(0, i - 2), i)):
            continue
        idxs.append(i)
    return idxs


def is_bachelor_only(title: str, description: str) -> bool:
    """
    偵測 JD 是不是明確限定只收大學部學生（Dennis 是碩士生，這種職缺完全
    不適用）。跟 has_uncertain_visa_language() 不一樣，這個「會」拿來排除
    職缺——因為訊號夠明確、誤殺風險低（跟 sponsor 附近隨便一個否定詞不同，
    這裡要嘛是完全不含糊的用詞如 "rising senior"，要嘛是「必須是學士」+
    整篇都沒提到碩士/博士，兩種都很難是誤判）。

    判斷順序：
    1. 出現 DEGREE_UNDERGRAD_ONLY_PHRASES 這種本身就講死是大學部的片語 → 排除
    2. 出現 "bachelor" 且附近有「必須/在讀/求才」這類詞，且整篇 JD 完全沒有
       提到碩士/博士等級的字眼（"master"/"phd"/"bs/ms"...）→ 排除
       （如果同時提到碩士，代表也收碩士生，不排除；只是隨口提一句 bachelor
       但沒有「必須」語氣的，也不排除，避免誤殺）
    """
    text_lower = f"{title} {description}".lower()

    if any(phrase in text_lower for phrase in DEGREE_UNDERGRAD_ONLY_PHRASES):
        return True

    if not re.search(r"\bbachelor", text_lower):
        return False

    if any(signal in text_lower for signal in DEGREE_GRAD_LEVEL_SIGNALS):
        return False  # 整篇有提到碩士/博士等級，代表也收，不排除

    words = re.findall(r"[a-z']+", text_lower)
    bachelor_idxs = [i for i, w in enumerate(words) if w.startswith("bachelor")]
    requirement_idxs = _find_requirement_idxs(words)
    if not requirement_idxs:
        return False

    for bi in bachelor_idxs:
        for ri in requirement_idxs:
            if abs(bi - ri) <= DEGREE_PROXIMITY_WINDOW:
                return True
    return False


def is_phd_required(title: str, description: str) -> bool:
    """
    跟 is_bachelor_only() 邏輯對稱，方向相反：Dennis 是碩士生，JD 明確
    要求一定要 PhD（不接受碩士）的職缺也不適用，直接排除。

    "phd"/"ph.d"/"ph.d." 這幾種寫法先正規化成同一個字，再用跟
    is_bachelor_only() 一樣的「附近有必須語氣詞」判斷；只要整篇同時提到
    "master"（例如 "Master's or PhD"、"MS/PhD"），代表碩士生也符合資格，
    不排除。
    """
    text_lower = f"{title} {description}".lower()
    normalized = re.sub(r"ph\.?d\.?", "phd", text_lower)

    if "phd" not in normalized:
        return False

    if "master" in normalized:
        return False  # 也接受碩士生，不排除

    if any(signal in normalized for signal in DEGREE_MS_ACCEPTABLE_SIGNALS):
        return False  # "MS/PhD" 這種縮寫寫法，"master" 字面沒出現但一樣接受碩士生

    words = re.findall(r"[a-z']+", normalized)
    phd_idxs = [i for i, w in enumerate(words) if w == "phd"]
    requirement_idxs = _find_requirement_idxs(words)
    if not requirement_idxs:
        return False

    for pi in phd_idxs:
        for ri in requirement_idxs:
            if abs(pi - ri) <= DEGREE_PROXIMITY_WINDOW:
                return True
    return False


def score_jd(title: str, description: str) -> int:
    """
    關鍵字評分，回傳 0-100 分
    0 = 硬性排除
    50 以下 = 不收錄
    """
    text = (title + " " + description).lower()

    # 硬性排除 → 直接回傳 0
    for phrase in HARD_EXCLUDE:
        if phrase in text:
            return 0

    score = 50  # baseline

    for kw in CV_SKILLS["high"]:
        if kw in text:
            score += 8

    for kw in CV_SKILLS["medium"]:
        if kw in text:
            score += 4

    for kw in CV_SKILLS["weak"]:
        if kw in text:
            score -= 5

    for kw in CV_SKILLS["bonus"]:
        if kw in text:
            score += 5

    return min(max(score, 0), 100)


def has_track_signal(title: str, description: str) -> bool:
    """
    title+description 裡有沒有出現「任何一個」SWE/MLE/DSE 的 track 關鍵字。

    這是比 exclude_domains 更通用的一道防線：exclude_domains 是把想得到的
    不相關領域一個一個列出來排除（護理、CAD、晶片驗證...），但列不完，
    永遠會有沒想到的新領域漏網。這裡反過來要求「至少要有一個正面訊號」
    才收錄，不是靠列舉負面清單——2026-08 實測發現 "Registered Mental
    Health Counselor Intern" 這種完全不相關的 JD，靠 CV_SKILLS 湊巧命中
    幾個泛用字（例如 "support"、"plan"）就能衝到 66 分過門檻，因為
    determine_track() 在完全沒有 track 關鍵字命中時會預設回傳 "SWE"，
    等於是把「查無此類別」誤判成「這是 SWE 職缺」。
    """
    text = (title + " " + description).lower()
    return any(kw in text for keywords in TRACK_KEYWORDS.values() for kw in keywords)


def determine_track(title: str, description: str) -> str:
    """判斷 SWE / MLE / DSE"""
    text = (title + " " + description).lower()
    scores = {track: 0 for track in TRACK_KEYWORDS}

    for track, keywords in TRACK_KEYWORDS.items():
        for kw in keywords:
            if kw in text:
                scores[track] += 1

    # 分數最高的 track 勝出，平手時優先順序 MLE > DSE > SWE
    priority = ["MLE", "DSE", "SWE"]
    best_score = max(scores.values())
    if best_score == 0:
        return "SWE"  # 預設（呼叫端應該先用 has_track_signal() 擋掉這種情況，
                      # 不要真的把完全沒訊號的職缺當成 SWE 收錄）

    for track in priority:
        if scores[track] == best_score:
            return track

    return "SWE"


def determine_resume(title: str, description: str, track: str = "") -> str:
    """
    猜一個預設的履歷版本（AI / SWE / Robotic），寫進 Notion 的 Resume 欄位，
    省得每筆職缺都要 Dennis 自己判斷該投哪一份——猜錯了他自己在 Notion 上
    改掉就好，不是不可逆的決定。

    Robotics 職缺通常也會命中 TRACK_KEYWORDS 裡的 SWE/MLE 關鍵字（JD 常常
    也會提到 "software" 或 "machine learning"），所以先檢查 RESUME_ROBOTIC_
    KEYWORDS，命中就直接判成 Robotic，不會被 SWE/MLE 的字搶走。沒命中的話
    用 determine_track() 判斷的 SWE/MLE/DSE 對應：MLE → AI，SWE/DSE → SWE
    （Dennis 沒有專門的 DSE 履歷，退回 SWE 版，因為 SWE 版履歷裡有 SQL）。
    """
    text = (title + " " + description).lower()
    if any(kw in text for kw in RESUME_ROBOTIC_KEYWORDS):
        return "Robotic"

    if not track:
        track = determine_track(title, description)
    return "AI" if track == "MLE" else "SWE"


def should_include(title: str, description: str, location: str = "", url: str = "") -> tuple[bool, int, str, str, bool]:
    """
    綜合判斷是否收錄
    回傳 (收錄?, 分數, 賽道, 排除原因, visa_uncertain)
    排除原因（收錄時為 ""）：
      "not_intern"   — 不是 intern 職缺（標題關鍵字不符 / 層級或領域排除）
      "wrong_cycle"  — 週期不符（例如 Fall 2026）
      "not_us"       — 判斷為非美國本土
      "bachelor_only" — JD 明確限定只收大學部學生，Dennis 是碩士生不適用
      "phd_required" — JD 明確要求 PhD（不接受碩士），Dennis 是碩士生不適用
      "no_track_signal" — 完全沒有任何 SWE/MLE/DSE track 關鍵字訊號，
                          很可能是不相關領域（見 has_track_signal()）
      "no_sponsor"   — JD 清楚講明不贊助簽證/只收美國公民（見
                       has_explicit_no_sponsor()，不是靠猜的）
      "hard_exclude" — 命中 HARD_EXCLUDE 關鍵字（分數直接歸零）
      "low_score"    — 綜合分數低於 MIN_SCORE
    visa_uncertain — "sponsor" 附近出現否定詞，可能拒絕贊助但不確定，
                     不拿來排除，只給呼叫端標記提醒（收錄的職缺才有意義）
    """
    if not is_intern(title, description):
        return False, 0, "", "not_intern", False

    if not is_allowed_cycle(title, description):
        return False, 0, "", "wrong_cycle", False

    if not is_us_based(title, description, location, url):
        return False, 0, "", "not_us", False

    if is_bachelor_only(title, description):
        return False, 0, "", "bachelor_only", False

    if is_phd_required(title, description):
        return False, 0, "", "phd_required", False

    if not has_track_signal(title, description):
        return False, 0, "", "no_track_signal", False

    if has_explicit_no_sponsor(description):
        return False, 0, "", "no_sponsor", False

    keyword_score = score_jd(title, description)
    if keyword_score == 0:
        # 硬性排除（HARD_EXCLUDE 命中），語意分數不應該把它救回來
        return False, 0, "", "hard_exclude", False

    sem_score = semantic_score(title, description)
    if sem_score is None:
        # Gemini API 用不了（沒 key / 呼叫失敗 / 額度用完），退回純關鍵字分數
        score = keyword_score
    else:
        score = round(keyword_score * (1 - SEMANTIC_WEIGHT) + sem_score * SEMANTIC_WEIGHT)

    # <= 不是 <：score_jd() 的 baseline 剛好也是 50（等於 MIN_SCORE 預設值），
    # 「完全沒有命中任何 CV_SKILLS 關鍵字」跟「達到門檻」數字上長得一樣。
    # 原本用 < 的話，這種零訊號的職缺會被誤判成「過門檻」而收錄——語意比對
    # 正常運作時通常會把它救回去（真的相關）或壓下去（真的不相關），
    # 但只要 Gemini 額度用完/呼叫失敗、退回純關鍵字分數，這個 bug 就會讓
    # 大量跟履歷完全無關的職缺（護理、藥師、行政助理...）大量灌進 Notion——
    # 2026-08 實測一次執行 917 筆裡有 350 筆（38%）就是卡在這個 off-by-one。
    if score <= MIN_SCORE:
        return False, score, "", "low_score", False

    track = determine_track(title, description)
    visa_uncertain = has_uncertain_visa_language(title, description)
    return True, score, track, "", visa_uncertain