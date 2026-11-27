"""Company facts from OpenDART: found by name without guessing, written by code, key kept out of everything. Never reaches the network."""
import io
import json
import logging
import zipfile
from datetime import date

import httpx
import pytest

from aiops.core import dart
from aiops.core.dart import Dart, DartError, analyze, fetch_facts, load_corps, normalize, parse_corps, render, resolve

KEY = "k" * 40
TODAY = date(2026, 11, 27)
CORPS = [("00126380", "삼성전자", "SAMSUNG ELECTRONICS CO,.LTD", "005930"), ("01528327", "엘에스아이티씨", "LS ITC CO., LTD", ""),
         ("00258801", "카카오", "Kakao Corp.", "035720"), ("00918444", "카카오", "", ""), ("00000001", "주식회사 가나다", "", ""),
         ("00000002", "가나다라", "", "")]


def corp_zip(corps=CORPS) -> bytes:
    xml = "<result>" + "".join(f"<list><corp_code>{a}</corp_code><corp_name>{b}</corp_name><corp_eng_name>{c}</corp_eng_name><stock_code>{d}</stock_code>"
                                f"<modify_date>20260101</modify_date></list>" for a, b, c, d in corps) + "</result>"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("CORPCODE.xml", xml)
    return buf.getvalue()


COMPANY = {"status": "000", "corp_code": "01528327", "corp_name": "엘에스아이티씨(주)", "corp_name_eng": "LS ITC CO., LTD", "corp_cls": "E", "ceo_nm": "조의제",
           "adres": "서울특별시 용산구  한강대로 92", "hm_url": "www.lsitc.com", "induty_code": "62021", "est_dt": "20210104", "acc_mt": "12"}
LIST = {"status": "000", "total_count": 3, "list": [
    {"report_nm": "대규모기업집단현황공시", "rcept_no": "20261126000001", "rcept_dt": "20261126"},
    {"report_nm": "동일인등출자계열회사와의상품ㆍ용역거래변경", "rcept_no": "20261014000002", "rcept_dt": "20261014"},
    {"report_nm": "동일인등출자계열회사와의상품ㆍ용역거래변경", "rcept_no": "20261014000003", "rcept_dt": "20261014"}]}
EMP = {"status": "000", "list": [
    {"fo_bbm": "DX", "sexdstn": "남", "sm": "999", "avrg_cnwk_sdytrn": "1.0", "jan_salary_am": "-"},
    {"fo_bbm": "성별합계", "sexdstn": "남", "sm": "94,273", "avrg_cnwk_sdytrn": "      14.0", "jan_salary_am": "167,000,000"},
    {"fo_bbm": "성별합계", "sexdstn": "여", "sm": "34,608", "avrg_cnwk_sdytrn": "      13.0", "jan_salary_am": "130,000,000"}]}
FIN = {"status": "000", "list": [
    {"fs_div": "CFS", "account_nm": "매출액", "thstrm_amount": "300,000", "frmtrm_amount": "290,000"},
    {"fs_div": "OFS", "account_nm": "매출액", "thstrm_amount": "111", "frmtrm_amount": "110"},
    {"fs_div": "CFS", "account_nm": "영업이익", "thstrm_amount": "30,000", "frmtrm_amount": "-"},
    {"fs_div": "CFS", "account_nm": "유동자산", "thstrm_amount": "5", "frmtrm_amount": "4"}]}
NO_DATA = {"status": "013", "message": "조회된 데이타가 없습니다."}


class Fake:
    """A DART that answers from a table and remembers every request it got."""

    def __init__(self, **answers):
        self.answers, self.requests = {"corpCode.xml": corp_zip(), "company.json": COMPANY, "list.json": LIST, "empSttus.json": EMP, "fnlttSinglAcnt.json": FIN, **answers}, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        name = request.url.path.rsplit("/", 1)[-1]
        a = self.answers[name]
        if name == "corpCode.xml":
            return httpx.Response(200, content=a if isinstance(a, bytes) else corp_zip())
        if callable(a):
            return a(request)
        return httpx.Response(200, json=a(request) if callable(a) else a)

    def client(self) -> Dart:
        return Dart(KEY, httpx.Client(transport=httpx.MockTransport(self)))


def dart_of(**answers):
    f = Fake(**{"corpCode.xml": corp_zip(), **answers})
    return f, f.client()


