"""
Tier 1 迴歸測試 — scorer.py

每一條案例對應 scorer.py 註解裡記錄的一次真實事故（日期是事故發生的時間，
不是這份測試寫的時間）。這些測試存在的意義：確保修過的 bug 不會被之後的
改動悄悄改回去。之後每次修 scorer.py 的 bug，都應該在這裡補一條對應案例。
"""

from unittest.mock import MagicMock, patch

import scorer


# ─── should_include() 分數門檻 off-by-one ──────────────────────────────────
# 2026-08：score_jd() 的 baseline（50）跟 MIN_SCORE（50）數字相同，should_include()
# 原本用 `<` 判斷，導致「完全沒命中任何 CV_SKILLS 關鍵字」的職缺被誤判成「達標」
# 而收錄。Gemini 額度用完、退回純關鍵字分數時特別容易觸發——一次執行 917 筆裡
# 有 350 筆（38%）跟履歷完全無關的職缺（護理、藥師、行政助理...）就是這樣被
# 誤收進 Notion 的。修法是改成 `<=`。

def test_score_exactly_at_min_score_is_excluded():
    title = "Software Intern"
    description = "This is a software intern role based in California."
    include, score, track, reason, _ = scorer.should_include(title, description)
    assert score == 50
    assert include is False
    assert reason == "low_score"


# ─── is_intern() 晶片驗證職缺誤放 ──────────────────────────────────────────
# 2026-08：Tenstorrent 的 "Design/Formal Verification Intern" 靠標題裡的
# CS 通用字眼過了 is_intern()，Fit Grade 給了 E 但沒有在收錄階段被擋下來——
# 晶片驗證（design/formal/RTL/ASIC verification）是硬體工程職能，跟軟體業的
# QA/測試工作完全不同領域。

def test_chip_verification_intern_excluded():
    assert scorer.is_intern("Design Verification Intern") is False
    assert scorer.is_intern("Formal Verification Engineer Intern") is False


# ─── has_track_signal() 無關領域靠泛用字衝到及格分 ─────────────────────────
# 2026-08："Registered Mental Health Counselor Intern" 靠 CV_SKILLS 裡的泛用字
# （"support"、"plan"）衝到 66 分，determine_track() 在完全沒有 track 關鍵字
# 命中時又預設回傳 "SWE"，等於把「查無此類別」誤判成「這是 SWE 職缺」。
# has_track_signal() 要求「至少要有一個正面訊號」才收錄，修的就是這個。

def test_unrelated_domain_excluded_by_no_track_signal():
    title = "Registered Mental Health Counselor Intern"
    description = (
        "Provide client support and treatment plan coordination "
        "in our California office."
    )
    assert scorer.has_track_signal(title, description) is False
    include, score, track, reason, _ = scorer.should_include(title, description)
    assert include is False
    assert reason == "no_track_signal"


# ─── is_us_based() 黑名單改白名單 ──────────────────────────────────────────
# 2026-08：舊版是黑名單排除法（列一份「不是美國的地方」清單），但清單永遠列
# 不完——實測漏了 Malaysia、Thailand、Philippines、Vietnam、Israel、Belgium、
# Portugal、Sweden、UAE、Chile、Colombia、Costa Rica、Türkiye、Slovakia...
# 改成白名單（要找到明確美國訊號才收）之後，不用一直追加國家清單。

def test_overseas_location_without_us_signal_excluded():
    assert (
        scorer.is_us_based(
            "Software Engineer Intern", "", location="Kuala Lumpur, Malaysia"
        )
        is False
    )


def test_baja_california_not_confused_with_us_california():
    """墨西哥下加利福尼亞州字面包含 "California"，不能誤判成美國加州。"""
    assert (
        scorer.is_us_based(
            "Software Engineer Intern", "", location="Tijuana, Baja California"
        )
        is False
    )


def test_us_state_abbreviation_in_url_recognized():
    """location 是 Workday 常見的通用字串「2 Locations」時，退回檢查 url。"""
    assert (
        scorer.is_us_based(
            "Software Engineer Intern",
            "",
            location="2 Locations",
            url="https://example.com/job/Overland-Park-KS/software-intern",
        )
        is True
    )


# ─── DEGREE_PROXIMITY_WINDOW 6 → 10 ────────────────────────────────────────
# 原本窗口 6 太窄，"PhD in Computer Science or related field required" 這種
# 常見句型量出來有 7 個字的距離，會漏放進來（誤判成沒有 PhD 要求）。

def test_phd_required_phrase_with_wider_proximity_window():
    assert (
        scorer.is_phd_required(
            "Research Intern",
            "PhD in Computer Science or related field required.",
        )
        is True
    )


