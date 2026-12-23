"""인사평가: 평가지 발송, 링크+메일 인증번호, 본인 → 평가자, 조정·확정·공개, 이의신청, 연봉조정에 등급 넣기."""
import json
import re
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import mailer
from app.db import execute, get_connection, query, query_one
from app.main import app
from app.modules.hr import repo
from app.modules.mgmt import appraisal as ap, review
from app.security import auth, door

ORIGIN = {"origin": "http://testserver"}
YEAR = 2031


class Mail(list):
    def __call__(self, to, subject, body, *a, **k):
        self.append(SimpleNamespace(to=to, subject=subject, body=body, plain=k.get("plain")))

    def link(self, to):
        return re.search(r"(/appraisal/\S+)", next(m for m in reversed(self) if m.to == to and "/appraisal/" in m.body).body).group(1)

    def code(self, to):
        return re.search(r"(\d{6})$", next(m for m in reversed(self) if m.to == to and "인증번호" in m.subject).subject).group(1)


@pytest.fixture(scope="module")
def w():
    """직원 1명(kim) → 팀장(lee) → 본부장(park), 담당자 hr·관리자."""
    mp = pytest.MonkeyPatch()
    mail = Mail()
    mp.setattr(mailer, "configured", lambda: True)
    mp.setattr(mailer, "send", mail)
    with TestClient(app) as c:
        mp.setenv("BMS_TODAY", f"{YEAR}-12-20")          # 샘플 자료를 만든 뒤에 (다른 시험의 날짜에 영향 없게)
        ids = {}
        for k, name, title in (("kim", "고과김", "팀원"), ("lee", "고과이", "팀장"), ("park", "고과박", "본부장")):
            ids[k] = repo.create_employee({"name": name, "email": f"{k}@ap.example.com", "department": "고과시험팀", "title": title,
                                           "rank": "과장", "employment_type": "정규직", "hire_date": "2020-01-01"})      # 실제처럼 메일이 암호화됨
            execute("UPDATE employees SET emp_no=? WHERE id=?", (f"AP-{k}", ids[k]))
        assert get_connection().execute("SELECT email FROM employees WHERE id=?", (ids["kim"],)).fetchone()[0].startswith("enc:")
        for u, r in (("ap_hr", "hr"), ("ap_admin", "admin"), ("ap_ga", "ga"), ("ap_view", "viewer")):
            auth.create_user(u, u, r, "Strong-Pass-123!", must_change=False)
        yield SimpleNamespace(mail=mail, ids=ids, year=YEAR, c=c)
        for i in ids.values():
            execute("DELETE FROM employees WHERE id=?", (i,))
        execute("DELETE FROM review_cycles WHERE year=?", (YEAR,))
        execute("DELETE FROM ap_cycles WHERE year=?", (YEAR,))
    mp.undo()


def staff_client(user):
    c = TestClient(app)
    c.post("/login", data={"username": user, "password": "Strong-Pass-123!"}, headers=ORIGIN)
    c.headers.update(ORIGIN)
    c.headers["x-csrf-token"] = re.search(r'name="csrf-token" content="([^"]+)"', c.get("/account").text).group(1)
    return c


def person(w, who):
    """메일 링크로 들어온 사람."""
    c = TestClient(app)
    c.headers.update(ORIGIN)
    to = f"{who}@ap.example.com"
    url = w.mail.link(to)
    execute("UPDATE ap_links SET code_sent_at=NULL")           # 30초 간격 제한을 기다리지 않게
    assert "인증번호 6자리" in c.post(f"{url}/code", data={"code": ""}).text
    r = c.post(f"{url}/code", data={"code": w.mail.code(to)})
    assert "님의" in r.text
    return c, url


def sid(w, who="kim"):
    return query_one("SELECT s.id FROM ap_subjects s JOIN ap_cycles y ON y.id=s.cycle_id WHERE y.year=? AND s.employee_id=?", (w.year, w.ids[who]))["id"]


def rev(s, stage):
    return (ap.sheet(s, stage) or {"rev": 0})["rev"]


