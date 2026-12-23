"""인사평가: 평가지 발송 → 본인 → 1~3차 평가자 → 조정·확정 → 공개·이의신청 → 연봉조정에 등급 넣기.

직원과 평가자는 BMS 계정 없이 메일 링크로 씁니다(화면은 appraisal_routes.py).
- 링크는 사람마다 하나. 열 때마다 본인 메일로 간 인증번호를 확인하므로 링크를 남에게 전달해도 열리지 않습니다.
- 평가 내용·점수·의견은 모두 암호화 저장. 감사기록에는 내용을 적지 않습니다.
- 점수는 1~5점 × 20, 영역 배점과 차수별 반영 비율은 평가마다 저장해 두고(발송 뒤 고정) 그 값으로만 계산합니다.
"""
import hashlib
import json
import os
import re
import secrets
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from app import company as co_mod, mailer
from app.common import to_date, today
from app.db import audit, batch, dept_path, dept_tree, execute, query, query_one
from app.modules.mgmt.common import in_service
from app.security.crypto import enc, mac

with open(os.path.join(os.path.dirname(__file__), "appraisal_seed.json"), encoding="utf-8") as _f:
    SEED = json.load(_f)

STATUSES = ["준비", "진행", "공개", "종료"]
AREAS = {"kpi": "성과", "job": "직무 역량", "common": "공통 역량", "lead": "리더십"}
STEP_LABEL = {"s0": "자기평가", "s1": "1차 평가", "s2": "2차 평가", "s3": "3차 평가", "done": "평가 완료", "final": "확정"}
DUE_KEYS = ["d0", "d1", "d2", "d3"]
CODE_MINUTES, CODE_FAILS, CODE_GAP_SEC, CODE_PER_DAY, SESSION_MINUTES = 5, 5, 30, 15, 120
MAX_GOALS = 10


class AppraisalError(ValueError):
    def __init__(self, msg: str, problems: list[str] | None = None):
        super().__init__(msg)
        self.problems = problems or []


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _hash(v: str) -> str:
    return hashlib.sha256(v.encode()).hexdigest()


def _text(v, n: int) -> str:
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(v or "").replace("\r\n", "\n")).strip()[:n]


def D(v) -> Decimal:
    return Decimal(str(v))