# ─── grade_fit() 連線層級錯誤誤判成整次停用 ────────────────────────────────
# 2026-09：一次 ConnectionError（RemoteDisconnected）被舊邏輯誤判成「API 全
# 壞」，導致當天 179 筆候選裡 0 筆評到分。連線層級的暫時性問題只該跳過這一筆，
# 不該讓 _fit_grading_disabled 整次執行都關掉。

def test_grade_fit_connection_error_does_not_disable_whole_run():
    scorer._fit_grading_disabled = False
    scorer._last_call_at.clear()
    with patch.object(scorer, "GEMINI_API_KEYS", ["fake-key"]), patch.object(
        scorer, "_load_job_score_cache", return_value={"grades": {}, "scores": {}}
    ), patch(
        "scorer.requests.post",
        side_effect=scorer.requests.exceptions.ConnectionError(),
    ):
        grade, reason = scorer.grade_fit("SWE Intern", "Acme", "description")
    assert grade == ""
    assert scorer._fit_grading_disabled is False


# ─── grade_fit() 回應格式不對誤判成整次停用 ────────────────────────────────
# 2026-08：換成輕量模型後，某一筆回傳格式不對（模型沒遵守 responseMimeType
# 的 schema，回傳陣列而不是物件）被舊邏輯誤判成「API 全壞」，導致 93 筆候選
# 裡只有 10 筆評到分（前一天同一套邏輯是 43/43 全部評到分）。這種只是單筆
# 回應內容解析失敗，不代表整個 API 掛了，只該跳過這一筆。

def test_grade_fit_malformed_response_does_not_disable_whole_run():
    scorer._fit_grading_disabled = False
    scorer._last_call_at.clear()
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "candidates": [
            {"content": {"parts": [{"text": '["not", "a", "dict"]'}]}}
        ]
    }
    with patch.object(scorer, "GEMINI_API_KEYS", ["fake-key"]), patch.object(
        scorer, "_load_job_score_cache", return_value={"grades": {}, "scores": {}}
    ), patch("scorer.requests.post", return_value=fake_resp):
        grade, reason = scorer.grade_fit("SWE Intern", "Acme", "description")
    assert grade == ""
    assert scorer._fit_grading_disabled is False


# ─── _has_us_signal() 誤判 Workday 網址裡的 /en-US/ 語系代碼 ────────────────
# 2026-10：Workday 的職缺網址不管職缺實際在哪個國家，路徑裡一定有 /en-US/
# 這段（網站介面語系代碼，不是職缺地點）。德國 Mercedes-Benz 的 Workday
# 職缺（地點在 Ulm）因為網址裡的 "/en-US/" 被誤判成美國訊號而收錄進 Notion。

def test_workday_locale_code_not_mistaken_for_us_signal():
    url = (
        "https://mercedesbenztechinnovation.wd3.myworkdayjobs.com/en-US/"
        "mbti_jobportal/job/Ulm/Bachelorand-Nutzerfeedback_R0006987"
    )
    assert scorer.is_us_based("Bachelor Student User Feedback", "", "", url) is False
    # 網址裡真正的美國州名縮寫（不是語系代碼）還是要認得出來
    us_url = "https://foo.wd1.myworkdayjobs.com/en-US/site/job/Austin-TX/Some-Job_R1"
    assert scorer.is_us_based("Software Engineer Intern", "", "", us_url) is True


# ─── is_allowed_cycle() 被 JD 裡跟週期無關的日期戳記誤判 ────────────────────
# 2026-10：Workday／Oracle HCM 的 detail API 回傳的 JD 全文常常帶著
# "Date Posted: 2026-10-27" 這種跟職缺實際招募週期完全無關的日期戳記。
# 原本的判斷邏輯把單獨出現的年份數字（"2026"）也當成「這份 JD 有提到特定
# 週期」的觸發條件，但 JD 正文其實完全沒提到任何季節＋年份組合，導致
# RTX 一筆真正的 Summer 2027 職缺（年份只出現在網址 slug，JD 全文裡沒有）
# 被誤判成 wrong_cycle 排除掉。改成只有「季節」詞出現時才需要比對
# ALLOWED_CYCLES，單獨的年份數字不算。

def test_unrelated_date_stamp_in_jd_does_not_trigger_wrong_cycle():
    description = (
        "Date Posted: 2026-10-27  Country: United States of America  "
        "We are seeking a Software Engineering Intern to join our team."
    )
    assert scorer.is_allowed_cycle("Software Engineer Intern", description) is True


def test_explicit_disallowed_cycle_with_season_word_still_excluded():
    assert scorer.is_allowed_cycle("Software Engineer Intern", "This role is for Summer 2026.") is False


