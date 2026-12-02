"""Company facts from OpenDART (the Financial Supervisory Service's disclosure system), fetched by code and written in a fixed format.

No model is involved: the text is what the API answered, field by field, so nothing in it can be invented and it costs nothing.
What this module is careful about:

- it never guesses a company: one match by name (Korean or English) is used, several are offered to a person, none is reported
- a company the system has no data on is said to have none (non-listed companies file no business report: no staff or finance figures)
- the key lives in the environment only and appears in no text, record, error or log (DART takes it in the query string, so the
  HTTP client's own request logging is turned down and a failed request is reported without its address)
- only `opendart.fss.or.kr` is ever called
"""
from __future__ import annotations

import html
import io
import time
import json
import logging
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, timedelta
from pathlib import Path

import httpx

logging.getLogger("httpx").setLevel(logging.WARNING)  # httpx logs every request address at INFO; the key is in it

HOST = "opendart.fss.or.kr"
BASE = f"https://{HOST}/api/"
CACHE_DAYS = 7
DISCLOSURE_DAYS = 365
MAX_DISCLOSURE_KINDS = 8
CLASSES = {"Y": "유가증권시장 상장", "K": "코스닥 상장", "N": "코넥스 상장", "E": "비상장(기타 법인)"}
ACCOUNTS = ("매출액", "영업이익", "당기순이익(손실)", "자산총계", "부채총계", "자본총계")
STATUS_TEXT = {"010": "등록되지 않은 인증키입니다", "011": "사용할 수 없는 인증키입니다", "012": "허용되지 않은 IP입니다", "020": "요청 한도를 넘었습니다 (하루 사용량)",
               "100": "요청 값이 올바르지 않습니다", "800": "DART가 점검 중입니다", "900": "DART 내부 오류입니다"}


class DartError(ValueError):
    """Something a person can read and act on. Never contains the key or a request address."""


class Dart:
    """The API, with the key held inside. `client` is injectable so tests never reach the network."""

    def __init__(self, key: str, client: httpx.Client | None = None):
        if not key or not key.strip():
            raise DartError("DART 인증키가 없습니다 (backend/.env 에 DART_API_KEY 를 넣어 주세요)")
        self._key = key.strip()
        self._client = client or httpx.Client(timeout=30)
        self.calls: list[dict] = []  # what was asked and what came back, in order (never the key): the trace a person reads to see what DART was really asked

    def get(self, path: str, **params) -> httpx.Response:
        if "://" in path or path.startswith(("/", ".")) or ".." in path or not re.fullmatch(r"[A-Za-z]+\.(json|xml)", path):
            raise DartError("허용되지 않은 DART 주소입니다")
        r = None
        call = {"path": path, "params": {k: str(v) for k, v in params.items()}, "http": None, "bytes": 0, "ms": 0, "result": ""}
        self.calls.append(call)
        t0 = time.perf_counter()
        try:
            r = self._client.get(BASE + path, params={"crtfc_key": self._key, **params})
        except httpx.HTTPError:
            pass  # raised below, outside this block: the original error carries the address (and so the key) and must not stay attached as its context
        call["ms"] = int((time.perf_counter() - t0) * 1000)
        if r is None:
            call["result"] = "연결 실패"
            raise DartError("DART에 연결하지 못했습니다")
        call.update(http=r.status_code, bytes=len(r.content))
        if r.status_code != 200:
            call["result"] = f"오류 (HTTP {r.status_code})"
            raise DartError(f"DART가 오류를 돌려줬습니다 (HTTP {r.status_code})")
        call["result"] = "받음"
        return r

    def json(self, path: str, **params) -> dict | None:
        """The answer, or None when DART says it has no data ('013')."""
        r = self.get(path, **params)
        try:
            j = r.json()
        except ValueError:
            raise DartError("DART의 응답을 읽지 못했습니다") from None
        code = str(j.get("status", ""))
        call = self.calls[-1]
        if code == "000":
            n = len(j["list"]) if isinstance(j.get("list"), list) else None
            call["result"] = f"있음 ({n}건)" if n is not None else "있음"
            return j
        if code == "013":
            call["result"] = "데이터 없음 (013)"
            return None
        call["result"] = f"오류 {code}: {STATUS_TEXT.get(code, '')}".strip(": ")
        raise DartError(f"DART: {STATUS_TEXT.get(code, '오류 코드 ' + code)}")