# ---- names ----
def test_names_are_compared_without_company_suffixes_case_or_punctuation():
    assert normalize("(주) 가나다") == normalize("가나다 주식회사") == "가나다"
    assert normalize("LS ITC") == normalize("LS ITC CO., LTD") == normalize("ls-itc corp.") == "lsitc"
    assert normalize("㈜카카오") == "카카오" and normalize("Co., Ltd") == ""


def test_a_company_is_found_by_its_english_name_too():
    r = resolve("LS ITC", [list(c) for c in CORPS])
    assert r["status"] == "found" and r["candidates"][0]["corp_code"] == "01528327" and r["candidates"][0]["name"] == "엘에스아이티씨"


def test_one_match_is_used_several_are_offered_and_none_is_reported():
    corps = [list(c) for c in CORPS]
    assert resolve("삼성전자", corps)["status"] == "found"
    amb = resolve("카카오", corps)  # a listed and a non-listed company share the name: never picked for the person
    assert amb["status"] == "ambiguous" and [c["corp_code"] for c in amb["candidates"]] == ["00258801", "00918444"] and amb["candidates"][0]["listed"]
    assert resolve("없는회사", corps) == {"status": "none", "candidates": []} and resolve("", corps)["status"] == "none" and resolve("가나다", corps)["status"] == "found"


def test_the_same_company_matching_by_both_names_is_one_candidate():
    assert resolve("Kakao", [["1", "Kakao", "Kakao Corp", ""]])["status"] == "found"
    assert resolve("Kakao", [["1", "Kakao", "KAKAO", ""]])["status"] == "found"


# ---- the company list ----
def test_the_company_list_is_read_from_the_zip_and_kept_for_a_week(tmp_path):
    f, d = dart_of()
    path = tmp_path / "corps.json"
    assert len(load_corps(d, path, TODAY)) == len(CORPS) and len(f.requests) == 1
    assert len(load_corps(d, path, date(2026, 12, 3))) == len(CORPS) and len(f.requests) == 1  # six days: from the file
    load_corps(d, path, date(2026, 12, 4))
    assert len(f.requests) == 2  # seven days: fetched again


def test_a_failed_refresh_uses_the_old_list_and_with_no_list_says_why(tmp_path):
    path = tmp_path / "corps.json"
    load_corps(dart_of()[1], path, TODAY)
    _, bad = dart_of(**{"corpCode.xml": b"<result><status>020</status></result>"})
    assert len(load_corps(bad, path, date(2026, 12, 20))) == len(CORPS)
    with pytest.raises(DartError, match="한도"):
        load_corps(bad, tmp_path / "none.json", TODAY)


def test_an_error_answer_instead_of_the_zip_is_explained():
    with pytest.raises(DartError, match="등록되지 않은 인증키"):
        parse_corps(b"<result><status>010</status><message>x</message></result>")
    with pytest.raises(DartError):
        parse_corps(b"not a zip")


# ---- the facts and the text ----
def test_a_found_company_becomes_a_text_with_the_api_values_as_they_are(tmp_path):
    _, d = dart_of()
    out = analyze("LS ITC", dart=d, cache_path=tmp_path / "c.json", today=TODAY)
    t = out["text"]
    assert out["status"] == "found" and out["meta"]["corp_code"] == "01528327" and out["meta"]["sections"] == {"company": True, "disclosures": True, "employees": True, "financials": True, "business": False}
    for s in ("엘에스아이티씨(주) (LS ITC CO., LTD)", "구분: 비상장(기타 법인)", "대표자: 조의제", "설립일: 2021-01-04", "결산월: 12월", "업종코드(KSIC): 62021", "주소: 서울특별시 용산구 한강대로 92", "홈페이지: www.lsitc.com"):
        assert s in t
    assert "모델이 쓴 글이 아닙니다" in t and "2026-11-27" in t


def test_disclosures_are_grouped_by_kind_with_the_latest_original_linked():
    t = render({"company": COMPANY, "disclosures": LIST, "employees": None, "financials": None}, TODAY)
    assert "2026-10-14 동일인등출자계열회사와의상품ㆍ용역거래변경 (2건) 원문: https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261014000003" in t
    assert t.index("대규모기업집단현황공시") < t.index("동일인등출자")  # newest kind first


