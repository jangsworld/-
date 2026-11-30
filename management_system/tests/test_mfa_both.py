"""2단계 인증 '메일 + 인증 앱': 평소 메일, 메일이 안 되면 인증 앱. 앱이 없는 사용자는 메일로 확인한 뒤 앱 등록부터 (2026-11-30)."""
import re

import pytest
from fastapi.testclient import TestClient

from app import mailer
from app.db import execute, get_settings, set_setting
from app.main import app
from app.security import auth, mfa

O = {"origin": "http://testserver"}
PW = "Mf-Strong-Pass-1!"


def _csrf(c, path):
    return re.search(r'name="csrf-token" content="([^"]*)"', c.get(path).text).group(1)


@pytest.fixture(scope="module", autouse=True)
def _started():
    with TestClient(app):
        yield


@pytest.fixture()
def both(monkeypatch):
    sent = []
    keys = ("mail_host", "mail_user", "mfa_method")
    before = {k: get_settings().get(k) for k in keys}
    set_setting("mail_host", "smtp.example.test")
    set_setting("mail_user", "bms@example.test")
    set_setting("mfa_method", "both")
    state = {"down": False}

    def send(to, subject, body, attachments=None, **kw):
        if state["down"]:
            raise mailer.MailError("메일 로그인 실패: 계정과 앱 비밀번호를 확인하세요")
        sent.append((to, subject, body, kw))
    monkeypatch.setattr(mailer, "send", send)
    yield sent, state
    for k, v in before.items():
        set_setting(k, v or "")


def _user(name, role="hr"):
    if not auth.query_one("SELECT 1 FROM users WHERE username=?", (name,)):
        auth.create_user(name, name, role, PW, must_change=False)
    uid = auth.query_one("SELECT id FROM users WHERE username=?", (name,))["id"]
    execute("UPDATE users SET email=?, role=?, totp_enabled=0, totp_secret=NULL, totp_last_step=NULL, locked_until=NULL WHERE id=?",
            (f"{name}@example.test", role, uid))
    execute("DELETE FROM mfa_state WHERE user_id=?", (uid,))
    execute("DELETE FROM mfa_devices WHERE user_id=?", (uid,))
    return uid


def _login(c, name):
    return c.post("/login", data={"username": name, "password": PW, "next": "/hr/dashboard"}, headers=O, follow_redirects=False)


def _code(sent):
    return re.search(r"\b(\d{6})\b", sent[-1][2]).group(1)