# ---- finding the company ----
_SUFFIX = re.compile(r"\b(co|corp|corporation|company|ltd|limited|inc|incorporated)\b")


def normalize(name: str) -> str:
    """A name the way companies are compared: no '(주)' / 'Co., Ltd', no case, no spaces or punctuation."""
    s = unicodedata.normalize("NFKC", name or "").lower().replace("(주)", "").replace("주식회사", "")
    return re.sub(r"[^0-9a-z가-힣]", "", _SUFFIX.sub("", s))


def parse_corps(content: bytes) -> list[list[str]]:
    """[[corp_code, name, english name, stock code], ...] from the zip DART serves; an error answer comes back as xml, not a zip."""
    try:
        z = zipfile.ZipFile(io.BytesIO(content))
        root = ET.fromstring(z.read(z.namelist()[0]))
    except (zipfile.BadZipFile, ET.ParseError, IndexError):
        raise _zip_error(content) from None
    out = [[(e.findtext("corp_code") or "").strip(), (e.findtext("corp_name") or "").strip(), (e.findtext("corp_eng_name") or "").strip(),
            (e.findtext("stock_code") or "").strip()] for e in root.iter("list")]
    if not out:
        raise DartError("DART의 회사 목록이 비어 있습니다")
    return out


def load_corps(dart: Dart, cache_path: Path, today: date) -> list[list[str]]:
    """The list of every company DART knows, kept in a local file for a week (it is a 3.6MB download). A failed refresh falls back to the old file."""
    cached = None
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if (today - date.fromisoformat(cached["fetched"])).days < CACHE_DAYS:
            return cached["corps"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        corps = parse_corps(dart.get("corpCode.xml").content)
    except DartError:
        if cached and cached.get("corps"):
            return cached["corps"]
        raise
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps({"fetched": today.isoformat(), "corps": corps}, ensure_ascii=False), encoding="utf-8")
    return corps


def candidate(c: list[str]) -> dict:
    return {"corp_code": c[0], "name": c[1], "eng_name": c[2], "stock_code": c[3], "listed": bool(c[3])}


def resolve(name: str, corps: list[list[str]]) -> dict:
    """{"status": "found" | "ambiguous" | "none", "candidates": [...]}. Found only when exactly ONE company matches (by its Korean or English name);
    several, e.g. a listed and a non-listed company with the same name, are for a person to choose from (listed first)."""
    q = normalize(name)
    if not q:
        return {"status": "none", "candidates": []}
    hits = [c for c in corps if normalize(c[1]) == q or (c[2] and normalize(c[2]) == q)]  # one entry matching by both names is still one company
    hits.sort(key=lambda c: (not c[3], c[1]))
    return {"status": "found" if len(hits) == 1 else "ambiguous" if hits else "none", "candidates": [candidate(c) for c in hits]}


# ---- the facts ----
def fetch_facts(dart: Dart, corp_code: str, today: date) -> dict:
    """What DART has on one company. A part it has no data for is None."""
    if not re.fullmatch(r"\d{8}", corp_code or ""):
        raise DartError("고유번호가 올바르지 않습니다")
    company = dart.json("company.json", corp_code=corp_code)
    if not company:
        raise DartError("DART에 이 회사의 정보가 없습니다")
    disclosures = dart.json("list.json", corp_code=corp_code, bgn_de=(today - timedelta(days=DISCLOSURE_DAYS)).strftime("%Y%m%d"),
                            end_de=today.strftime("%Y%m%d"), page_count=100)
    out = {"company": company, "disclosures": disclosures, "employees": None, "financials": None}
    for key, path in (("employees", "empSttus.json"), ("financials", "fnlttSinglAcnt.json")):
        for year in (today.year - 1, today.year - 2):  # the last business report filed: last year's, else the year before
            j = dart.json(path, corp_code=corp_code, bsns_year=str(year), reprt_code="11011")
            if j and j.get("list"):
                out[key] = {"year": year, "rows": j["list"]}
                break
    return out