def round2(v: Decimal) -> float:
    return float(v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


# ── 계산 (저장·권한과 무관) ────────────────────────────────────────────
def grade_of(score: float, grades: list[dict]) -> str:
    return next((g["name"] for g in grades if score >= g["min"]), grades[-1]["name"])


def sheet_score(form: dict, points: dict) -> dict:
    """평가자 한 명의 점수 {total, areas} (반올림 전 Decimal). '해당 없음'은 빼고 남은 가중치로 다시 나눔."""
    total, areas = Decimal(0), {}
    for area, w in form["weights"].items():
        if not w:
            continue
        got = [(D(points[i["id"]]) * 20, D(i["weight"])) for i in form["items"][area] if points.get(i["id"]) != "na"]
        if not got:
            raise AppraisalError(f"{AREAS[area]} 영역에 평가된 항목이 없습니다")
        areas[area] = sum(s * x for s, x in got) / sum(x for _, x in got)
        total += areas[area] * D(w) / 100
    return {"total": total, "areas": areas}


def final_score(per: list[dict], policy: dict) -> dict:
    ws = [D(x) for x in policy["stageWeights"][str(len(per))]]
    score = round2(sum(p["total"] * w for p, w in zip(per, ws)) / 100)
    return {"score": score, "grade": grade_of(score, policy["grades"]), "stages": [round2(p["total"]) for p in per],
            "areas": {a: round2(sum(p["areas"][a] * w for p, w in zip(per, ws)) / 100) for a in per[0]["areas"]}}


# ── 평가(연도) ─────────────────────────────────────────────────────────
def _cycle(r: dict | None) -> dict | None:
    if r:
        r["policy"], r["library"], r["due"] = json.loads(r["policy"]), json.loads(r["library"]), json.loads(r["due"] or "{}")
        r["jobs"] = {j["key"]: j for j in r["library"]}
    return r


def cycles() -> list[dict]:
    return query("SELECT id, year, status FROM ap_cycles ORDER BY year DESC")


def cycle(year: int) -> dict | None:
    return _cycle(query_one("SELECT * FROM ap_cycles WHERE year=?", (int(year),)))


def cycle_by_id(cid: int) -> dict:
    return _cycle(query_one("SELECT * FROM ap_cycles WHERE id=?", (cid,)))


def create(year: int) -> dict:
    if not cycle(year):
        execute("INSERT INTO ap_cycles(year, date_from, date_to, policy, library) VALUES (?,?,?,?,?)",
                (year, f"{year}-01-01", f"{year}-12-31", json.dumps(SEED["policy"], ensure_ascii=False),
                 json.dumps(SEED["library"], ensure_ascii=False)))
        audit("mgmt", "인사평가 만들기", str(year))
        pull_people(cycle(year))
    return cycle(year)


def _need(c: dict, *status: str) -> dict:
    """저장 직전에 다시 읽어 상태 확인 (다른 화면에서 이미 넘어갔을 수 있음)."""
    now = cycle_by_id(c["id"])
    if now["status"] not in status:
        raise AppraisalError(f"지금 단계({now['status']})에서는 할 수 없습니다")
    return now


def save_setup(c: dict, f: dict):
    c = _need(c, "준비", "진행")
    due = {}
    for k in DUE_KEYS:
        d = to_date(f.get(k))
        if f.get(k) and not d:
            raise AppraisalError("마감일을 확인해 주세요")
        if d:
            due[k] = d.isoformat()
    seq = [due[k] for k in DUE_KEYS if k in due]
    if seq != sorted(seq):
        raise AppraisalError("마감일은 자기평가 → 1차 → 2차 → 3차 순서여야 합니다")
    p = c["policy"]
    if c["status"] == "준비":                         # 배점·비율·등급은 발송 전까지만
        def num(k, cur):
            if k not in f:
                return cur
            try:
                v = float(str(f[k]).strip())
            except ValueError as ex:
                raise AppraisalError("배점·비율·등급 점수는 숫자로 넣어 주세요") from ex
            if not 0 <= v <= 100:
                raise AppraisalError("배점·비율·등급 점수는 0~100 사이입니다")
            return int(v) if v == int(v) else v
        for g, x in p["groups"].items():
            for a in x["weights"]:
                x["weights"][a] = num(f"w_{g}_{a}", x["weights"][a])
            if sum(D(v) for v in x["weights"].values()) != 100:
                raise AppraisalError(f"'{x['name']}' 배점 합계가 100이 아닙니다")
        for n, ws in p["stageWeights"].items():
            p["stageWeights"][n] = [num(f"r_{n}_{i}", v) for i, v in enumerate(ws)]
            if sum(D(v) for v in p["stageWeights"][n]) != 100:
                raise AppraisalError(f"평가자가 {n}명일 때 반영 비율 합계가 100이 아닙니다")
        for i, g in enumerate(p["grades"]):
            g["min"] = num(f"g_{i}", g["min"])
        m = [g["min"] for g in p["grades"]]
        if any(b >= a for a, b in zip(m, m[1:])) or m[-1] != 0:
            raise AppraisalError("등급 점수는 위에서 아래로 낮아져야 하고 마지막은 0이어야 합니다")
        p["appealDays"] = max(1, min(60, int(num("appeal_days", p["appealDays"]))))
    execute("UPDATE ap_cycles SET due=?, policy=? WHERE id=?", (json.dumps(due), json.dumps(p, ensure_ascii=False), c["id"]))
    audit("mgmt", "인사평가 기준·일정 저장", str(c["year"]))


# ── 대상자와 평가자 ────────────────────────────────────────────────────
def _emp(eid: int) -> dict | None:
    return query_one("SELECT id, emp_no, name, email, department, rank, title, hire_date, resign_date FROM employees WHERE id=?", (eid,))


def _subject(r: dict | None) -> dict | None:
    if r:
        r["snap"], r["line"] = json.loads(r["snap"]), json.loads(r["line"])
    return r


def subjects(cid: int) -> list[dict]:
    rows = [_subject(r) for r in query("SELECT * FROM ap_subjects WHERE cycle_id=?", (cid,))]
    order = {d["name"]: i for i, d in enumerate(dept_tree())}
    return sorted(rows, key=lambda s: (order.get(s["snap"]["dept"], 999), s["snap"]["emp_no"] or "", s["snap"]["name"]))


def subject(sid: int) -> dict | None:
    return _subject(query_one("SELECT * FROM ap_subjects WHERE id=?", (sid,)))


def _snap(e: dict) -> str:
    return json.dumps({"emp_no": e["emp_no"], "name": e["name"], "dept": e["department"] or "", "rank": e["rank"] or "",
                       "title": e["title"] or ""}, ensure_ascii=False)


def _default_group(e: dict) -> str:
    t = f"{e['title'] or ''} {e['rank'] or ''}"
    if re.search(r"본부장|이사|상무|전무|부사장|사장|대표", t):
        return "exec"
    if re.search(r"팀장|그룹장|부서장|센터장|소장", t):
        return "lead"
    return "sales" if "영업" in (e["department"] or "") else "general"


def suggest_line(e: dict, people: list[dict]) -> list[int]:
    """직책과 부서 나무로 평가자 제안: 같은 부서의 장 → 위 부서의 장 … (3명까지). 없으면 빈 칸으로 두고 사람이 고릅니다."""
    path = next((r["path"] for r in dept_tree() if r["name"] == e["department"]), [e["department"]])
    rank = lambda p: 3 if re.search(r"본부장", p["title"] or "") else 2 if re.search(r"그룹장|센터장", p["title"] or "") else \
        1 if re.search(r"팀장|부서장|소장", p["title"] or "") else 0                      # noqa: E731
    mine, out = rank(e), []
    for dept in reversed(path):
        for p in sorted((p for p in people if p["department"] == dept and p["id"] != e["id"] and rank(p) > mine), key=rank):
            if p["id"] not in out:
                out.append(p["id"])
    return out[:3]


def pull_people(c: dict) -> tuple[int, int]:
    """임직원 현황에서 대상자를 다시 불러옴. 이미 정한 평가자·직무는 그대로, 처음 온 사람은 지난 평가의 설정을 이어받음."""
    c = _need(c, "준비")
    start, end = to_date(c["date_from"]), to_date(c["date_to"])
    now = today()
    people = [e for e in query("SELECT id, emp_no, name, email, department, rank, title, hire_date, resign_date, employment_type FROM employees")
              if in_service(e, max(start, min(now, date(9999, 12, 31))), date(9999, 12, 31))
              and not (to_date(e["hire_date"]) and to_date(e["hire_date"]) > end) and e["employment_type"] != "일용직"]
    have = {s["employee_id"]: s for s in subjects(c["id"])}
    added = 0
    with batch():
        for e in people:
            if e["id"] in have:
                execute("UPDATE ap_subjects SET snap=? WHERE id=?", (_snap(e), have.pop(e["id"])["id"]))
                continue
            last = _subject(query_one("SELECT s.* FROM ap_subjects s JOIN ap_cycles y ON y.id=s.cycle_id WHERE s.employee_id=? "
                                      "ORDER BY y.year DESC LIMIT 1", (e["id"],)))
            alive = {p["id"] for p in people}
            line = [i for i in last["line"] if i in alive] if last else suggest_line(e, people)
            execute("INSERT INTO ap_subjects(cycle_id, employee_id, snap, line, group_key, job_key) VALUES (?,?,?,?,?,?)",
                    (c["id"], e["id"], _snap(e), json.dumps(line), last["group_key"] if last else _default_group(e),
                     last["job_key"] if last else ""))
            added += 1
        for s in have.values():
            execute("DELETE FROM ap_subjects WHERE id=?", (s["id"],))
    audit("mgmt", "인사평가 대상 불러오기", str(c["year"]), f"추가 {added}명, 제외 {len(have)}명")
    return added, len(have)


def staff() -> list[dict]:
    """평가자로 고를 수 있는 재직자."""
    return [e for e in query("SELECT id, emp_no, name, department, title, email, hire_date, resign_date FROM employees ORDER BY name, emp_no")
            if in_service(e, today(), date(9999, 12, 31))]


def staff_label(e: dict) -> str:
    return f"{e['name']} ({e['emp_no']})"


def parse_line(vals: list[str], self_id: int, by_label: dict[str, int]) -> list[int]:
    out = []
    for v in (str(x or "").strip() for x in vals):
        if not v:
            continue
        eid = by_label.get(v)
        if not eid:
            raise AppraisalError(f"평가자 '{v[:30]}'을(를) 찾을 수 없습니다. 목록에서 골라 주세요")
        if eid == self_id:
            raise AppraisalError("본인을 평가자로 넣을 수 없습니다")
        if eid in out:
            raise AppraisalError("같은 평가자가 두 번 들어 있습니다")
        out.append(eid)
    return out


def _labels() -> dict[str, int]:
    st, names = staff(), {}
    for e in st:
        names.setdefault(e["name"], []).append(e["id"])
    return {**{n: i[0] for n, i in names.items() if len(i) == 1}, **{staff_label(e): e["id"] for e in st}}   # 이름만 넣어도 한 명뿐이면 인정


def save_people(c: dict, rows: list[dict]) -> int:
    """준비 단계의 표 한 번에 저장. rows: {id, line:[글자3], group, job, excluded}"""
    c = _need(c, "준비")
    labels, mine = _labels(), {s["id"]: s for s in subjects(c["id"])}
    with batch():
        for r in rows:
            s = mine.get(r["id"])
            if not s:
                continue
            try:
                line = parse_line(r["line"], s["employee_id"], labels)
            except AppraisalError as ex:
                raise AppraisalError(f"{s['snap']['name']}: {ex}") from ex
            if r["group"] not in c["policy"]["groups"] or (r["job"] and r["job"] not in c["jobs"]):
                raise AppraisalError(f"{s['snap']['name']}: 직무군·직무를 다시 골라 주세요")
            execute("UPDATE ap_subjects SET line=?, group_key=?, job_key=?, excluded=? WHERE id=?",
                    (json.dumps(line), r["group"], r["job"], 1 if r["excluded"] else 0, s["id"]))
    audit("mgmt", "인사평가 대상·평가자 저장", str(c["year"]), f"{len(rows)}명")
    return len(rows)


def checks(c: dict) -> list[str]:
    """발송 전에 고쳐야 할 것."""
    out, on = [], [s for s in subjects(c["id"]) if not s["excluded"]]
    mails = {e["id"]: e for e in query("SELECT id, name, email FROM employees")}
    if not on:
        out.append("평가 대상이 없습니다")
    for s in on:
        n = s["snap"]["name"]
        if not s["line"]:
            out.append(f"{n}: 1차 평가자가 없습니다 (평가할 사람이 없으면 '제외'에 표시)")
        if not s["job_key"]:
            out.append(f"{n}: 직무를 골라 주세요")
    for eid in sorted({s["employee_id"] for s in on} | {i for s in on for i in s["line"]}):
        e = mails.get(eid)
        if not e or not re.fullmatch(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+", e["email"] or ""):
            out.append(f"{e['name'] if e else '퇴사한 평가자'}: 임직원 현황에 메일 주소가 없거나 잘못되었습니다")
    return out


# ── 링크와 메일 ────────────────────────────────────────────────────────
def link_row(cid: int, eid: int) -> dict:
    r = query_one("SELECT * FROM ap_links WHERE cycle_id=? AND employee_id=?", (cid, eid))
    if not r:
        t = secrets.token_urlsafe(32)
        execute("INSERT INTO ap_links(cycle_id, employee_id, token_hash, token) VALUES (?,?,?,?)", (cid, eid, _hash(t), enc(t)))
        r = query_one("SELECT * FROM ap_links WHERE cycle_id=? AND employee_id=?", (cid, eid))
    return r


def notify(c: dict, eid: int, title: str, lines: list[str], base: str) -> str:
    """한 사람에게 안내 메일. 성공하면 빈 글자, 아니면 사유."""
    e, ln = _emp(eid), link_row(c["id"], eid)
    if not e or not e["email"]:
        return "메일 주소 없음"
    org = co_mod.name_for(eid)
    body = (f"{e['name']}님, 안녕하세요.\n\n" + "\n".join(lines) + f"\n\n아래 링크에서 열어 주세요.\n{base}/appraisal/{ln['token']}\n\n"
            "링크를 열면 이 메일 주소로 인증번호가 한 번 더 갑니다. 다른 사람에게 전달해도 열리지 않습니다.\n\n" + f"{org} 경영관리팀")
    try:
        mailer.send(e["email"], f"[{org}] {title}", body, plain=True)      # 참조로 남에게 가지 않게
    except mailer.MailError as ex:
        execute("UPDATE ap_links SET mail_error=? WHERE id=?", (str(ex)[:200], ln["id"]))
        return str(ex)
    execute("UPDATE ap_links SET mailed_at=?, mail_error=NULL WHERE id=?", (_now(), ln["id"]))
    return ""


def _due(c: dict, stage: int) -> str:
    return f" 마감은 {c['due'][f'd{stage}']}입니다." if c["due"].get(f"d{stage}") else ""


def open_cycle(c: dict):
    c = _need(c, "준비")
    p = checks(c)
    if p:
        raise AppraisalError(f"발송하기 전에 고칠 것이 {len(p)}건 있습니다", p)
    if not mailer.configured():
        raise AppraisalError("메일 서버가 설정되지 않았습니다 (환경설정 → 메일)")
    with batch():
        execute("UPDATE ap_cycles SET status='진행', opened_at=? WHERE id=? AND status='준비'", (_now(), c["id"]))
        for s in subjects(c["id"]):
            if not s["excluded"]:
                link_row(c["id"], s["employee_id"])
    audit("mgmt", "인사평가 평가지 발송", str(c["year"]))


def waiting(c: dict) -> dict[int, list[dict]]:
    """지금 차례인 사람 → 쓸 평가지 목록."""
    out: dict[int, list[dict]] = {}
    for s in subjects(c["id"]):
        if not s["excluded"] and s["step"] in ("s0", "s1", "s2", "s3"):
            st = int(s["step"][1])
            out.setdefault(s["employee_id"] if st == 0 else s["line"][st - 1], []).append(s)
    return out


def send_waiting(c: dict, base: str, only: int | None = None, remind: bool = True) -> tuple[int, list[str]]:
    """아직 안 쓴 사람에게 안내(재안내) 메일."""
    n, bad = 0, []
    for eid, ss in waiting(_need(c, "진행")).items():
        if only and eid != only:
            continue
        own, others = [s for s in ss if s["step"] == "s0"], [s for s in ss if s["step"] != "s0"]
        lines = []
        if own:
            lines.append(f"{c['year']}년 인사평가 자기평가를 작성해 주세요.{_due(c, 0)}")
        if others:
            lines.append(f"{c['year']}년 인사평가에서 평가하실 분이 {len(others)}명 있습니다.{_due(c, int(others[0]['step'][1]))}")
        err = notify(c, eid, f"{c['year']}년 인사평가 {'작성 안내' if not remind else '다시 안내'}", lines, base)
        if err:
            bad.append(f"{(_emp(eid) or {}).get('name', '?')}: {err}")
        else:
            n += 1
    audit("mgmt", "인사평가 안내 메일", str(c["year"]), f"{n}명, 실패 {len(bad)}명")
    return n, bad


def notify_turn(s: dict, base: str):
    """평가지가 넘어왔을 때 다음 사람에게. 평가자는 하루 한 번만(여러 명이 한꺼번에 내도 메일이 쌓이지 않게)."""
    c = cycle_by_id(s["cycle_id"])
    if c["status"] != "진행" or s["step"] not in ("s0", "s1", "s2", "s3") or not mailer.configured():
        return
    st = int(s["step"][1])
    eid = s["employee_id"] if st == 0 else s["line"][st - 1]
    if s["back_reason"]:
        who = "자기평가" if st == 0 else f"{s['snap']['name']}님의 평가"
        notify(c, eid, f"{c['year']}년 인사평가를 다시 확인해 주세요", [f"{who}가 돌아왔습니다. 사유는 링크에서 볼 수 있습니다."], base)
    elif (link_row(c["id"], eid)["mailed_at"] or "")[:10] != _now()[:10]:
        notify(c, eid, f"{c['year']}년 인사평가 작성 안내", [f"{c['year']}년 인사평가에서 평가하실 분이 있습니다.{_due(c, st)}"], base)


# ── 링크 여는 사람 확인 ────────────────────────────────────────────────
def load_link(token: str) -> dict | None:
    r = query_one("SELECT * FROM ap_links WHERE token_hash=?", (_hash(token),))
    e = _emp(r["employee_id"]) if r else None
    if not e or not in_service(e, today(), date(9999, 12, 31)):
        return None
    c = cycle_by_id(r["cycle_id"])
    return None if c["status"] == "준비" else {**r, "emp": e, "cycle": c}


def send_code(ln: dict):
    now, day = datetime.now(), _now()[:10]
    if ln["code_sent_at"] and (now - datetime.fromisoformat(ln["code_sent_at"])).total_seconds() < CODE_GAP_SEC:
        raise AppraisalError(f"방금 보냈습니다. {CODE_GAP_SEC}초 뒤에 다시 눌러 주세요")
    used = ln["code_count"] if (ln["code_sent_at"] or "")[:10] == day else 0
    if used >= CODE_PER_DAY:
        raise AppraisalError("오늘 인증번호를 너무 많이 보냈습니다. 경영관리팀에 문의해 주세요")
    code = f"{secrets.randbelow(10**6):06d}"
    execute("UPDATE ap_links SET code_mac=?, code_expires=?, code_fails=0, code_sent_at=?, code_count=? WHERE id=?",
            (mac("appraisal", ln["id"], code), (now + timedelta(minutes=CODE_MINUTES)).strftime("%Y-%m-%d %H:%M:%S"), _now(), used + 1, ln["id"]))
    try:
        mailer.send(ln["emp"]["email"], f"[인사평가] 인증번호 {code}",
                    f"인사평가 화면에 아래 번호를 넣어 주세요. {CODE_MINUTES}분 안에 한 번만 쓸 수 있습니다.\n\n    {code}\n\n"
                    "본인이 연 것이 아니면 이 번호를 누구에게도 알려 주지 마세요.", plain=True)
    except mailer.MailError as ex:
        raise AppraisalError("인증번호를 보내지 못했습니다. 경영관리팀에 문의해 주세요") from ex


def check_code(ln: dict, given: str) -> str:
    """맞으면 새 접속 열쇠를 돌려줌."""
    with batch():
        execute("UPDATE ap_links SET code_fails=code_fails+1 WHERE id=?", (ln["id"],))       # 먼저 세어 동시 시도도 막음
        r = query_one("SELECT * FROM ap_links WHERE id=?", (ln["id"],))
        ok = (r["code_mac"] and r["code_fails"] <= CODE_FAILS and r["code_expires"] > _now()
              and secrets.compare_digest(r["code_mac"], mac("appraisal", ln["id"], re.sub(r"\D", "", given or ""))))
        if ok:
            s = secrets.token_urlsafe(32)
            execute("UPDATE ap_links SET code_mac=NULL, session_hash=?, session_expires=?, opened_at=COALESCE(opened_at, ?) WHERE id=?",
                    (_hash(s), _session_end(), _now(), ln["id"]))
    if not ok:
        audit("mgmt", "인사평가 인증번호 실패", f"emp#{ln['employee_id']}")
        raise AppraisalError("인증번호가 맞지 않거나 시간이 지났습니다. 안 되면 번호를 다시 받아 주세요")
    audit("mgmt", "인사평가 링크 열기", f"emp#{ln['employee_id']}")
    return s


def _session_end() -> str:
    return (datetime.now() + timedelta(minutes=SESSION_MINUTES)).strftime("%Y-%m-%d %H:%M:%S")


def session_ok(ln: dict, cookie: str) -> bool:
    if not cookie or ln["session_hash"] != _hash(cookie) or (ln["session_expires"] or "") <= _now():
        return False
    execute("UPDATE ap_links SET session_expires=? WHERE id=?", (_session_end(), ln["id"]))
    return True


# ── 평가지 쓰기 ────────────────────────────────────────────────────────
def sheet(sid: int, stage: int) -> dict | None:
    return query_one("SELECT * FROM ap_sheets WHERE subject_id=? AND stage=?", (sid, stage))


def stage_of(s: dict, eid: int) -> int | None:
    """이 사람이 그 평가에서 맡은 차수 (0=본인). 관계없으면 None."""
    if s["excluded"]:
        return None
    return 0 if s["employee_id"] == eid else s["line"].index(eid) + 1 if eid in s["line"] else None


def form_of(c: dict, s: dict) -> dict:
    g, me = c["policy"]["groups"][s["group_key"]], sheet(s["id"], 0)
    goals = (me["body"] if me else {}).get("goals", [])
    one = lambda xs: [{**x, "weight": 1} for x in xs]                                   # noqa: E731
    comps = c["jobs"].get(s["job_key"], {}).get("comps", [])
    return {"weights": g["weights"], "group": g["name"], "items": {
        "kpi": [{"id": x["id"], "name": x["name"], "def": x["result"], "weight": x["weight"]} for x in goals],
        "job": [{**x, "weight": 1} for x in comps], "common": one(c["policy"]["common"]),
        "lead": one(c["policy"]["lead"]) if g["weights"].get("lead") else []}}


def _items(form: dict) -> list[tuple[str, dict]]:
    return [(a, i) for a, w in form["weights"].items() if w for i in form["items"][a]]


def _clean(b: dict, stage: int, c: dict, s: dict) -> dict:
    b = b if isinstance(b, dict) else {}
    sub = lambda k: b.get(k) if isinstance(b.get(k), dict) else {}                      # noqa: E731
    if stage == 0:
        goals, ids = [], set()
        for x in (b.get("goals") if isinstance(b.get("goals"), list) else [])[:MAX_GOALS]:
            if not isinstance(x, dict):
                continue
            gid = x.get("id") if re.fullmatch(r"k\d{1,4}", str(x.get("id"))) and x.get("id") not in ids else None
            gid = gid or next(f"k{n}" for n in range(1, 9999) if f"k{n}" not in ids and f"k{n}" not in {y.get("id") for y in b["goals"] if isinstance(y, dict)})
            ids.add(gid)
            try:
                w = float(x.get("weight") or 0)
            except (TypeError, ValueError):
                w = 0
            w = w if 0 <= w <= 100 else 0
            g = {"id": gid, "name": _text(x.get("name"), 100), "weight": int(w) if w == int(w) else round(w, 2), "result": _text(x.get("result"), 2000)}
            if g["name"] or g["result"] or g["weight"]:
                goals.append(g)
        return {"goals": goals, "narr": {q["id"]: _text(sub("narr").get(q["id"]), 3000) for q in c["policy"]["questions"]}}
    ids = {i["id"]: a for a, i in _items(form_of(c, s))}
    pts = {k: v for k, v in sub("points").items() if k in ids and ((type(v) is int and 1 <= v <= 5) or (v == "na" and ids[k] == "job"))}
    return {"points": pts, "reasons": {k: _text(v, 1000) for k, v in sub("reasons").items() if k in ids and _text(v, 1000)},
            "memo": _text(b.get("memo"), 3000), "feedback": _text(b.get("feedback"), 3000)}


def problems(body: dict, stage: int, c: dict, s: dict) -> list[str]:
    p = []
    if stage == 0:
        if not body["goals"]:
            p.append("올해의 주요 성과를 하나 이상 적어 주세요")
        for i, g in enumerate(body["goals"], 1):
            t = g["name"] or f"{i}번째 성과"
            if not g["name"]:
                p.append(f"{i}번째 성과의 이름을 적어 주세요")
            if not g["result"]:
                p.append(f"'{t}' 한 일과 결과를 적어 주세요")
            if not g["weight"] > 0:
                p.append(f"'{t}' 비중은 0보다 커야 합니다")
        tot = sum(D(g["weight"]) for g in body["goals"])
        if body["goals"] and tot != 100:
            p.append(f"성과 비중의 합계가 100%가 되어야 합니다 (지금 {tot:f}%)")
        return p + [f"'{q['title']}'을(를) 적어 주세요" for q in c["policy"]["questions"] if q["required"] and not body["narr"].get(q["id"])]
    form = form_of(c, s)
    for _, i in _items(form):
        v = body["points"].get(i["id"])
        if v is None:
            p.append(f"'{i['name']}' 점수를 골라 주세요")
        elif v in (1, 5, "na") and not body["reasons"].get(i["id"]):
            p.append(f"'{i['name']}' {'해당 없음' if v == 'na' else f'{v}점'}의 근거를 적어 주세요")
    if form["items"]["job"] and all(body["points"].get(i["id"]) == "na" for i in form["items"]["job"]):
        p.append("직무 역량을 모두 '해당 없음'으로 할 수 없습니다")
    return p + [f"{n}을 적어 주세요" for k, n in (("memo", "평가 의견"), ("feedback", "본인에게 전할 말")) if not body[k]]


def try_score(form: dict, body: dict) -> float | None:
    """쓰는 중에 보여 줄 내 점수. 아직 다 고르지 않았으면 None."""
    pts = (body or {}).get("points", {})
    if any(i["id"] not in pts for _, i in _items(form)):
        return None
    try:
        return round2(sheet_score(form, pts)["total"])
    except AppraisalError:
        return None


def _turn(sid: int, eid: int) -> tuple[dict, dict, int]:
    s = subject(sid)
    stage = stage_of(s, eid) if s else None
    if stage is None:
        raise AppraisalError("볼 수 없는 평가지입니다")
    c = cycle_by_id(s["cycle_id"])
    if c["status"] != "진행" or s["step"] != f"s{stage}":
        raise AppraisalError("지금은 고칠 수 없는 평가지입니다. 새로 고침해 주세요")
    return s, c, stage


def save(sid: int, eid: int, rev: int, data: dict) -> dict:
    with batch():
        execute("UPDATE ap_subjects SET step=step WHERE id=?", (sid,))              # 쓰기 잠금을 먼저 잡고 확인
        s, c, stage = _turn(sid, eid)
        old, body = sheet(sid, stage), _clean(data, stage, c, s)
        if (old["rev"] if old else 0) != rev:
            raise AppraisalError("다른 창에서 먼저 저장했습니다. 새로 고침한 뒤 이어서 써 주세요")
        if old:
            execute("UPDATE ap_sheets SET body=?, rev=rev+1, status='작성중', writer_id=?, updated_at=? WHERE id=?", (enc(body), eid, _now(), old["id"]))
        else:
            execute("INSERT INTO ap_sheets(subject_id, stage, writer_id, body, rev, updated_at) VALUES (?,?,?,?,1,?)", (sid, stage, eid, enc(body), _now()))
        p = problems(body, stage, c, s)
        score = try_score(form_of(c, s), body) if stage else None
    return {"rev": rev + 1, "at": _now()[11:16], "left": len(p), "score": score, "body": body if stage == 0 else None}


def _hist(s: dict, stage: int, action: str, body, reason: str = ""):
    execute("INSERT INTO ap_history(subject_id, stage, action, body, reason) VALUES (?,?,?,?,?)", (s["id"], stage, action, enc(body), enc(reason)))


def submit(sid: int, eid: int, rev: int) -> dict:
    with batch():
        execute("UPDATE ap_subjects SET step=step WHERE id=?", (sid,))
        s, c, stage = _turn(sid, eid)
        sh = sheet(sid, stage)
        if not sh or sh["rev"] != rev:
            raise AppraisalError("다른 창에서 먼저 저장했습니다. 새로 고침한 뒤 이어서 써 주세요")
        p = problems(sh["body"], stage, c, s)
        if p:
            raise AppraisalError(f"채워야 할 것이 {len(p)}건 있습니다", p)
        execute("UPDATE ap_sheets SET status='제출', submitted_at=?, rev=rev+1 WHERE id=?", (_now(), sh["id"]))
        _hist(s, stage, "제출", sh["body"])
        execute("UPDATE ap_subjects SET step=?, back_reason=NULL WHERE id=?", (f"s{stage + 1}" if stage < len(s["line"]) else "done", sid))
        audit("mgmt", f"인사평가 {STEP_LABEL[f's{stage}']} 제출", f"subject#{sid}", f"emp#{eid}")
    return subject(sid)


def _send_back(s: dict, stage: int, reason: str):
    sh = sheet(s["id"], stage)
    _hist(s, stage, "돌려보냄", sh["body"], reason)
    execute("UPDATE ap_sheets SET status='작성중', rev=rev+1 WHERE id=?", (sh["id"],))
    execute("UPDATE ap_subjects SET step=?, back_reason=?, adjust=NULL WHERE id=?", (f"s{stage}", enc(reason), s["id"]))


def give_back(sid: int, eid: int, reason: str) -> dict:
    reason = _text(reason, 500)
    if not reason:
        raise AppraisalError("돌려보내는 이유를 적어 주세요")
    with batch():
        execute("UPDATE ap_subjects SET step=step WHERE id=?", (sid,))
        s, _, stage = _turn(sid, eid)
        if stage == 0:
            raise AppraisalError("돌려보낼 수 없습니다")
        _send_back(s, stage - 1, reason)
        audit("mgmt", "인사평가 돌려보냄", f"subject#{sid}", f"emp#{eid}")
    return subject(sid)


# ── 경영관리팀: 조정·확정·공개 ─────────────────────────────────────────
def outcome(c: dict, s: dict) -> dict:
    """산정 점수와 (있으면) 조정 점수. 확정 뒤에는 저장해 둔 결과를 그대로 씀."""
    if s["step"] == "final":
        return s["result"]
    form = form_of(c, s)
    r = final_score([sheet_score(form, sheet(s["id"], i)["body"]["points"]) for i in range(1, len(s["line"]) + 1)], c["policy"])
    calc, a = r["score"], s["adjust"]
    if a:
        r = {**r, "score": a["score"], "grade": grade_of(a["score"], c["policy"]["grades"])}
    return {**r, "calc": calc, "adjusted": bool(a)}


def _own(s: dict, my_emp: int | None):
    """자기 평가는 자기가 볼 수도 고칠 수도 없음(본인 링크로만)."""
    if my_emp and s["employee_id"] == my_emp:
        raise AppraisalError("본인의 평가는 여기서 다룰 수 없습니다")


def adjust(sid: int, score: str, reason: str, by: str, my_emp: int | None):
    s = subject(sid)
    _own(s, my_emp)
    _need({"id": s["cycle_id"]}, "진행")
    if s["step"] != "done":
        raise AppraisalError("평가가 끝나고 확정하기 전에만 조정할 수 있습니다")
    if not str(score or "").strip():
        execute("UPDATE ap_subjects SET adjust=NULL WHERE id=? AND step='done'", (sid,))
        audit("mgmt", "인사평가 점수 조정 취소", f"subject#{sid}")
        return
    try:
        v = round2(D(str(score).strip()))
    except ArithmeticError as ex:
        raise AppraisalError("조정 점수는 숫자로 넣어 주세요") from ex
    if not 0 <= v <= 100:
        raise AppraisalError("조정 점수는 0~100점입니다")
    if not _text(reason, 1000):
        raise AppraisalError("조정하는 이유를 적어 주세요")
    execute("UPDATE ap_subjects SET adjust=? WHERE id=? AND step='done'", (enc({"score": v, "reason": _text(reason, 1000), "by": by, "at": _now()}), sid))
    audit("mgmt", "인사평가 점수 조정", f"subject#{sid}")


def reopen(sid: int, reason: str, my_emp: int | None) -> dict:
    reason = _text(reason, 500)
    if not reason:
        raise AppraisalError("다시 여는 이유를 적어 주세요")
    with batch():
        execute("UPDATE ap_subjects SET step=step WHERE id=?", (sid,))
        s = subject(sid)
        _own(s, my_emp)
        _need({"id": s["cycle_id"]}, "진행")
        if s["step"] != "done":
            raise AppraisalError("평가가 끝나고 확정하기 전에만 다시 열 수 있습니다")
        _send_back(s, len(s["line"]), reason)
        audit("mgmt", "인사평가 다시 열기", f"subject#{sid}")
    return subject(sid)


def change_line(sid: int, vals: list[str], reason: str, my_emp: int | None) -> dict:
    """진행 중 평가자 바꾸기(퇴사·휴직). 이미 낸 차수는 그대로 두어야 함."""
    with batch():
        execute("UPDATE ap_subjects SET step=step WHERE id=?", (sid,))
        s = subject(sid)
        _own(s, my_emp)
        _need({"id": s["cycle_id"]}, "진행")
        line = parse_line(vals, s["employee_id"], _labels())
        if not s["step"].startswith("s"):
            raise AppraisalError("평가가 끝난 사람입니다. 먼저 '다시 열기'를 해 주세요")
        st = int(s["step"][1])
        if line[:max(0, st - 1)] != s["line"][:max(0, st - 1)]:
            raise AppraisalError("이미 제출한 평가자는 바꿀 수 없습니다")
        if len(line) < max(1, st):
            raise AppraisalError("지금 차례인 평가자를 비울 수 없습니다")
        if not _text(reason, 300):
            raise AppraisalError("바꾸는 이유를 적어 주세요")
        for eid in line:
            if not (_emp(eid) or {}).get("email"):
                raise AppraisalError("새 평가자의 메일 주소가 임직원 현황에 없습니다")
        for i in range(max(1, st), 4):
            sh = sheet(sid, i)
            if sh and (i > len(line) or line[i - 1] != sh["writer_id"]):          # 앞 사람이 쓰던 초안은 이력으로 옮기고 비움
                _hist(s, i, "평가자 변경", sh["body"], reason)
                execute("DELETE FROM ap_sheets WHERE id=?", (sh["id"],))
        execute("UPDATE ap_subjects SET line=? WHERE id=?", (json.dumps(line), sid))
        audit("mgmt", "인사평가 평가자 변경", f"subject#{sid}", _text(reason, 300))
    return subject(sid)


def exclude(sid: int, reason: str, my_emp: int | None):
    s = subject(sid)
    _own(s, my_emp)
    _need({"id": s["cycle_id"]}, "진행")
    if s["step"] == "final":
        raise AppraisalError("확정한 뒤에는 바꿀 수 없습니다")
    if not s["excluded"] and not _text(reason, 300):
        raise AppraisalError("제외하는 이유를 적어 주세요")
    execute("UPDATE ap_subjects SET excluded=? WHERE id=?", (0 if s["excluded"] else 1, sid))
    audit("mgmt", "인사평가 다시 포함" if s["excluded"] else "인사평가 대상 제외", f"subject#{sid}", _text(reason, 300))


def publish(c: dict, by: str) -> int:
    """전원 확정하고 본인에게 공개."""
    with batch():
        execute("UPDATE ap_cycles SET status=status WHERE id=?", (c["id"],))
        c = _need(c, "진행")
        on = [s for s in subjects(c["id"]) if not s["excluded"]]
        left = sum(s["step"] != "done" for s in on)
        if left or not on:
            raise AppraisalError(f"평가가 끝나지 않은 사람이 {left}명 있습니다")
        for s in on:
            r = {**outcome(c, s), "by": by, "at": _now()}
            execute("UPDATE ap_subjects SET step='final', result=? WHERE id=?", (enc(r), s["id"]))
        execute("UPDATE ap_cycles SET status='공개', published_at=? WHERE id=?", (_now(), c["id"]))
        audit("mgmt", "인사평가 확정·공개", str(c["year"]), f"{len(on)}명")
    return len(on)


def send_results(c: dict, base: str) -> tuple[int, list[str]]:
    n, bad = 0, []
    for s in subjects(c["id"]):
        if not s["excluded"]:
            err = notify(c, s["employee_id"], f"{c['year']}년 인사평가 결과 안내",
                         [f"{c['year']}년 인사평가 결과가 나왔습니다. 이의가 있으면 {appeal_until(c)}까지 같은 화면에서 신청할 수 있습니다."], base)
            n += not err
            if err:
                bad.append(f"{s['snap']['name']}: {err}")
    return n, bad


def appeal_until(c: dict) -> str:
    return (date.fromisoformat(c["published_at"][:10]) + timedelta(days=c["policy"]["appealDays"])).isoformat()


def appeal(sid: int, eid: int, text: str):
    s = subject(sid)
    if not s or s["employee_id"] != eid or s["excluded"]:
        raise AppraisalError("볼 수 없는 평가지입니다")
    c = _need({"id": s["cycle_id"]}, "공개")
    if today().isoformat() > appeal_until(c):
        raise AppraisalError("이의신청 기간이 지났습니다")
    if not _text(text, 3000):
        raise AppraisalError("이의 내용과 근거를 적어 주세요")
    if query_one("SELECT 1 x FROM ap_appeals WHERE subject_id=?", (sid,)):
        raise AppraisalError("이미 이의신청을 하셨습니다")
    execute("INSERT INTO ap_appeals(subject_id, text) VALUES (?,?)", (sid, enc(_text(text, 3000))))
    audit("mgmt", "인사평가 이의신청", f"subject#{sid}")


def appeals(c: dict) -> list[dict]:
    rows = query("SELECT a.* FROM ap_appeals a JOIN ap_subjects s ON s.id=a.subject_id WHERE s.cycle_id=? ORDER BY a.id", (c["id"],))
    return [{**a, "subject": subject(a["subject_id"])} for a in rows]


def decide_appeal(aid: int, accept: bool, score: str, reply: str, by: str, my_emp: int | None) -> dict:
    with batch():
        execute("UPDATE ap_appeals SET status=status WHERE id=?", (aid,))
        a = query_one("SELECT * FROM ap_appeals WHERE id=?", (aid,))
        if not a or a["status"] != "접수":
            raise AppraisalError("이미 처리한 이의신청입니다")
        s = subject(a["subject_id"])
        _own(s, my_emp)
        if my_emp in s["line"]:
            raise AppraisalError("이 사람을 평가한 분은 이의신청을 처리할 수 없습니다")
        c = _need({"id": s["cycle_id"]}, "공개")
        if not _text(reply, 2000):
            raise AppraisalError("본인에게 보일 답변을 적어 주세요")
        if accept:
            try:
                v = round2(D(str(score).strip()))
            except ArithmeticError as ex:
                raise AppraisalError("바꿀 점수를 숫자로 넣어 주세요") from ex
            if not 0 <= v <= 100:
                raise AppraisalError("점수는 0~100점입니다")
            _hist(s, 9, "이의신청 반영 전 결과", s["result"])
            r = {**s["result"], "score": v, "grade": grade_of(v, c["policy"]["grades"]), "adjusted": True, "by": by, "at": _now()}
            execute("UPDATE ap_subjects SET result=?, ack_at=NULL WHERE id=?", (enc(r), s["id"]))
        execute("UPDATE ap_appeals SET status=?, reply=?, decided_by=?, decided_at=? WHERE id=?",
                ("받아들임" if accept else "기각", enc(_text(reply, 2000)), by, _now(), aid))
        audit("mgmt", "인사평가 이의신청 처리", f"subject#{s['id']}", "받아들임" if accept else "기각")
    return s


def close(c: dict):
    c = _need(c, "공개")
    if any(a["status"] == "접수" for a in appeals(c)):
        raise AppraisalError("처리하지 않은 이의신청이 있습니다")
    if today().isoformat() <= appeal_until(c):
        raise AppraisalError(f"이의신청 기간({appeal_until(c)}까지)이 끝난 뒤에 마감할 수 있습니다")
    execute("UPDATE ap_cycles SET status='종료' WHERE id=?", (c["id"],))
    audit("mgmt", "인사평가 마감", str(c["year"]))


def push_grades(c: dict, by: str) -> tuple[int, list[str]]:
    """확정 등급을 같은 해 연봉조정의 등급 칸에. 그 화면의 추가 조정·메모는 그대로 둠."""
    from app.modules.mgmt import review
    c = _need(c, "공개", "종료")
    rc = review.get(c["year"]) or review.create(c["year"], by)
    names, cur, inside = {g for g, _ in rc["grades"]}, review.items(rc), {e["id"] for e in review.members(rc)}
    rows, out = [], []
    for s in subjects(c["id"]):
        if s["excluded"]:
            continue
        g = s["result"]["grade"]
        if g not in names:
            raise AppraisalError(f"연봉조정에 '{g}' 등급이 없습니다. 연봉조정의 등급 가산에 먼저 넣어 주세요")
        if s["employee_id"] not in inside:
            out.append(s["snap"]["name"])
            continue
        it = cur.get(s["employee_id"]) or {}
        rows.append({"employee_id": s["employee_id"], "grade": g, "add_rate": it.get("add_rate"), "final_rate": it.get("final_rate"),
                     "comment": it.get("comment") or "", "evaluator": it.get("evaluator") or "인사평가"})
    try:
        n = review.save_items(rc, rows, by)
    except review.ReviewError as ex:
        raise AppraisalError(str(ex)) from ex
    execute("UPDATE ap_cycles SET pushed_at=? WHERE id=?", (_now(), c["id"]))
    return n, out


def dept_label(s: dict) -> str:
    return dept_path(s["snap"]["dept"])
