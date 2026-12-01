"""Reading a posting from a link: any public site, never an internal address; text when there is text, pictures when the posting is a picture."""
import httpx
import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core import linkread as lr
from aiops.core.linkread import LinkError

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40_000  # big enough to be a posting, and a picture by its own bytes
TINY = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200  # a logo
POSTING = "담당업무 " + "백엔드 개발 및 운영 업무를 수행합니다. " * 30


def resolver(table=None):
    table = table or {}

    def f(host, port, proto=None):
        ip = table.get(host, "93.184.216.34")
        return [(2, 1, 6, "", (ip, port))]
    return f


def site(pages):
    """pages: {url: (status, content-type, bytes | str, extra headers)} -> an httpx client that never touches the network, remembering what it was asked."""
    seen = []

    def handler(request: httpx.Request):
        seen.append(request)
        got = pages.get(str(request.url))
        if got is None:
            return httpx.Response(404, content=b"no")
        status, ctype, body, *rest = got
        headers = {"content-type": ctype, **(rest[0] if rest else {})}
        return httpx.Response(status, headers=headers, content=body.encode("utf-8") if isinstance(body, str) else body)
    c = httpx.Client(transport=httpx.MockTransport(handler))
    c.seen = seen
    return c


def html(body, title="공고", head=""):
    return (200, "text/html; charset=utf-8", f"<html><head><title>{title}</title>{head}</head><body>{body}</body></html>")


# ---- what is refused: addresses, not sites ----
@pytest.mark.parametrize("url,why", [
    ("", "비어 있거나"), ("ftp://a.example/x", "http 또는 https"), ("file:///etc/passwd", "http 또는 https"), ("javascript:alert(1)", "http 또는 https"),
    ("https://user:pw@a.example/", "아이디"), ("https://a.example:8080/", "포트"), ("https://a.example:22/", "포트"), ("https:///x", "사이트 주소"),
    ("https://a.example:99999/", "포트 번호"), ("https://" + "a" * 2100 + ".example/", "너무 깁니다"),
])
def test_a_link_that_is_not_plain_http_to_a_site_is_refused(url, why):
    with pytest.raises(LinkError, match=why):
        lr.check_url(url, resolver())


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "172.16.4.4", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1", "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "::ffff:10.1.1.1"])
def test_a_name_that_leads_to_an_internal_address_is_refused(ip):
    with pytest.raises(LinkError, match="공개 인터넷 주소가 아니어서"):
        lr.check_url("https://jobs.example/p/1", resolver({"jobs.example": ip}))


def test_one_internal_address_among_public_ones_is_enough_to_refuse():
    def mixed(host, port, proto=None):
        return [(2, 1, 6, "", ("93.184.216.34", port)), (2, 1, 6, "", ("10.0.0.9", port))]
    with pytest.raises(LinkError, match="공개 인터넷 주소가 아니어서"):
        lr.check_url("https://jobs.example/", mixed)


def test_an_address_written_as_a_number_is_judged_like_any_other():
    with pytest.raises(LinkError):
        lr.check_url("http://127.0.0.1/admin", socket_resolver := __import__("socket").getaddrinfo)
    with pytest.raises(LinkError):
        lr.check_url("http://[::1]/admin", __import__("socket").getaddrinfo)
    with pytest.raises(LinkError):
        lr.check_url("http://localhost/admin", __import__("socket").getaddrinfo)


def test_a_site_that_does_not_exist_is_said_so():
    def nothing(host, port, proto=None):
        raise OSError("no such host")
    with pytest.raises(LinkError, match="사이트를 찾지 못했습니다"):
        lr.check_url("https://nowhere.example/", nothing)


def test_any_public_site_is_accepted_there_is_no_list():
    for host in ("catch.co.kr", "www.saramin.co.kr", "any-company.example.org", "jobs.some-startup.io"):
        assert lr.check_url(f"https://{host}/x", resolver()) == f"https://{host}/x"
    assert lr.check_url("http://a.example:80/x", resolver()) and lr.check_url("https://a.example:443/x", resolver())