def test_padded_titles_are_one_kind_and_the_heading_says_how_far_back_the_list_really_reaches():
    rows = [{"report_nm": "최대주주등소유주식변동신고서      ", "rcept_no": "1", "rcept_dt": "20261113"}, {"report_nm": "최대주주등소유주식변동신고서", "rcept_no": "2", "rcept_dt": "20261101"}]
    t = render({"company": COMPANY, "disclosures": {"list": rows}, "employees": None, "financials": None}, TODAY)
    assert "최대주주등소유주식변동신고서 (2건)" in t and "가장 최근 2건" in t


def test_staff_and_finance_use_the_total_rows_and_the_consolidated_statements():
    t = render({"company": COMPANY, "disclosures": None, "employees": {"year": 2025, "rows": EMP["list"]}, "financials": {"year": 2025, "rows": FIN["list"]}}, TODAY)
    assert "직원 수: 합계 128,881명 (남 94,273 · 여 34,608)" in t  # the department row (999) is not counted
    assert "평균 근속연수: 남 14.0년 · 여 13.0년" in t and "1인 평균 급여액: 남 167,000,000원 · 여 130,000,000원" in t
    assert "연결재무제표" in t and "매출액: 300,000원 (전기 290,000원)" in t and "영업이익: 30,000원 (전기 -)" in t
    assert "111" not in t and "유동자산" not in t  # the separate statements and accounts that were not asked for stay out
    assert "조회되지 않은 것: 최근 1년 공시" in t


def test_what_dart_has_no_data_on_is_said_so_not_filled_in(tmp_path):
    _, d = dart_of(**{"list.json": NO_DATA, "empSttus.json": NO_DATA, "fnlttSinglAcnt.json": NO_DATA})
    out = analyze("LS ITC", dart=d, cache_path=tmp_path / "c.json", today=TODAY)
    assert "조회되지 않은 것: 최근 1년 공시, 직원 현황, 재무 요약" in out["text"] and out["meta"]["sections"] == {"company": True, "disclosures": False, "employees": False, "financials": False, "business": False}
    assert "- 직원 수" not in out["text"] and "재무 요약 (20" not in out["text"] and "- 매출액" not in out["text"]


def test_the_report_year_is_last_year_else_the_year_before():
    seen = []

    def emp(request):
        seen.append(request.url.params["bsns_year"])
        return httpx.Response(200, json=NO_DATA if request.url.params["bsns_year"] == "2025" else EMP)

    _, d = dart_of(**{"empSttus.json": emp})
    assert fetch_facts(d, "01528327", TODAY)["employees"]["year"] == 2024 and seen == ["2025", "2024"]


def test_ambiguity_and_absence_return_candidates_not_text(tmp_path):
    f, d = dart_of()
    amb = analyze("카카오", dart=d, cache_path=tmp_path / "c.json", today=TODAY)
    assert amb["status"] == "ambiguous" and amb["text"] == "" and len(amb["candidates"]) == 2
    assert analyze("없는회사", dart=d, cache_path=tmp_path / "c.json", today=TODAY)["status"] == "none"
    assert not any("company.json" in str(r.url) for r in f.requests)  # nothing was fetched for a company nobody chose


def test_a_persons_choice_among_candidates_is_used_and_must_be_on_the_list(tmp_path):
    f, d = dart_of()
    out = analyze("카카오", dart=d, cache_path=tmp_path / "c.json", today=TODAY, corp_code="00918444")
    assert out["status"] == "found" and out["meta"]["corp_code"] == "00918444"
    assert [r.url.params["corp_code"] for r in f.requests if "company.json" in str(r.url)] == ["00918444"]
    with pytest.raises(DartError, match="목록에 없습니다"):
        analyze("카카오", dart=d, cache_path=tmp_path / "c.json", today=TODAY, corp_code="99999999")


def test_a_corp_code_that_is_not_eight_digits_never_reaches_a_request():
    f, d = dart_of()
    for bad in ("../x", "1234567", "0012638a", ""):
        with pytest.raises(DartError):
            fetch_facts(d, bad, TODAY)
    assert f.requests == []


# ---- the key and the host ----
def test_only_the_dart_host_is_ever_called_and_odd_paths_are_refused():
    f, d = dart_of()
    for bad in ("https://evil.example/x.json", "//evil.example/x.json", "../company.json", "/company.json", "company.json/../x.json", "a b.json"):
        with pytest.raises(DartError):
            d.get(bad)
    assert f.requests == []
    d.get("company.json", corp_code="01528327")
    assert {r.url.host for r in f.requests} == {"opendart.fss.or.kr"} and all(r.url.scheme == "https" for r in f.requests)