SELF = {"goals": [{"name": "장애 처리", "weight": "60", "result": "평균 <b>3시간</b>"}, {"name": "절차 개선", "weight": 40, "result": "양식 통일"}],
        "narr": {q["id"]: "비밀서술" for q in ap.SEED["policy"]["questions"]}}


def marks(s, point=4):
    st = ap.subject(s)
    items = [i["id"] for _, i in ap._items(ap.form_of(ap.cycle_by_id(st["cycle_id"]), st))]
    return {"points": {i: point for i in items}, "reasons": {}, "memo": "평가자만볼의견", "feedback": "본인에게전함"}


def write(c, url, s, stage, data):
    r = c.post(f"{url}/s/{s}/save", json={"rev": rev(s, stage), "data": data})
    assert r.status_code == 200, r.text
    return c.post(f"{url}/s/{s}/submit", json={"rev": r.json()["rev"]})


# ── 준비와 발송 ─────────────────────────────────────────────────────────
def test_setup_and_send(w):
    hr = staff_client("ap_hr")
    assert staff_client("ap_ga").get("/mgmt/appraisal").status_code == 403
    assert staff_client("ap_view").get("/mgmt/appraisal").status_code == 403
    hr.post("/mgmt/appraisal/create", data={"year": w.year})
    s = ap.subject(sid(w))
    assert s["line"] == [w.ids["lee"], w.ids["park"]]          # 직책으로 제안
    assert ap.subject(sid(w, "lee"))["group_key"] == "lead"
    # 나머지 샘플 직원과 본부장은 제외
    c = ap.cycle(w.year)
    form = {"sid": []}
    for x in ap.subjects(c["id"]):
        i, keep = x["id"], x["employee_id"] in (w.ids["kim"], w.ids["lee"])
        form["sid"].append(i)
        form.update({f"g_{i}": x["group_key"], f"j_{i}": "tech"})
        if keep:
            form.update({f"l1_{i}": "고과이" if x["employee_id"] == w.ids["kim"] else "고과박", f"l2_{i}": "고과박 (AP-park)" if x["employee_id"] == w.ids["kim"] else ""})
        else:
            form[f"x_{i}"] = "1"
    bad = {**form, f"l1_{sid(w)}": "고과김"}
    assert "본인을 평가자로" in hr.post(f"/mgmt/appraisal/{w.year}/do/people", data=bad).text
    bad = {**form, f"l1_{sid(w)}": "없는사람"}
    assert "찾을 수 없습니다" in hr.post(f"/mgmt/appraisal/{w.year}/do/people", data=bad).text
    hr.post(f"/mgmt/appraisal/{w.year}/do/people", data=form)
    assert ap.checks(ap.cycle(w.year)) == []
    # 기준: 합계 100 확인, 마감 순서
    assert "합계가 100" in hr.post(f"/mgmt/appraisal/{w.year}/do/setup", data={"w_general_kpi": "60"}).text
    assert "순서" in hr.post(f"/mgmt/appraisal/{w.year}/do/setup", data={"d0": "2032-01-10", "d1": "2032-01-05"}).text
    hr.post(f"/mgmt/appraisal/{w.year}/do/setup", data={"d0": "2032-01-05", "d1": "2032-01-10"})
    # 메일 주소가 없으면 발송 안 됨
    execute("UPDATE employees SET email='' WHERE id=?", (w.ids["kim"],))
    assert "고칠 것이 1건" in hr.post(f"/mgmt/appraisal/{w.year}/do/send").text and not w.mail
    repo.update_employee(w.ids["kim"], {"email": "kim@ap.example.com"})
    assert "2명에게 보냈습니다" in hr.post(f"/mgmt/appraisal/{w.year}/do/send").text
    assert sorted(m.to for m in w.mail) == ["kim@ap.example.com", "lee@ap.example.com"] and all(m.plain for m in w.mail)
    assert "지금 단계" in hr.post(f"/mgmt/appraisal/{w.year}/do/send").text and len(w.mail) == 2      # 두 번 눌러도 한 번만
    hr.post(f"/mgmt/appraisal/{w.year}/do/setup", data={"d0": "2032-01-06", "w_general_kpi": "10"})
    assert ap.cycle(w.year)["policy"]["groups"]["general"]["weights"]["kpi"] == 50 and ap.cycle(w.year)["due"]["d0"] == "2032-01-06"