# ---- reading ----
def test_a_page_with_a_posting_in_it_is_read_as_text_and_its_scripts_and_styles_are_not():
    c = site({"https://a.example/p/1": html(f"<script>var secret=1</script><style>.x{{}}</style><h1>백엔드 개발자 모집</h1><p>{POSTING}</p><ul><li>Java</li><li>SQL</li></ul>", "A사 채용")})
    out = lr.read("https://a.example/p/1", client=c, resolver=resolver())
    assert out["kind"] == "text" and out["title"] == "A사 채용" and out["images"] == [] and out["frames"] == 0
    assert "백엔드 개발자 모집" in out["text"] and "Java\nSQL" in out["text"] and "secret" not in out["text"] and ".x" not in out["text"]


def test_a_job_board_that_keeps_the_posting_in_a_frame_is_read_through_the_frame_not_its_menus():
    menus = "메인메뉴 채용공고 전체 공고 기업정보 로그인 " * 50
    c = site({"https://board.example/job/9": html(f"<nav>{menus}</nav><iframe src='/controls/detail/9'></iframe><iframe src='https://ads.tracker.example/x'></iframe>", "남성해운 신입 채용"),
              "https://board.example/controls/detail/9": html("<img src='/img/post.png'><img src='/img/logo.png'><img src='/i/icon_x.png'>"),
              "https://board.example/img/post.png": (200, "image/png", PNG), "https://board.example/img/logo.png": (200, "image/png", PNG),
              "https://board.example/i/icon_x.png": (200, "image/png", PNG)})
    out = lr.read("https://board.example/job/9", client=c, resolver=resolver())
    assert out["kind"] == "images" and out["frames"] == 1 and out["title"] == "남성해운 신입 채용"
    assert [i["filename"] for i in out["images"]] == ["post.png"] and out["images"][0]["data"] == PNG  # the logo and the icon are skipped by name
    assert not any("ads.tracker.example" in str(r.url) for r in c.seen)  # a frame on another host (an ad) is never fetched
    assert "메인메뉴" not in out["text"]


def test_the_frame_gets_the_page_as_its_referer_and_every_request_a_generic_agent_name():
    c = site({"https://board.example/job/9": html("<iframe src='/d'></iframe>"), "https://board.example/d": html("<img src='/p.png'>"), "https://board.example/p.png": (200, "image/png", PNG)})
    lr.read("https://board.example/job/9", client=c, resolver=resolver())
    by_path = {r.url.path: r for r in c.seen}
    assert by_path["/d"].headers["referer"] == "https://board.example/job/9" and by_path["/p.png"].headers["referer"] == "https://board.example/job/9"
    assert all(r.headers["user-agent"] == lr.UA for r in c.seen) and "referer" not in by_path["/job/9"].headers
    assert not any(k.lower() in ("cookie", "authorization") for r in c.seen for k in r.headers)


def test_a_page_that_is_mostly_a_big_picture_is_read_by_the_picture_and_small_pictures_are_ignored():
    c = site({"https://a.example/p": html("<p>짧은 안내</p><img src='/big.png'><img src='/small.png'>"), "https://a.example/big.png": (200, "image/png", PNG), "https://a.example/small.png": (200, "image/png", TINY)})
    out = lr.read("https://a.example/p", client=c, resolver=resolver())
    assert out["kind"] == "images" and [i["filename"] for i in out["images"]] == ["big.png"] and out["text"] == "짧은 안내"


def test_a_picture_is_a_picture_by_its_bytes_not_by_what_the_site_calls_it():
    c = site({"https://a.example/p": html("<img src='/x.png'>"), "https://a.example/x.png": (200, "image/png", b"<html>not a picture</html>" + b" " * 40_000)})
    with pytest.raises(LinkError, match="읽을 내용을 찾지 못했습니다"):
        lr.read("https://a.example/p", client=c, resolver=resolver())