BUSINESS_CHARS = 6000
MAX_REPORT_BYTES = 60 * 1024 * 1024  # a business report is a few MB of xml; far beyond that is not worth reading
_TABLE = re.compile(r"<TABLE-GROUP.*?</TABLE-GROUP>|<TABLE\b.*?</TABLE>", re.S)
_ROMAN_TITLE = re.compile(r"<TITLE[^>]*>\s*([IVX]+)\.\s*([^<]*)</TITLE>")


def business_text(xml: str, limit: int = BUSINESS_CHARS) -> tuple[str, bool]:
    """The narrative of 'II. 사업의 내용' in a business report (the overview and the main products and services), as plain text:
    -> (text, cut). Tables are left out (their figures are in the finance part), '3.' and later subsections too. ('', False) if the report has no such part."""
    start = next((m for m in _ROMAN_TITLE.finditer(xml) if m.group(1) == "II" and "사업의내용" in m.group(2).replace(" ", "")), None)
    if not start:
        return "", False
    body = xml[start.end():]
    end = re.search(r"<TITLE[^>]*>\s*(?:III\.|3\.)", body)  # the next part, or the third subsection (raw materials, facilities: not a story to tell)
    body = _TABLE.sub("", body[: end.start()] if end else body)
    body = re.sub(r"</P>|<BR\s*/?>|</TITLE>", "\n", body)
    lines = [" ".join(html.unescape(re.sub(r"<[^>]+>", "", ln)).split()) for ln in body.splitlines()]  # a tag inside a sentence leaves no gap in it
    text = "\n".join(ln for ln in lines if ln)
    if len(text) <= limit:
        return text, False
    cut = text[:limit].rsplit("\n", 1)[0] if "\n" in text[:limit] else text[:limit]
    return cut + "\n(이하 생략)", True


def _zip_error(content: bytes) -> DartError:
    m = re.search(rb"<status>(\d+)</status>", content)
    return DartError(f"DART: {STATUS_TEXT.get(m.group(1).decode(), '내려받은 파일을 읽지 못했습니다')}" if m else "DART에서 내려받은 파일을 읽지 못했습니다")


def fetch_business(dart: Dart, corp_code: str, today: date) -> dict | None:
    """The latest business report's description of what the company does -> {"report", "rcept_no", "text", "cut"}, or None when the company
    files no business report (non-listed companies mostly) or the report has no such part."""
    j = dart.json("list.json", corp_code=corp_code, bgn_de=(today - timedelta(days=800)).strftime("%Y%m%d"), end_de=today.strftime("%Y%m%d"),
                  pblntf_detail_ty="A001", page_count=10)
    rows = [r for r in (j or {}).get("list", []) if "사업보고서" in r.get("report_nm", "")]
    if not rows:
        return None
    latest = max(rows, key=lambda r: (r["rcept_dt"], r["rcept_no"]))
    content = dart.get("document.xml", rcept_no=latest["rcept_no"]).content
    if len(content) > MAX_REPORT_BYTES:
        return None
    try:
        z = zipfile.ZipFile(io.BytesIO(content))
        names = z.namelist()
        main = f"{latest['rcept_no']}.xml" if f"{latest['rcept_no']}.xml" in names else max(z.infolist(), key=lambda i: i.file_size).filename
        xml = z.read(main).decode("utf-8", "replace")
    except (zipfile.BadZipFile, ValueError):
        raise _zip_error(content) from None
    text, cut = business_text(xml)
    return {"report": latest["report_nm"], "rcept_no": latest["rcept_no"], "text": text, "cut": cut} if text else None