# ── 링크와 인증번호 ─────────────────────────────────────────────────────
def test_link_needs_code(w):
    c = TestClient(app)
    c.headers.update(ORIGIN)
    url, s = w.mail.link("kim@ap.example.com"), sid(w)
    assert "유효하지 않은" in c.get("/appraisal/zzz").text
    assert "인증번호 받기" in c.get(url).text and "ki***@ap.example.com" in c.get(url).text
    assert "인증번호 받기" in c.get(f"{url}/s/{s}").text                                       # 바로 평가지 주소로 가도 막힘
    assert c.post(f"{url}/s/{s}/save", json={"rev": 0, "data": SELF}).status_code == 401
    c.post(f"{url}/code", data={"code": ""})
    good = w.mail.code("kim@ap.example.com")
    assert "초 뒤에" in c.post(f"{url}/code", data={"code": ""}).text                          # 잇달아 보내기 제한
    wrong = "000000" if good != "000000" else "111111"
    for _ in range(5):
        assert "맞지 않" in c.post(f"{url}/code", data={"code": wrong}).text
    assert "맞지 않" in c.post(f"{url}/code", data={"code": good}).text                        # 5번 틀리면 맞는 번호도 안 됨
    row = get_connection().execute("SELECT * FROM ap_links WHERE employee_id=?", (w.ids["kim"],)).fetchone()
    assert good not in str(tuple(row)) and url.split("/")[-1] not in str(tuple(row))              # 번호·링크 원문은 저장 안 함
    c2, _ = person(w, "kim")
    assert c2.post(f"{url}/s/{s}/save", json={"rev": 0, "data": SELF}, headers={"origin": "http://evil.example"}).status_code == 403


# ── 쓰기와 넘기기 ───────────────────────────────────────────────────────
def test_write_and_pass(w):
    s = sid(w)
    kim, ku = person(w, "kim")
    lee, lu = person(w, "lee")
    assert "볼 수 없는" in kim.get(f"{ku}/s/{sid(w, 'lee')}").text                             # 남의 평가지
    assert "아직 평가할 차례가" in lee.get(f"{lu}/s/{s}").text
    r = kim.post(f"{ku}/s/{s}/save", json={"rev": 0, "data": {"goals": [{"name": "하나", "weight": 50, "result": ""}], "narr": {}}}).json()
    bad = kim.post(f"{ku}/s/{s}/submit", json={"rev": r["rev"]})
    assert bad.status_code == 400 and any("지금 50%" in p for p in bad.json()["problems"])
    assert kim.post(f"{ku}/s/{s}/save", json={"rev": 0, "data": SELF}).status_code == 409        # 다른 창에서 먼저 저장
    n = len(w.mail)
    assert write(kim, ku, s, 0, SELF).json()["ok"]
    assert ap.subject(s)["step"] == "s1" and len(w.mail) == n                                    # 팀장은 오늘 이미 메일을 받음 → 또 안 보냄
    assert kim.post(f"{ku}/s/{s}/save", json={"rev": rev(s, 0), "data": SELF}).status_code == 409
    page = lee.get(f"{lu}/s/{s}").text
    assert "비밀서술" in page and "&lt;b&gt;3시간" in page and "<b>3시간" not in page
    assert "비밀서술" not in str([tuple(r) for r in get_connection().execute("SELECT * FROM ap_sheets")])   # 암호화
    # 돌려보내기 → 다시 제출
    assert lee.post(f"{lu}/s/{s}/return", json={"reason": ""}).status_code == 400
    lee.post(f"{lu}/s/{s}/return", json={"reason": "숫자를 적어 주세요"})
    assert w.mail[-1].to == "kim@ap.example.com" and "숫자를" not in w.mail[-1].body
    assert "숫자를 적어 주세요" in kim.get(f"{ku}/s/{s}").text
    assert write(kim, ku, s, 0, SELF).json()["ok"]
    # 1차: 5점은 근거 필수, 직무 역량만 '해당 없음'
    m = marks(s)
    first = next(iter(m["points"]))
    r = write(lee, lu, s, 1, {**m, "points": {**m["points"], first: 5}})
    assert r.status_code == 400 and any("근거" in p for p in r.json()["problems"])
    r = lee.post(f"{lu}/s/{s}/save", json={"rev": rev(s, 1), "data": {**m, "points": {**m["points"], "c_resp": "na", first: 9}}}).json()
    assert r["score"] is None and r["left"] == 2
    assert write(lee, lu, s, 1, m).json()["ok"]
    assert w.mail[-1].to == "park@ap.example.com"
    # 2차: 1차 점수를 볼 수 있고, 1차는 2차 점수를 못 봄
    park, pu = person(w, "park")
    assert "평가자만볼의견" in park.get(f"{pu}/s/{s}").text
    assert "평가자만볼의견" not in kim.get(f"{ku}/s/{s}").text
    assert write(park, pu, s, 2, {**marks(s, 3), "memo": "이차의견"}).json()["ok"]
    assert "이차의견" not in lee.get(f"{lu}/s/{s}").text
    assert ap.outcome(ap.cycle(w.year), ap.subject(s))["score"] == 74                            # 80×70% + 60×30%