# ─── has_explicit_no_sponsor() 漏掉的真實「不贊助」措辭 ─────────────────────
# 2026-11 實測：EXPLICIT_NO_SPONSOR_PHRASES 是固定片語清單，一週內就漏掉
# 75 筆真的不贊助簽證的職缺（CME Group／Samsung／Highmark Health／PTC／
# NBCUniversal／Vertiv，各自用詞都不一樣，見 _has_declarative_sponsor_
# negation() 的說明）。改成逐句掃描陳述句裡「sponsor 附近有否定詞」，不再
# 靠片語清單追趕每一種新講法。這裡用當時實際抓到的原文片段當測試案例，
# 確保以後不會又退回漏掉這些真實案例的狀態。

def test_cme_group_unable_to_provide_sponsorship_is_explicit():
    description = (
        "Sponsorship Qualifications: Please note that our company is unable "
        "to provide employment sponsorship for this position and can only "
        "consider candidates who are legally authorized to work in the "
        "United States without sponsorship assistance (CPT, H1B, F1, L, etc.)."
    )
    assert scorer.has_explicit_no_sponsor(description) is True


def test_samsung_not_eligible_for_immigration_sponsorship_is_explicit():
    description = "Position Summary This role is not eligible for immigration sponsorship."
    assert scorer.has_explicit_no_sponsor(description) is True


def test_highmark_we_do_not_offer_visa_sponsorship_is_explicit():
    description = (
        "Applicants must be authorized to work in the U.S. independently. "
        "At this time, we do not offer visa sponsorship for this role."
    )
    assert scorer.has_explicit_no_sponsor(description) is True


def test_ptc_not_eligible_for_employment_based_immigration_sponsorship_is_explicit():
    description = (
        "This position is not eligible for employment-based immigration "
        "sponsorship. Applicants must be authorized to work in the United "
        "States without requiring current or future sponsorship from PTC."
    )
    assert scorer.has_explicit_no_sponsor(description) is True


def test_nbcuniversal_must_not_require_work_visa_sponsorship_is_explicit():
    description = (
        "Must be presently authorized to work for any employer in the "
        "United States and must not require work visa sponsorship from "
        "NBCUniversal now or in the future to retain authorization to work "
        "in the United States."
    )
    assert scorer.has_explicit_no_sponsor(description) is True


def test_vertiv_not_a_position_for_which_sponsorship_will_be_provided_is_explicit():
    description = (
        "Vertiv will only employ those who are legally authorized to work "
        "in the United States. This is not a position for which sponsorship "
        "will be provided."
    )
    assert scorer.has_explicit_no_sponsor(description) is True


def test_eeo_questionnaire_sentence_about_sponsorship_is_not_explicit():
    """問卷句是在問應徵者自己的狀態，不是公司拒絕贊助，不能排除——只能
    靠 has_uncertain_visa_language() 標記提醒，不能直接排除職缺。"""
    description = "Are you authorized to work in the United States without requiring sponsorship now or in the future?"
    assert scorer.has_explicit_no_sponsor(description) is False
    assert scorer.has_uncertain_visa_language("Software Engineer Intern", description) is True


def test_eeo_questionnaire_sentence_without_question_mark_is_not_explicit():
    description = "Do you now or will you in the future require sponsorship for employment authorization"
    assert scorer.has_explicit_no_sponsor(description) is False


# ─── determine_resume() — Dennis 有 AI/SWE/Robotic 三份履歷，寫進 Notion 時
# 自動猜一個預設值，讓他知道這筆大概該投哪一份 ──────────────────────────────

def test_determine_resume_robotics_keyword_wins_even_with_software_wording():
    """Robotics 職缺的 JD 通常也會提到 "software"（命中 SWE track 關鍵字），
    不能讓它搶走 Robotic 判斷。"""
    title = "Robotics Software Engineer Intern"
    description = "Work on ROS2, motion planning, and manipulator control for our robot."
    assert scorer.determine_resume(title, description) == "Robotic"


def test_determine_resume_mle_track_maps_to_ai():
    title = "Machine Learning Engineer Intern"
    description = "Train deep learning models, PyTorch, NLP research."
    assert scorer.determine_resume(title, description) == "AI"


def test_determine_resume_swe_track_maps_to_swe():
    title = "Software Engineer Intern"
    description = "Build backend REST APIs with our platform team."
    assert scorer.determine_resume(title, description) == "SWE"


def test_determine_resume_dse_track_falls_back_to_swe():
    """Dennis 沒有專門的 DSE 履歷，DSE 職缺退回 SWE 版。"""
    title = "Data Science Intern"
    description = "ETL pipelines and business intelligence analytics."
    assert scorer.determine_resume(title, description) == "SWE"