def test_no_app_yet_mail_then_must_register(both):
    sent, _ = both
    uid = _user("mb_new")
    with TestClient(app) as c:
        r = _login(c, "mb_new")
        assert r.headers["location"].startswith("/login/2fa") and sent        # 메일 인증이 먼저
        assert c.get("/hr/dashboard", follow_redirects=False).headers["location"] == "/login/2fa"
        # 메일 확인 전에는 앱 등록으로 2단계를 건너뛸 수 없음
        assert c.get("/account/2fa", follow_redirects=False).headers["location"] == "/login/2fa"
        tok = _csrf(c, "/login/2fa")
        c.post("/login/2fa", data={"code": _code(sent), "csrf_token": tok}, headers=O)
        # 메일로 확인했어도 앱 등록 전에는 다른 화면에 못 들어감
        r = c.get("/hr/dashboard", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/account/2fa"
        page = c.get("/account/2fa").text
        assert "인증 앱도 등록해 주세요" in page and "필수" not in page
        secret = auth.get_user(uid)["totp_secret"]
        tok = _csrf(c, "/account/2fa")
        r = c.post("/account/2fa", data={"code": auth.totp_now(secret), "csrf_token": tok}, headers=O, follow_redirects=False)
        assert r.status_code == 303
        assert auth.get_user(uid)["totp_enabled"]
        assert c.get("/hr/dashboard").status_code == 200


def test_mail_down_goes_to_app(both):
    sent, state = both
    uid = _user("mb_down")
    secret = auth.new_totp_secret()
    auth.enable_totp(uid, secret)
    state["down"] = True
    with TestClient(app) as c:
        r = _login(c, "mb_down")
        loc = r.headers["location"]
        assert "use=app" in loc                                               # 메일이 안 되면 바로 앱 화면
        page = c.get(loc).text
        assert "인증 앱 코드" in page and "인증 앱의 6자리" in page
        tok = _csrf(c, "/login/2fa")
        r = c.post("/login/2fa", data={"code": auth.totp_now(secret), "method": "app", "csrf_token": tok}, headers=O, follow_redirects=False)
        assert r.headers["location"].startswith("/login/welcome")
        assert c.get("/hr/dashboard").status_code == 200
    # 다시 받기 버튼도 메일이 안 되면 앱으로
    execute("UPDATE users SET totp_last_step=NULL WHERE id=?", (uid,))
    with TestClient(app) as c:
        _login(c, "mb_down")
        tok = _csrf(c, "/login/2fa?use=app")
        r = c.post("/login/2fa/send", data={"csrf_token": tok}, headers=O, follow_redirects=False)
        assert "use=app" in r.headers["location"]


def test_mail_down_without_app_stays_blocked(both):
    """앱이 없으면 메일이 안 될 때 들어갈 수 없음 (앱 등록 화면으로 우회 못 함)."""
    _, state = both
    _user("mb_stuck")
    state["down"] = True
    with TestClient(app) as c:
        r = _login(c, "mb_stuck")
        assert "use=app" not in r.headers["location"]
        assert "보내지 못했습니다" in c.get(r.headers["location"]).text
        assert c.get("/account/2fa", follow_redirects=False).headers["location"] == "/login/2fa"
        assert c.get("/hr/dashboard", follow_redirects=False).headers["location"] == "/login/2fa"


def test_mail_still_normal_when_app_registered(both):
    sent, _ = both
    uid = _user("mb_ok")
    auth.enable_totp(uid, auth.new_totp_secret())
    with TestClient(app) as c:
        n = len(sent)
        r = _login(c, "mb_ok")
        assert len(sent) == n + 1 and "use=app" not in r.headers["location"]
        page = c.get(r.headers["location"]).text
        assert "메일로 받은 인증번호" in page and "인증 앱으로 하기" in page
        tok = _csrf(c, "/login/2fa")
        c.post("/login/2fa", data={"code": _code(sent), "csrf_token": tok}, headers=O)
        assert c.get("/hr/dashboard").status_code == 200


def test_admin_picks_both(both):
    sent, _ = both
    _user("mb_adm", role="admin")
    auth.enable_totp(auth.query_one("SELECT id FROM users WHERE username='mb_adm'")["id"], auth.new_totp_secret())
    _user("mb_plain")
    set_setting("mfa_method", "email")
    with TestClient(app) as c:
        _login(c, "mb_adm")
        tok = _csrf(c, "/login/2fa")
        c.post("/login/2fa", data={"code": _code(sent), "csrf_token": tok}, headers=O)
        page = c.get("/admin/users").text
        assert "메일 + 인증 앱 (둘 다 사용)" in page
        tok = _csrf(c, "/admin/users")
        r = c.post("/admin/mfa-method", data={"method": "both", "csrf_token": tok}, headers=O, follow_redirects=False)
        assert mfa.system_method() == "both" and r.status_code == 303
        page = c.get("/admin/users").text
        assert "인증 앱 등록 전" in page and "mb_plain" in page and "(앱 등록 전)" in page
        c.post("/admin/mfa-method", data={"method": "weird", "csrf_token": tok}, headers=O)
        assert mfa.system_method() == "email"
    # 메일 설정이 없으면 '메일 + 인증 앱'을 고를 수 없음
    set_setting("mail_host", "")
    with TestClient(app) as c:
        set_setting("mail_host", "smtp.example.test")
        _login(c, "mb_adm")
        tok = _csrf(c, "/login/2fa")
        c.post("/login/2fa", data={"code": _code(sent), "csrf_token": tok}, headers=O)
        tok = _csrf(c, "/admin/users")
        set_setting("mail_host", "")
        c.post("/admin/mfa-method", data={"method": "both", "csrf_token": tok}, headers=O)
        assert mfa.system_method() == "email"
        set_setting("mail_host", "smtp.example.test")