def test_a_link_to_a_picture_is_read_as_that_picture():
    c = site({"https://a.example/post.png": (200, "image/png", PNG)})
    out = lr.read("https://a.example/post.png", client=c, resolver=resolver())
    assert out["kind"] == "images" and out["images"][0]["filename"] == "post.png"


def test_at_most_six_pictures_are_taken():
    pages = {"https://a.example/p": html("".join(f"<img src='/i{n}.png'>" for n in range(10)))}
    pages.update({f"https://a.example/i{n}.png": (200, "image/png", PNG) for n in range(10)})
    c = site(pages)
    out = lr.read("https://a.example/p", client=c, resolver=resolver())
    assert len(out["images"]) == lr.MAX_IMAGES == 6
    assert len([r for r in c.seen if r.url.path.endswith(".png")]) == 6  # the rest were not even downloaded


def test_a_page_in_euc_kr_is_decoded():
    body = f"<html><head><title>공고</title></head><body><p>{POSTING}</p></body></html>".encode("cp949")
    c = site({"https://a.example/p": (200, "text/html; charset=euc-kr", body)})
    assert "백엔드 개발" in lr.read("https://a.example/p", client=c, resolver=resolver())["text"]
    c2 = site({"https://a.example/p": (200, "text/html", body)})
    assert "백엔드 개발" in lr.read("https://a.example/p", client=c2, resolver=resolver())["text"]  # no charset said: utf-8 fails, cp949 is tried


# ---- what stops it ----
def test_a_redirect_to_an_internal_address_is_refused_even_though_the_first_address_was_public():
    c = site({"https://a.example/p": (302, "text/html", "", {"location": "http://internal.corp/secret"})})
    with pytest.raises(LinkError, match="공개 인터넷 주소가 아니어서"):
        lr.read("https://a.example/p", client=c, resolver=resolver({"internal.corp": "10.1.2.3"}))
    assert [str(r.url) for r in c.seen] == ["https://a.example/p"]  # the internal address was never asked


def test_a_frame_or_picture_that_points_inside_is_never_fetched():
    c = site({"https://a.example/p": html("<iframe src='http://internal.corp/x'></iframe><img src='http://internal.corp/y.png'>" + f"<p>{POSTING}</p>")})
    out = lr.read("https://a.example/p", client=c, resolver=resolver({"internal.corp": "10.1.2.3"}))
    assert out["kind"] == "text" and not any("internal.corp" in str(r.url) for r in c.seen)


def test_redirects_are_followed_a_few_times_and_not_forever():
    ok = {"https://a.example/final": html(f"<p>{POSTING}</p>"), "https://a.example/r1": (301, "text/html", "", {"location": "/r2"}), "https://a.example/r2": (302, "text/html", "", {"location": "/final"})}
    out = lr.read("https://a.example/r1", client=site(ok), resolver=resolver())
    assert out["url"] == "https://a.example/final"
    loop = {f"https://a.example/{n}": (302, "text/html", "", {"location": f"/{n + 1}"}) for n in range(10)}
    with pytest.raises(LinkError, match="이동\\(redirect\\)이 너무 많습니다"):
        lr.read("https://a.example/0", client=site(loop), resolver=resolver())


@pytest.mark.parametrize("status,why", [(404, "404"), (403, "403"), (500, "500")])
def test_an_error_page_is_said_so(status, why):
    with pytest.raises(LinkError, match=why):
        lr.read("https://a.example/p", client=site({"https://a.example/p": (status, "text/html", "no")}), resolver=resolver())


def test_a_file_that_is_not_text_or_a_picture_is_refused():
    c = site({"https://a.example/x.zip": (200, "application/zip", b"PK\x03\x04" + b"0" * 100)})
    with pytest.raises(LinkError, match="글이나 이미지가 아닌 파일"):
        lr.read("https://a.example/x.zip", client=c, resolver=resolver())