def _day(s: str) -> str:
    return f"{s[:4]}-{s[4:6]}-{s[6:]}" if re.fullmatch(r"\d{8}", s or "") else (s or "")


def _num(s: str) -> int:
    d = re.sub(r"[^0-9]", "", s or "")
    return int(d) if d else 0


def _won(s: str) -> str:
    s = (s or "").strip()
    return f"{s}원" if re.search(r"\d", s) else s


def render(facts: dict, today: date) -> str:
    """The facts as text, in a fixed format. Values are the API's own; the only thing computed is the staff total (men + women)."""
    c = facts["company"]
    lines = [f"[기업 공시 정보 — 금융감독원 OpenDART 조회 {today.isoformat()}]",
             "이 글은 OpenDART의 응답을 코드가 그대로 옮긴 것입니다 (모델이 쓴 글이 아닙니다).", "",
             f"회사명: {c.get('corp_name', '')}" + (f" ({c['corp_name_eng']})" if c.get("corp_name_eng") else ""),
             f"구분: {CLASSES.get(c.get('corp_cls', ''), c.get('corp_cls', ''))}"]
    for label, key, fmt in (("대표자", "ceo_nm", str), ("설립일", "est_dt", _day), ("결산월", "acc_mt", lambda v: f"{v}월" if v else ""), ("업종코드(KSIC)", "induty_code", str),
                            ("주소", "adres", lambda v: re.sub(r"\s+", " ", v)), ("홈페이지", "hm_url", str)):
        v = fmt((c.get(key) or "").strip())
        if v:
            lines.append(f"{label}: {v}")
    missing = []
    rows = (facts["disclosures"] or {}).get("list") or []
    if rows:
        groups: dict[str, list[dict]] = {}
        for r in rows:
            groups.setdefault(re.sub(r"\s+", " ", r["report_nm"]).strip(), []).append(r)  # DART pads some titles with spaces
        kinds = sorted(groups.items(), key=lambda kv: max(x["rcept_dt"] for x in kv[1]), reverse=True)[:MAX_DISCLOSURE_KINDS]
        lines += ["", f"최근 공시 (최근 1년 중 가장 최근 {len(rows)}건을 종류별로):"]  # at most 100 are asked for: a busy company's list does not reach back a year
        for name, g in kinds:
            latest = max(g, key=lambda x: (x["rcept_dt"], x["rcept_no"]))  # the same day: the later filing
            lines.append(f"- {_day(latest['rcept_dt'])} {name} ({len(g)}건) 원문: https://dart.fss.or.kr/dsaf001/main.do?rcpNo={latest['rcept_no']}")
    else:
        missing.append("최근 1년 공시")
    emp = facts["employees"]
    total_rows = [r for r in (emp["rows"] if emp else []) if r.get("fo_bbm") == "성별합계"]
    if total_rows:
        by = {r["sexdstn"]: r for r in total_rows}
        total = sum(_num(r.get("sm", "")) for r in total_rows)
        lines += ["", f"직원 현황 ({emp['year']} 사업보고서):", f"- 직원 수: 합계 {total:,}명 (" + " · ".join(f"{s} {by[s].get('sm', '').strip()}" for s in ("남", "여") if s in by) + ")"]
        for label, key, unit in (("평균 근속연수", "avrg_cnwk_sdytrn", "년"), ("1인 평균 급여액", "jan_salary_am", "원")):
            vals = [f"{s} {(by[s].get(key) or '').strip()}{unit}" for s in ("남", "여") if s in by and re.search(r"\d", by[s].get(key) or "")]
            if vals:
                lines.append(f"- {label}: " + " · ".join(vals))
    else:
        missing.append("직원 현황")
    fin = facts["financials"]
    if fin:
        div = "CFS" if any(r["fs_div"] == "CFS" for r in fin["rows"]) else "OFS"
        got = {r["account_nm"]: r for r in fin["rows"] if r["fs_div"] == div}
        shown = [a for a in ACCOUNTS if a in got]
        if shown:
            lines += ["", f"재무 요약 ({fin['year']} 사업보고서, {'연결' if div == 'CFS' else '별도'}재무제표):"]
            lines += [f"- {a}: {_won(got[a].get('thstrm_amount', ''))} (전기 {_won(got[a].get('frmtrm_amount', ''))})" for a in shown]
        else:
            missing.append("재무 요약")
    else:
        missing.append("재무 요약")
    if missing:
        lines += ["", "조회되지 않은 것: " + ", ".join(missing) + " (사업보고서를 제출하지 않는 법인은 이런 공시가 없습니다)"]
    return "\n".join(lines)