# ── 경영관리팀 ──────────────────────────────────────────────────────────
def test_adjust_publish_appeal_push(w):
    hr, admin, s, l = staff_client("ap_hr"), staff_client("ap_admin"), sid(w), sid(w, "lee")
    assert "1명 있습니다" in admin.post(f"/mgmt/appraisal/{w.year}/do/publish").text              # 팀장 본인 평가가 남음
    lee, lu = person(w, "lee")
    write(lee, lu, l, 0, SELF)
    # 진행 중 평가자 바꾸기: 이미 낸 차수는 그대로, 본인은 안 됨
    assert "본인을" in hr.post(f"/mgmt/appraisal/person/{l}/line", data={"l1": "고과이", "reason": "x"}).text
    hr.post(f"/mgmt/appraisal/person/{l}/line", data={"l1": "고과김", "reason": "시험"})
    assert ap.subject(l)["line"] == [w.ids["kim"]]
    hr.post(f"/mgmt/appraisal/person/{l}/line", data={"l1": "고과박", "reason": "되돌림"})
    park, pu = person(w, "park")
    write(park, pu, l, 1, marks(l))
    # 담당자 본인의 평가는 볼 수도 고칠 수도 없음
    execute("UPDATE users SET email='LEE@ap.example.com' WHERE username='ap_hr'")
    assert "본인의 평가는" in hr.get(f"/mgmt/appraisal/person/{l}").text
    hr.post(f"/mgmt/appraisal/person/{l}/adjust", data={"score": "99", "reason": "몰래"})
    assert ap.subject(l)["adjust"] is None
    assert "고과이" not in hr.get(f"/mgmt/appraisal/{w.year}/result.csv").text
    # 조정
    assert "이유를" in hr.post(f"/mgmt/appraisal/person/{s}/adjust", data={"score": "80", "reason": ""}).text
    hr.post(f"/mgmt/appraisal/person/{s}/adjust", data={"score": "76", "reason": "당직 반영"})
    kim, ku = person(w, "kim")
    assert "76.00" not in kim.get(f"{ku}/s/{s}").text                                            # 공개 전
    assert "시스템관리자만" in hr.post(f"/mgmt/appraisal/{w.year}/do/publish").text
    assert "2명을 확정하고 2명에게" in admin.post(f"/mgmt/appraisal/{w.year}/do/publish").text
    execute("UPDATE ap_cycles SET published_at=? WHERE year=?", (f"{YEAR}-12-20 09:00:00", w.year))      # 시험 날짜에 맞춤
    page = kim.get(f"{ku}/s/{s}").text
    assert "76.00점" in page and "본인에게전함" in page and "평가자만볼의견" not in page and "이차의견" not in page
    # 이의신청: 한 번만, 평가자는 처리 못 함
    assert kim.post(f"{ku}/s/{s}/appeal", json={"reason": "실적이 빠졌습니다"}).json()["ok"]
    assert kim.post(f"{ku}/s/{s}/appeal", json={"reason": "또"}).status_code == 400
    a = query_one("SELECT id FROM ap_appeals WHERE subject_id=?", (s,))["id"]
    assert "평가한 분은" in hr.post(f"/mgmt/appraisal/appeal/{a}", data={"accept": "1", "score": "86", "reply": "r"}).text
    assert "처리하지 않은 이의신청" in admin.post(f"/mgmt/appraisal/{w.year}/do/close").text
    admin.post(f"/mgmt/appraisal/appeal/{a}", data={"accept": "1", "score": "86", "reply": "확인해 반영했습니다"})
    assert "86.00점" in kim.get(f"{ku}/s/{s}").text and "확인해 반영했습니다" in kim.get(f"{ku}/s/{s}").text
    assert "기간" in admin.post(f"/mgmt/appraisal/{w.year}/do/close").text
    # 연봉조정에 등급: 이미 넣어 둔 추가 조정은 그대로
    rc = review.create(w.year)
    review.save_items(rc, [{"employee_id": w.ids["kim"], "grade": "", "extra_rate": "1.5", "comment": "메모"}])
    admin.post(f"/mgmt/appraisal/{w.year}/do/push")
    it = review.items(rc)[w.ids["kim"]]
    assert (it["grade"], it["extra_rate"], it["comment"]) == ("A", 1.5, "메모")
    logs = json.dumps(query("SELECT action, target, detail FROM audit_logs WHERE action LIKE '인사평가%'"), ensure_ascii=False)
    assert "비밀서술" not in logs and "당직 반영" not in logs and "확정·공개" in logs


