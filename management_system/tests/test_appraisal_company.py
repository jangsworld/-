"""인사평가와 두 회사(본사·자회사): 지금 동작을 확인 (2026-12-23 인수 점검).

- 대상자 불러오기는 두 회사 직원을 모두 넣는다 (자회사 포함 여부는 이사님 결정 대기).
- 안내 메일의 회사 이름은 그 직원이 속한 회사 이름이다.
"""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import mailer
from app.db import execute, get_settings, set_setting
from app.main import app
from app.modules.hr import repo
from app.modules.mgmt import appraisal as ap

YEAR = 2033


@pytest.fixture(scope="module", autouse=True)
def _started():
    with TestClient(app):          # DB 준비 (이 파일만 따로 돌릴 때)
        yield


@pytest.fixture()
def two(monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "configured", lambda: True)
    monkeypatch.setattr(mailer, "send", lambda to, subject, body, *a, **k: sent.append(SimpleNamespace(to=to, subject=subject, body=body)))
    with TestClient(app):
        monkeypatch.setenv("BMS_TODAY", f"{YEAR}-12-20")
        keys = ("company_name", "co2_company_name")
        before = {k: get_settings().get(k) for k in keys}
        set_setting("company_name", "본사샘플")
        set_setting("co2_company_name", "자회사샘플")
        ids = {}
        for k, co in (("hq", "1"), ("sub", "2")):
            ids[k] = repo.create_employee({"name": f"회사{k}", "email": f"{k}@co.example.com", "department": "회사구분팀", "title": "팀원",
                                           "rank": "대리", "employment_type": "정규직", "hire_date": "2020-01-01"})
            execute("UPDATE employees SET company=?, emp_no=? WHERE id=?", (co, f"CO-{k}", ids[k]))
        yield SimpleNamespace(sent=sent, ids=ids)
        for i in ids.values():
            execute("DELETE FROM employees WHERE id=?", (i,))
        execute("DELETE FROM ap_cycles WHERE year=?", (YEAR,))
        for k, v in before.items():
            set_setting(k, v or "")


def test_pull_includes_both_companies(two):
    c = ap.create(YEAR)
    ap.pull_people(c)
    got = {s["employee_id"] for s in ap.subjects(c["id"])}
    assert two.ids["hq"] in got and two.ids["sub"] in got          # 지금은 자회사 직원도 함께 들어옴


def test_mail_uses_each_company_name(two):
    c = ap.create(YEAR) if not ap.cycle(YEAR) else ap.cycle(YEAR)
    ap.link_row(c["id"], two.ids["hq"]); ap.link_row(c["id"], two.ids["sub"])
    assert ap.notify(c, two.ids["hq"], "인사평가 안내", ["본문"], "https://x.example") == ""
    assert ap.notify(c, two.ids["sub"], "인사평가 안내", ["본문"], "https://x.example") == ""
    by = {m.to: m for m in two.sent}
    assert by["hq@co.example.com"].subject.startswith("[본사샘플]") and by["hq@co.example.com"].body.endswith("본사샘플 경영관리팀")
    assert by["sub@co.example.com"].subject.startswith("[자회사샘플]") and by["sub@co.example.com"].body.endswith("자회사샘플 경영관리팀")