def test_a_missing_key_is_refused_before_any_request():
    for k in ("", "   ", None):
        with pytest.raises(DartError, match="DART_API_KEY"):
            Dart(k)


def test_the_key_is_in_no_text_meta_or_error(tmp_path):
    f, d = dart_of()
    out = analyze("LS ITC", dart=d, cache_path=tmp_path / "c.json", today=TODAY)
    assert KEY not in json.dumps(out, ensure_ascii=False) and KEY not in (tmp_path / "c.json").read_text(encoding="utf-8")

    def boom(request):
        raise httpx.ConnectError(f"cannot reach {request.url}")  # a transport error that carries the address, and so the key

    for answers in ({"company.json": boom}, {"company.json": {"status": "010"}}, {"company.json": lambda r: httpx.Response(500, text=str(r.url))}):
        _, d2 = dart_of(**answers)
        with pytest.raises(DartError) as e:
            fetch_facts(d2, "01528327", TODAY)
        assert KEY not in str(e.value) and KEY not in repr(e.value) and e.value.__cause__ is None
        assert KEY not in str(e.value.__context__ or "")  # nor in the error it was raised from (it shows in tracebacks and logs)


def test_http_request_logging_is_turned_down_because_it_would_print_the_key():
    assert logging.getLogger("httpx").level == logging.WARNING  # set on that logger itself: the root logger of a running server may be at INFO


def test_dart_answers_that_are_errors_are_told_in_words():
    for code, word in (("010", "등록되지 않은 인증키"), ("020", "요청 한도"), ("800", "점검"), ("777", "오류 코드 777")):
        _, d = dart_of(**{"company.json": {"status": code}})
        with pytest.raises(DartError, match=word):
            fetch_facts(d, "01528327", TODAY)
    _, d = dart_of(**{"company.json": NO_DATA})
    with pytest.raises(DartError, match="정보가 없습니다"):
        fetch_facts(d, "01528327", TODAY)
    f, d = dart_of(**{"company.json": lambda r: httpx.Response(200, text="<html>")})
    with pytest.raises(DartError, match="응답을 읽지 못했습니다"):
        fetch_facts(d, "01528327", TODAY)
    f, d = dart_of(**{"company.json": lambda r: httpx.Response(302, headers={"location": "https://evil.example/"})})
    with pytest.raises(DartError, match="HTTP 302"):  # a redirect is not followed to another host
        fetch_facts(d, "01528327", TODAY)
    assert {r.url.host for r in f.requests} == {"opendart.fss.or.kr"}


# ---- the business report ----
REPORT_XML = """<DOCUMENT><BODY>
<SECTION-1><TITLE ATOC="Y">I. 회사의 개요</TITLE><P>개요는 여기 나오지 않는다.</P></SECTION-1>
<SECTION-1 ACLASS="MANDATORY"><TITLE ATOC="Y" ENG="II. Business Description">II. 사업의 내용</TITLE><P USERMARK="F-16 B"></P>
<SECTION-2><TITLE ATOC="Y">1. 사업의 개요</TITLE><P></P><P>당사는 전자 제품을 만드는 회사입니다.&lt;참고&gt;</P>
<TABLE-GROUP><TABLE><TR><TD>표 안의 숫자 999</TD></TR></TABLE></TABLE-GROUP>
<P>DX 부문은 <SPAN>TV와 냉장고</SPAN>를 생산합니다.</P></SECTION-2>
<SECTION-2><TITLE ATOC="Y">2. 주요 제품 및 서비스</TITLE><P>주요 제품은 반도체입니다.</P></SECTION-2>
<SECTION-2><TITLE ATOC="Y">3. 원재료 및 생산설비</TITLE><P>원재료 이야기는 뺀다.</P></SECTION-2>
</SECTION-1>
<SECTION-1><TITLE ATOC="Y">III. 재무에 관한 사항</TITLE><P>재무 이야기도 뺀다.</P></SECTION-1></BODY></DOCUMENT>"""


def report_zip(xml=REPORT_XML, rcept="20260310002820") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"{rcept}.xml", xml)
        z.writestr(f"{rcept}_00760.xml", "<x>첨부</x>")
    return buf.getvalue()