def test_left_employee_link_closed(w):
    url = w.mail.link("kim@ap.example.com")
    execute("UPDATE employees SET resign_date='2031-12-01' WHERE id=?", (w.ids["kim"],))
    assert "유효하지 않은" in TestClient(app).get(url).text
    execute("UPDATE employees SET resign_date=NULL WHERE id=?", (w.ids["kim"],))


# ── 회사 도메인: 평가지만 열리는 문 ────────────────────────────────────
DOOR = "https://eval.example.co.kr"
VIA = {"host": "eval.example.co.kr", "cf-connecting-ip": "203.0.113.9", "cf-ray": "x", "x-forwarded-proto": "https", "x-forwarded-for": "1.1.1.1, 203.0.113.9"}


def test_door(w, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "trusted_proxies", ["testclient"])
    admin, url = staff_client("ap_admin"), w.mail.link("kim@ap.example.com")
    c = TestClient(app)
    assert c.get(url, headers=VIA).status_code == 404                                            # 주소를 정하기 전에는 닫혀 있음
    assert "https://" in admin.post("/settings/mail", data={"appraisal_url": "http://eval.example.co.kr"}, follow_redirects=True).text
    assert door.url() == ""
    admin.post("/settings/mail", data={"appraisal_url": DOOR + "/"})
    assert door.url() == DOOR
    # 평가지와 그 화면이 쓰는 파일은 전부 열림
    page = c.get(url, headers=VIA)
    assert page.status_code == 200 and "인증번호 받기" in page.text and page.headers["cache-control"] == "no-store, no-transform"
    used = set(re.findall(r'(?:href|src)="(/static/[^"]+)"', page.text)) | {"/static/js/appraisal.js?v=1", "/static/vendor/bootstrap-icons/fonts/bootstrap-icons.woff2?x"}
    assert len(used) >= 5 and all(c.get(u, headers=VIA).status_code == 200 for u in used)
    # 그 밖에는 전부 없는 주소 (관리자로 로그인한 쿠키를 들고 와도)
    paths = ["/", "/login", "/login/2fa", "/healthz", "/favicon.ico", "/settings", "/mgmt/appraisal", "/mgmt/review", "/hr/employees", "/files", "/account",
             "/sign/" + "a" * 43, "/leave-plan/" + "a" * 43, "/q/" + "a" * 43, "/vq/" + "a" * 43, "/robot/ecount/x", "/static/js/common.js", "/static/js/appraisal_admin.js",
             "/appraisal/", "/appraisal/../login", "/appraisal/%2e%2e/login", "/appraisal/" + "a" * 43 + "/x", "//login", "/appraisal/" + "a" * 43 + "/s/1/../../../../login"]
    for who in (c, admin):
        for p in paths:
            r = who.get(p, headers=VIA, follow_redirects=False)
            assert r.status_code == 404 and "BMS" not in r.text, p
    assert c.post("/login", data={"username": "ap_admin", "password": "Strong-Pass-123!"}, headers={**VIA, "origin": DOOR}).status_code == 404
    # 등록된 모든 화면을 하나씩: 평가지 경로 말고는 열리는 것이 없음
    for r in app.routes:
        p = re.sub(r"{[^}]*}", "1", getattr(r, "path", ""))
        if p and not p.startswith(("/appraisal/", "/static")):
            assert admin.get(p, headers=VIA, follow_redirects=False).status_code == 404, p
    # 표시만 있고 주소가 다르면(터널을 잘못 연결) 닫힘, 표시 없이 그 주소로 와도 평가지만
    assert c.get("/login", headers={"cf-ray": "x"}).status_code == 404 and c.get(url, headers={"cf-ray": "x"}).status_code == 404
    assert c.get("/login", headers={"host": "eval.example.co.kr"}).status_code == 404
    # 접속 기록에는 꾸며 낼 수 없는 주소가, 다른 출처의 요청은 막힘
    execute("UPDATE ap_links SET code_sent_at=NULL")
    post = {**VIA, "origin": DOOR}
    assert c.post(f"{url}/code", data={"code": ""}, headers={**VIA, "origin": "https://evil.example"}).status_code == 403
    assert "인증번호 6자리" in c.post(f"{url}/code", data={"code": ""}, headers=post).text
    r = c.post(f"{url}/code", data={"code": w.mail.code("kim@ap.example.com")}, headers=post, follow_redirects=False)
    ck = r.headers["set-cookie"].lower()
    assert r.status_code == 303 and "secure" in ck and "httponly" in ck and "path=/appraisal" in ck
    row = query_one("SELECT * FROM audit_logs WHERE action='인사평가 링크 열기' ORDER BY id DESC LIMIT 1")
    assert "203.0.113.9" in str(row) and "1.1.1.1" not in str(row)
    assert c.post(f"{url}/s/1/save", content=b"x" * 600_000, headers=post).status_code == 413
    # 평가지 메일만 새 주소로, 전자서명 등 다른 링크 주소는 그대로
    from app.modules.mgmt import appraisal_routes
    fake = SimpleNamespace(base_url="http://bms.internal/")
    assert appraisal_routes.base_url(fake) == DOOR and appraisal_routes.signing.base_url(fake) != DOOR
    # 사내 접속은 그대로, 주소를 비우면 바로 닫힘
    assert c.get("/login").status_code == 200 and c.get(url).status_code == 200
    admin.post("/settings/mail", data={"appraisal_url": ""})
    assert c.get(url, headers=VIA).status_code == 404


# ── 계산 ────────────────────────────────────────────────────────────────
def test_score():
    form = {"weights": {"kpi": 50, "job": 30, "common": 20}, "items": {
        "kpi": [{"id": "a", "weight": 60}, {"id": "b", "weight": 40}], "job": [{"id": "j1", "weight": 1}, {"id": "j2", "weight": 1}], "common": [{"id": "c", "weight": 1}]}}
    r = ap.sheet_score(form, {"a": 5, "b": 4, "j1": 4, "j2": "na", "c": 3})
    assert r["total"] == Decimal("82")                         # 92×50% + 80×30% + 60×20%
    p = ap.SEED["policy"]
    f = ap.final_score([{"total": Decimal(80), "areas": {"kpi": Decimal(80)}}, {"total": Decimal(90), "areas": {"kpi": Decimal(90)}}], p)
    assert f["score"] == 83 and f["grade"] == "B"              # 70:30
    assert ap.round2(Decimal("79.995")) == 80.0
    assert [ap.grade_of(x, p["grades"]) for x in (95, 94.99, 85, 75, 60, 59.99)] == ["S", "A", "A", "B", "C", "D"]