def save_report(folder: Path, meta: dict, text: str) -> str:
    """A readable copy of the analysis as a markdown file -> its path ('' if it could not be written: the analysis itself is kept regardless).
    The name is built from the company's name and code with everything else removed, so no company name can point outside the folder."""
    safe = re.sub(r"[^0-9A-Za-z가-힣]+", "_", meta.get("corp_name", "")).strip("_")[:40] or "company"
    path = folder / f"{safe}_{meta['corp_code']}.md"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
    except OSError:
        return ""
    return str(path)


def analyze(name: str, *, dart: Dart, cache_path: Path, today: date, corp_code: str = "") -> dict:
    """-> {"status": "found" | "ambiguous" | "none", "candidates": [...], "text": ..., "meta": {...}}. text/meta only when found.
    `corp_code` is a person's choice among the candidates (it must be a company on DART's list)."""
    start = len(dart.calls)
    corps = load_corps(dart, cache_path, today)
    listed_from = "DART에서 내려받음" if any(c["path"] == "corpCode.xml" for c in dart.calls[start:]) else "저장해 둔 목록 사용 (1주일마다 새로 받음)"
    if corp_code:
        chosen = next((c for c in corps if c[0] == corp_code), None)
        if not chosen:
            raise DartError("고른 회사가 DART 목록에 없습니다")
        res = {"status": "found", "candidates": [candidate(chosen)]}
    else:
        res = resolve(name, corps)
    trace = {"kind": "dart", "query": name, "chosen_by": "사람이 후보 중에서 고름" if corp_code else "이름이 정확히 하나와 일치", "corps": {"count": len(corps), "source": listed_from},
             "status": res["status"], "candidates": res["candidates"][:10], "calls": []}
    if res["status"] != "found":
        trace["calls"] = list(dart.calls[start:])
        return {**res, "text": "", "meta": {}, "trace": trace}
    cand = res["candidates"][0]
    facts = fetch_facts(dart, cand["corp_code"], today)
    try:  # the description of the business is a help: the facts above stand without it
        business = fetch_business(dart, cand["corp_code"], today)
    except DartError:
        business = None
    sections = {"company": True, "disclosures": bool((facts["disclosures"] or {}).get("list")), "employees": bool(facts["employees"]), "financials": bool(facts["financials"]),
                "business": bool(business)}
    trace = {**trace, "calls": list(dart.calls[start:]), "sections": sections, "chosen": cand}
    return {**res, "text": render(facts, today), "trace": trace,
            "meta": {"corp_code": cand["corp_code"], "corp_name": facts["company"].get("corp_name", ""), "queried": today.isoformat(), "sections": sections, "business": business,
                     "trace": trace}}


def file_text(out: dict) -> str:
    """What the saved copy contains: the facts, then the excerpt of the business report (so a person can read both in one place)."""
    b = out["meta"].get("business")
    return out["text"] + (f"\n\n[{b['report']} 발췌 — II. 사업의 내용]\n{b['text']}" if b else "")