def a001_list(request):
    assert request.url.params["pblntf_detail_ty"] == "A001"
    return httpx.Response(200, json={"status": "000", "list": [
        {"report_nm": "사업보고서 (2024.12)", "rcept_no": "20250311001085", "rcept_dt": "20250311"},
        {"report_nm": "사업보고서 (2025.12)", "rcept_no": "20260310002820", "rcept_dt": "20260310"},
        {"report_nm": "감사보고서", "rcept_no": "20260311000001", "rcept_dt": "20260311"}]})


def test_the_business_description_is_the_narrative_of_part_two_without_tables_or_later_subsections():
    text, cut = dart.business_text(REPORT_XML)
    assert cut is False
    assert text.splitlines() == ["1. 사업의 개요", "당사는 전자 제품을 만드는 회사입니다.<참고>", "DX 부문은 TV와 냉장고를 생산합니다.", "2. 주요 제품 및 서비스", "주요 제품은 반도체입니다."]
    for left_out in ("999", "개요는 여기", "원재료", "재무 이야기"):
        assert left_out not in text
    assert dart.business_text("<DOCUMENT><TITLE>I. 회사의 개요</TITLE></DOCUMENT>") == ("", False)


def test_a_long_description_is_cut_at_a_line_and_says_so():
    xml = "<TITLE>II. 사업의 내용</TITLE>" + "".join(f"<P>문장 {i} " + "가" * 40 + "</P>" for i in range(30))
    text, cut = dart.business_text(xml, limit=300)
    assert cut is True and text.endswith("(이하 생략)") and len(text) < 340 and text.splitlines()[-2].startswith("문장")


def test_the_latest_business_report_is_downloaded_and_its_description_kept():
    seen = []

    def document(request):
        seen.append(request.url.params["rcept_no"])
        return httpx.Response(200, content=report_zip())

    f, d = dart_of(**{"list.json": a001_list, "document.xml": document})
    b = dart.fetch_business(d, "00126380", TODAY)
    assert seen == ["20260310002820"] and b["report"] == "사업보고서 (2025.12)" and "TV와 냉장고" in b["text"] and b["cut"] is False  # the newest one; the audit report is not a business report
    assert {r.url.host for r in f.requests} == {"opendart.fss.or.kr"}


def test_a_company_with_no_business_report_or_no_such_part_or_a_broken_download_has_none(tmp_path):
    empty = lambda request: httpx.Response(200, json={"status": "013"})
    assert dart.fetch_business(dart_of(**{"list.json": empty})[1], "00126380", TODAY) is None
    no_part = lambda request: httpx.Response(200, content=report_zip("<DOCUMENT><TITLE>I. 회사의 개요</TITLE></DOCUMENT>"))
    assert dart.fetch_business(dart_of(**{"list.json": a001_list, "document.xml": no_part})[1], "00126380", TODAY) is None
    broken = lambda request: httpx.Response(200, content=b"<result><status>020</status></result>")
    with pytest.raises(DartError, match="한도"):
        dart.fetch_business(dart_of(**{"list.json": a001_list, "document.xml": broken})[1], "00126380", TODAY)
    # ...which does not take the company facts down with it
    f, d = dart_of(**{"list.json": lambda r: a001_list(r) if r.url.params.get("pblntf_detail_ty") else httpx.Response(200, json=LIST), "document.xml": broken})
    out = analyze("LS ITC", dart=d, cache_path=tmp_path / "c.json", today=TODAY)
    assert out["status"] == "found" and out["meta"]["business"] is None and out["meta"]["sections"]["business"] is False and "대표자: 조의제" in out["text"]


def test_the_description_goes_into_the_meta_and_the_saved_copy_not_into_the_facts_text(tmp_path):
    ok = lambda r: a001_list(r) if r.url.params.get("pblntf_detail_ty") else httpx.Response(200, json=LIST)
    _, d = dart_of(**{"list.json": ok, "document.xml": lambda r: httpx.Response(200, content=report_zip())})
    out = analyze("LS ITC", dart=d, cache_path=tmp_path / "c.json", today=TODAY)
    assert out["meta"]["sections"]["business"] is True and "TV와 냉장고" in out["meta"]["business"]["text"] and "TV와 냉장고" not in out["text"]
    saved = dart.file_text(out)
    assert saved.startswith(out["text"]) and "[사업보고서 (2025.12) 발췌 — II. 사업의 내용]" in saved and "TV와 냉장고" in saved
    assert dart.file_text({"text": "x", "meta": {}}) == "x"