def test_a_page_that_is_too_big_is_an_error_not_a_silent_cut(monkeypatch):
    monkeypatch.setattr(lr, "MAX_HTML_BYTES", 5_000)
    c = site({"https://a.example/p": html("x" * 10_000)})
    with pytest.raises(LinkError, match="너무 큽니다"):
        lr.read("https://a.example/p", client=c, resolver=resolver())


def test_a_page_that_gives_no_text_and_no_picture_says_what_may_be_wrong():
    c = site({"https://a.example/p": html("<div id='app'></div><script>load()</script>")})
    with pytest.raises(LinkError, match="읽을 내용을 찾지 못했습니다.*스크립트"):
        lr.read("https://a.example/p", client=c, resolver=resolver())


def test_a_slow_site_is_given_up_on():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)
    c = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(LinkError, match="제때 응답하지 않았습니다"):
        lr.read("https://a.example/p", client=c, resolver=resolver())


def test_a_connection_failure_is_said_without_the_inner_details():
    def handler(request):
        raise httpx.ConnectError("[Errno 111] refused at 10.0.0.1", request=request)
    c = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(LinkError) as e:
        lr.read("https://a.example/p", client=c, resolver=resolver())
    assert "ConnectError" in str(e.value) and "10.0.0.1" not in str(e.value)


# ---- through the app (no network: a fake fetch) ----
TEXT_PAGE = {"kind": "text", "title": "남성해운 신입 채용", "url": "https://board.example/job/9", "text": "회사: 남성해운\n직무: 영업기획\n1. 지원동기를 쓰시오 (500자 이내)", "images": [], "frames": 0}
IMG_PAGE = {"kind": "images", "title": "남성해운 신입 채용", "url": "https://board.example/job/9", "text": "", "images": [{"filename": "post.png", "data": PNG, "url": "https://board.example/p.png"}], "frames": 1}


def app(tmp_path, got=None, error=None):
    def fetch(url):
        if error:
            raise error
        return got
    return TestClient(create_app(tmp_path, link_fetch=fetch))


def tool_usage(c):
    return {t["key"]: t["usage"] for t in c.get("/api/tools").json()["tools"]}["link_read"]


def test_a_link_to_a_text_posting_gives_the_same_proposal_as_pasting_it(tmp_path):
    c = app(tmp_path, TEXT_PAGE)
    out = c.post("/api/outbox/read-url", json={"url": "https://board.example/job/9"}).json()
    assert out["brief"] == {"company": "남성해운", "role": "영업기획"} and [i["title"] for i in out["items"]] == ["지원동기를 쓰시오"]
    assert out["items"][0]["spec"]["max_chars"] == 500 and out["source"] == {"url": "https://board.example/job/9", "kind": "text", "title": "남성해운 신입 채용", "images": 0}


def test_a_link_to_a_picture_posting_goes_to_the_picture_reader(tmp_path):
    c = app(tmp_path, IMG_PAGE)
    out = c.post("/api/outbox/read-url", json={"url": "https://board.example/job/9"}).json()
    assert out["source"]["kind"] == "images" and out["source"]["images"] == 1 and out["brief"]["company"] == "가짜회사"  # the free reader's fixed reading: it went the picture way
    ran = [c.get(f"/api/runs/{r['run_id']}").json()["events"][0] for r in c.get("/api/runs").json()]
    assert any(e["workflow"] == "intake" and "images" in e["input"] for e in ran)


def test_a_failed_link_is_a_clear_error_and_leaves_no_proposal_but_a_record(tmp_path):
    c = app(tmp_path, error=LinkError("공개 인터넷 주소가 아니어서 읽지 않습니다 (사내·내부 주소는 막혀 있습니다)"))
    r = c.post("/api/outbox/read-url", json={"url": "http://intranet/x"})
    assert r.status_code == 400 and "공개 인터넷 주소가 아니어서" in r.json()["detail"]
    assert tool_usage(c)["count"] == 0  # a refused link is not a use
    assert any(c.get(f"/api/runs/{x['run_id']}").json()["events"][0]["workflow"] == "linkread" for x in c.get("/api/runs").json())


def test_a_real_read_of_a_link_must_be_confirmed_with_the_estimate(tmp_path):
    c = app(tmp_path, TEXT_PAGE)
    r = c.post("/api/outbox/read-url", json={"url": "https://board.example/job/9", "mode": "hchat"})
    assert r.status_code == 400 and "confirm_real" in r.json()["detail"] and "최악 약 $" in r.json()["detail"]


def test_the_use_of_the_link_tool_shows_in_the_tool_list_and_the_link_runs_stay_out_of_the_office(tmp_path):
    c = app(tmp_path, TEXT_PAGE)
    assert tool_usage(c)["count"] == 0
    c.post("/api/outbox/read-url", json={"url": "https://board.example/job/9"})
    u = tool_usage(c)
    assert u["count"] == 1 and u["last"] and u["unit"] == "건 읽기"
    assert not any(r["workflow"] == "linkread" for r in c.get("/api/office/runs").json())


def test_the_real_fetch_refuses_an_internal_link_without_asking_the_network(tmp_path):
    c = TestClient(create_app(tmp_path))  # the real reader
    for url in ("http://127.0.0.1/admin", "http://localhost:80/x", "http://[::1]/", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd", "https://u:p@example.com/"):
        r = c.post("/api/outbox/read-url", json={"url": url})
        assert r.status_code == 400, url
    assert tool_usage(c)["count"] == 0


# ---- a site that only stumbles ----
@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(lr, "RETRY_DELAY_S", 0)


def flaky(first, then):
    """A client whose first answer to every address is `first` (an exception or a response) and the rest are `then`."""
    calls = {}

    def handler(request):
        n = calls[str(request.url)] = calls.get(str(request.url), 0) + 1
        got = first if n == 1 else then
        if isinstance(got, Exception):
            raise type(got)(str(got), request=request)
        return got
    c = httpx.Client(transport=httpx.MockTransport(handler))
    c.calls = calls
    return c


PAGE = httpx.Response(200, headers={"content-type": "text/html"}, content=f"<html><body><p>{POSTING}</p></body></html>".encode("utf-8"))


@pytest.mark.parametrize("first", [httpx.ReadTimeout("slow"), httpx.ConnectError("reset"), httpx.Response(503, content=b"busy"), httpx.Response(429, content=b"slow down"), httpx.Response(502, content=b"")])
def test_a_site_that_stumbles_once_is_asked_once_more(first):
    c = flaky(first, PAGE)
    assert lr.read("https://a.example/p", client=c, resolver=resolver())["kind"] == "text"
    assert c.calls["https://a.example/p"] == 2


def test_it_asks_twice_and_no_more():
    c = flaky(httpx.Response(503, content=b"busy"), httpx.Response(503, content=b"busy"))
    with pytest.raises(LinkError, match="503"):
        lr.read("https://a.example/p", client=c, resolver=resolver())
    assert c.calls["https://a.example/p"] == 2


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_refusal_is_not_asked_again(status):
    c = flaky(httpx.Response(status, content=b"no"), PAGE)
    with pytest.raises(LinkError, match=str(status)):
        lr.read("https://a.example/p", client=c, resolver=resolver())
    assert c.calls["https://a.example/p"] == 1


def test_when_the_posting_picture_cannot_be_had_it_says_so_instead_of_blaming_the_page():
    c = site({"https://a.example/p": html("<p>짧은 안내</p><img src='/post.png'>"), "https://a.example/post.png": (403, "image/png", b"no")})
    with pytest.raises(LinkError, match="공고 이미지를 받지 못했습니다.*403.*이미지를 저장해서"):
        lr.read("https://a.example/p", client=c, resolver=resolver())
    c2 = site({"https://a.example/p": html("<p>짧은 안내</p>")})
    assert lr.read("https://a.example/p", client=c2, resolver=resolver())["kind"] == "text"  # a short page with no picture at all is just a short page
