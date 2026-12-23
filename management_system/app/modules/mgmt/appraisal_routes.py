"""인사평가 화면: 경영관리팀(/mgmt/appraisal)과 직원·평가자(/appraisal/{링크}, 로그인 없이 링크+메일 인증번호)."""
import re

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.common import templates, today
from app.config import settings
from app.db import audit, dept_scope, execute, query, query_one
from app.modules.hr import signing
from app.modules.hr.routes import _csv_response
from app.modules.mgmt import appraisal as ap
from app.modules.mgmt.common import depts
from app.modules.mgmt.routes import _go, _render, _who, _year
from app.security import door

router = APIRouter(prefix="/mgmt/appraisal")
public_router = APIRouter(prefix="/appraisal")
COOKIE = "bms_appraisal"


def _my_emp(request: Request) -> int | None:
    """로그인한 담당자 본인의 직원 번호(회사 메일로 맞춤) — 자기 평가를 못 보게 하는 데 씀."""
    mail = (request.state.user.get("email") or "").strip().lower()
    if not mail:
        return None
    # 직원 메일은 암호화되어 있어 SQL 로는 비교할 수 없음 → 풀어서 비교
    return next((e["id"] for e in query("SELECT id, email FROM employees WHERE COALESCE(resign_date,'')=''")
                 if (e["email"] or "").strip().lower() == mail), None)


# ── 경영관리팀 ─────────────────────────────────────────────────────────
@router.get("", response_class=HTMLResponse)
def home(request: Request, year: int | None = None, department: str = ""):
    cs = ap.cycles()
    y = year or (cs[0]["year"] if cs else today().year)
    c = ap.cycle(y)
    ctx = {"cycles": cs, "year": y, "c": c, "department": department, "depts": depts(), "AREAS": ap.AREAS, "STEP": ap.STEP_LABEL,
           "problems": [], "STATUSES": ap.STATUSES}
    if c:
        me, scope = _my_emp(request), dept_scope(department)
        every = ap.subjects(c["id"])
        people = {e["id"]: e for e in ap.staff()}
        rows = []
        for s in every:
            if department and s["snap"]["dept"] not in scope:
                continue
            s["mine"] = s["employee_id"] == me
            s["names"] = [people[i]["name"] if i in people else "(퇴사)" for i in s["line"]]
            s["labels"] = [ap.staff_label(people[i]) if i in people else "" for i in s["line"]] + [""] * (3 - len(s["line"]))
            s["out"] = ap.outcome(c, s) if s["step"] in ("done", "final") and not s["excluded"] and not s["mine"] else None
            if c["status"] != "준비":
                ln = query_one("SELECT mailed_at, opened_at, mail_error FROM ap_links WHERE cycle_id=? AND employee_id=?",
                               (c["id"], s["employee_id"]))
                s["link"] = ln or {}
            rows.append(s)
        on = [s for s in every if not s["excluded"]]
        dist = {}
        if on and all(s["step"] in ("done", "final") for s in on):
            for s in on:
                g = ap.outcome(c, s)["grade"]
                dist[g] = dist.get(g, 0) + 1
        ctx.update(rows=rows, total=len(on), counts={k: sum(s["step"] == k for s in on) for k in ap.STEP_LABEL}, dist=dist,
                   staff=[ap.staff_label(e) for e in people.values()], appeals=[a for a in ap.appeals(c) if a["subject"]["employee_id"] != me],
                   problems=ap.checks(c) if c["status"] == "준비" else [], until=ap.appeal_until(c) if c["published_at"] else "")
    ctx["link_base"], ctx["door"] = base_url(request), bool(door.url())
    return _render(request, "mgmt/appraisal.html", ctx, "mgmt.appraisal")


@router.post("/create")
async def create(request: Request):
    y = _year((await request.form()).get("year"), today().year)
    ap.create(y)
    return _go(f"/mgmt/appraisal?year={y}", f"{y}년 인사평가를 만들고 임직원 현황에서 대상자를 불러왔습니다")


def base_url(request: Request) -> str:
    """메일 링크의 앞부분: 평가지 전용 주소가 있으면 그것, 없으면 다른 메일과 같은 주소."""
    return door.url() or signing.base_url(request)


def _tail(bad: list[str]) -> str:
    return f" · 보내지 못한 사람 {len(bad)}명: {', '.join(bad[:5])}" if bad else ""


@router.post("/{year}/do/{action}")
async def act(request: Request, year: int, action: str):
    """평가 전체에 하는 일."""
    c, f, base, who = ap.cycle(year), await request.form(), base_url(request), _who(request)
    url = f"/mgmt/appraisal?year={year}"
    if not c:
        return _go("/mgmt/appraisal", "그 해 인사평가가 없습니다")
    try:
        if action == "setup":
            ap.save_setup(c, dict(f))
            msg = "기준과 일정을 저장했습니다"
        elif action == "pull":
            a, r = ap.pull_people(c)
            msg = f"임직원 현황에서 다시 불러왔습니다 (새로 {a}명, 뺀 사람 {r}명)"
        elif action == "people":
            rows = [{"id": int(i), "line": [f.get(f"l{n}_{i}") for n in (1, 2, 3)], "group": f.get(f"g_{i}"), "job": f.get(f"j_{i}") or "",
                     "excluded": bool(f.get(f"x_{i}"))} for i in f.getlist("sid") if str(i).isdigit()]
            msg = f"{ap.save_people(c, rows)}명을 저장했습니다"
        elif action == "send":
            ap.open_cycle(c)
            n, bad = await run_in_threadpool(ap.send_waiting, ap.cycle(year), base, None, False)
            msg = f"평가지를 {n}명에게 보냈습니다" + _tail(bad)
        elif action == "remind":
            n, bad = await run_in_threadpool(ap.send_waiting, c, base)
            msg = f"아직 안 쓴 {n}명에게 다시 안내했습니다" + _tail(bad)
        elif action == "publish":
            if request.state.user["role"] != "admin":
                raise ap.AppraisalError("확정·공개는 시스템관리자만 할 수 있습니다")
            n = ap.publish(c, who)
            m, bad = await run_in_threadpool(ap.send_results, ap.cycle(year), base)
            msg = f"{n}명을 확정하고 {m}명에게 결과 안내를 보냈습니다" + _tail(bad)
        elif action == "push":
            n, out = await run_in_threadpool(ap.push_grades, c, who)
            msg = f"{year}년 연봉조정에 {n}명의 등급을 넣었습니다" + (f" · 연봉조정 대상이 아닌 사람: {', '.join(out[:5])}" if out else "")
        elif action == "close":
            ap.close(c)
            msg = "마감했습니다"
        else:
            msg = "알 수 없는 요청입니다"
    except ap.AppraisalError as ex:
        msg = str(ex)
    return _go(url, msg)


@router.get("/{year}/result.csv")
def result_csv(request: Request, year: int):
    c, me = ap.cycle(year), _my_emp(request)
    out = [["부서", "사번", "성명", "직급", "직무군", "상태", "산정 점수", "최종 점수", "등급", "1차", "2차", "3차", *ap.AREAS.values()]]
    for s in ap.subjects(c["id"]) if c else []:
        if s["excluded"] or s["employee_id"] == me:
            continue
        o, p = ap.outcome(c, s) if s["step"] in ("done", "final") else None, s["snap"]
        out.append([p["dept"], p["emp_no"], p["name"], p["rank"], c["policy"]["groups"][s["group_key"]]["name"], ap.STEP_LABEL[s["step"]]] + (
            [o["calc"], o["score"], o["grade"], *(o["stages"] + ["", ""])[:3], *[o["areas"].get(a, "") for a in ap.AREAS]] if o else []))
    audit("mgmt", "인사평가 결과 내려받기", str(year), f"{len(out) - 1}명")
    return _csv_response(out, f"인사평가_{year}.csv")


@router.get("/person/{sid}", response_class=HTMLResponse)
def person(request: Request, sid: int):
    s = ap.subject(sid)
    if not s:
        return _go("/mgmt/appraisal", "찾을 수 없습니다")
    c = ap.cycle_by_id(s["cycle_id"])
    if s["employee_id"] == _my_emp(request):
        return _go(f"/mgmt/appraisal?year={c['year']}", "본인의 평가는 여기서 볼 수 없습니다. 메일로 받은 링크에서 확인해 주세요")
    audit("mgmt", "인사평가 열람", f"subject#{sid}")
    people = {e["id"]: e for e in ap.staff()}
    return _render(request, "mgmt/appraisal_person.html", {
        "c": c, "s": s, "form": ap.form_of(c, s), "sheets": _sheets(s, 3), "AREAS": ap.AREAS, "STEP": ap.STEP_LABEL, "SCALE": c["policy"]["scale"],
        "names": [people[i]["name"] if i in people else "(퇴사)" for i in s["line"]],
        "labels": [ap.staff_label(people[i]) if i in people else "" for i in s["line"]] + [""] * (3 - len(s["line"])),
        "staff": [ap.staff_label(e) for e in people.values()], "out": ap.outcome(c, s) if s["step"] in ("done", "final") else None}, "mgmt.appraisal")


@router.post("/person/{sid}/{action}")
async def person_act(request: Request, sid: int, action: str):
    s, f, me = ap.subject(sid), await request.form(), _my_emp(request)
    if not s:
        return _go("/mgmt/appraisal", "찾을 수 없습니다")
    try:
        if action == "adjust":
            ap.adjust(sid, f.get("score"), f.get("reason"), _who(request), me)
            msg = "조정 점수를 저장했습니다"
        elif action == "reopen":
            await run_in_threadpool(ap.notify_turn, ap.reopen(sid, f.get("reason"), me), base_url(request))
            msg = "마지막 평가자에게 다시 열었습니다"
        elif action == "line":
            await run_in_threadpool(ap.notify_turn, ap.change_line(sid, [f.get(f"l{n}") for n in (1, 2, 3)], f.get("reason"), me), base_url(request))
            msg = "평가자를 바꿨습니다"
        elif action == "exclude":
            ap.exclude(sid, f.get("reason"), me)
            msg = "저장했습니다"
        elif action == "remind":
            c = ap.cycle_by_id(s["cycle_id"])
            who = next((e for e, ss in ap.waiting(c).items() if any(x["id"] == sid for x in ss)), None)
            n, bad = await run_in_threadpool(ap.send_waiting, c, base_url(request), who) if who else (0, [])
            msg = "안내 메일을 보냈습니다" if n else "보내지 못했습니다" + _tail(bad)
        else:
            msg = "알 수 없는 요청입니다"
    except ap.AppraisalError as ex:
        msg = str(ex)
    return _go(f"/mgmt/appraisal/person/{sid}", msg)


@router.post("/appeal/{aid}")
async def appeal_decide(request: Request, aid: int):
    f, back = await request.form(), "/mgmt/appraisal"
    try:
        s = ap.decide_appeal(aid, f.get("accept") == "1", f.get("score"), f.get("reply"), _who(request), _my_emp(request))
        c = ap.cycle_by_id(s["cycle_id"])
        back = f"/mgmt/appraisal?year={c['year']}"
        err = await run_in_threadpool(ap.notify, c, s["employee_id"], f"{c['year']}년 인사평가 이의신청 답변", ["이의신청에 대한 답변이 등록되었습니다."], base_url(request))
        msg = "이의신청을 처리했습니다" + (f" · 안내 메일 실패: {err}" if err else "")
    except ap.AppraisalError as ex:
        msg = str(ex)
    return _go(back, msg)


# ── 직원·평가자 (로그인 없이 링크 + 메일 인증번호) ─────────────────────
def _page(request: Request, name: str, ctx: dict):
    return templates.TemplateResponse(request, name, {"subtitle": "인사평가", **ctx})


def _msg(request: Request, text: str):
    return _page(request, "sign/message.html", {"title": "인사평가", "text": text})


def _sheets(s: dict, upto: int) -> list[dict]:
    """제출된 평가지만 (쓰는 중인 내용은 남에게 보이지 않음)."""
    got = [ap.sheet(s["id"], i) for i in range(upto + 1)]
    return [x for x in got if x and x["status"] == "제출"]


BAD_LINK = "유효하지 않은 링크입니다. 경영관리팀에 문의해 주세요."


@public_router.get("/{token}", response_class=HTMLResponse)
def box(request: Request, token: str):
    ln = ap.load_link(token)
    if not ln:
        return _msg(request, BAD_LINK)
    if not ap.session_ok(ln, request.cookies.get(COOKIE, "")):
        return _page(request, "sign/appraisal_code.html", {"token": token, "mail": re.sub(r"^(.{2})[^@]*", r"\1***", ln["emp"]["email"] or ""),
                                                           "sent": False, "error": ""})
    c, eid = ln["cycle"], ln["employee_id"]
    mine, others = None, []
    for s in ap.subjects(c["id"]):
        st = ap.stage_of(s, eid)
        if st == 0:
            mine = s
        elif st:
            sh = ap.sheet(s["id"], st)
            now = int(s["step"][1]) if s["step"] in ("s0", "s1", "s2", "s3") else 9
            others.append({**s, "stage": st, "state": "작성할 차례" if now == st and c["status"] == "진행" else "제출함" if sh and sh["status"] == "제출" else
                           "앞 단계 진행 중" if now < st else "작성 안 함", "turn": now == st and c["status"] == "진행"})
    others.sort(key=lambda s: not s["turn"])
    return _page(request, "sign/appraisal_box.html", {"token": token, "c": c, "me": ln["emp"], "mine": mine, "others": others, "STEP": ap.STEP_LABEL})


@public_router.post("/{token}/code", response_class=HTMLResponse)
async def code(request: Request, token: str):
    """code 칸이 비어 있으면 번호 보내기, 있으면 확인."""
    ln, f = ap.load_link(token), await request.form()
    if not ln:
        return _msg(request, BAD_LINK)
    given, error, sent = str(f.get("code") or "").strip(), "", True
    try:
        if given:
            key = ap.check_code(ln, given)
            res = RedirectResponse(f"/appraisal/{token}", status_code=303)
            res.set_cookie(COOKIE, key, httponly=True, samesite="lax", secure=settings.secure_cookie, path="/appraisal")
            return res
        await run_in_threadpool(ap.send_code, ln)
    except ap.AppraisalError as ex:
        error = str(ex)
        sent = bool(given or ln["code_sent_at"])
    return _page(request, "sign/appraisal_code.html", {"token": token, "mail": re.sub(r"^(.{2})[^@]*", r"\1***", ln["emp"]["email"] or ""),
                                                       "sent": sent, "error": error})


@public_router.get("/{token}/s/{sid}", response_class=HTMLResponse)
def paper(request: Request, token: str, sid: int):
    ln = ap.load_link(token)
    if not ln or not ap.session_ok(ln, request.cookies.get(COOKIE, "")):
        return RedirectResponse(f"/appraisal/{token}", status_code=303)
    s, eid = ap.subject(sid), ln["employee_id"]
    st = ap.stage_of(s, eid) if s and s["cycle_id"] == ln["cycle_id"] else None
    if st is None:
        return _msg(request, "볼 수 없는 평가지입니다.")
    c = ln["cycle"]
    now = int(s["step"][1]) if s["step"] in ("s0", "s1", "s2", "s3") else 9
    edit = c["status"] == "진행" and now == st
    if st and not edit and not (ap.sheet(sid, st) or {}).get("status") == "제출":
        return _msg(request, "아직 평가할 차례가 아닙니다." if now < st else "볼 수 없는 평가지입니다.")
    sh = ap.sheet(sid, st)
    ctx = {"token": token, "c": c, "s": s, "stage": st, "edit": edit, "rev": sh["rev"] if sh else 0, "body": sh["body"] if sh else {}, "STEP": ap.STEP_LABEL,
           "AREAS": ap.AREAS, "SCALE": c["policy"]["scale"], "job": c["jobs"].get(s["job_key"], {}), "result": None, "appeal": None, "form": None, "sheets": []}
    if st:
        # 평가자는 자기 차수까지만: 뒤 차수의 점수와 최종 결과는 보이지 않음
        form = ap.form_of(c, s)
        ctx.update(form=form, sheets=_sheets(s, st - 1 if edit else st), score=ap.try_score(form, ctx["body"]))
        audit("mgmt", "인사평가 평가지 열람", f"subject#{sid}", f"emp#{eid}")
        return _page(request, "sign/appraisal_review.html", ctx)
    if s["step"] == "final" and c["status"] in ("공개", "종료"):
        last = ap.sheet(sid, len(s["line"]))
        execute("UPDATE ap_subjects SET seen_at=COALESCE(seen_at, ?) WHERE id=?", (ap._now(), sid))
        ctx.update(result=s["result"], feedback=[(i, ap.sheet(sid, i)["body"]["feedback"]) for i in range(1, len(s["line"]) + 1)] if last else [],
                   appeal=query_one("SELECT * FROM ap_appeals WHERE subject_id=?", (sid,)), until=ap.appeal_until(c),
                   can_appeal=c["status"] == "공개" and today().isoformat() <= ap.appeal_until(c))
    return _page(request, "sign/appraisal_self.html", ctx)


@public_router.post("/{token}/s/{sid}/{action}")
async def paper_act(request: Request, token: str, sid: int, action: str):
    """자동 저장·제출·돌려보내기·이의신청·결과 확인 (모두 JSON)."""
    ln = ap.load_link(token)
    if not ln or not ap.session_ok(ln, request.cookies.get(COOKIE, "")):
        return JSONResponse({"ok": False, "message": "시간이 지나 연결이 끊겼습니다. 링크를 새 창에서 다시 연 뒤 이 화면에서 다시 저장해 주세요"}, status_code=401)
    s, eid = ap.subject(sid), ln["employee_id"]
    if not s or s["cycle_id"] != ln["cycle_id"]:
        return JSONResponse({"ok": False, "message": "볼 수 없는 평가지입니다"}, status_code=404)
    try:
        b = await request.json()
        rev = int(b.get("rev") or 0)
    except (ValueError, TypeError, AttributeError):
        return JSONResponse({"ok": False, "message": "잘못된 요청입니다"}, status_code=400)
    out = {}
    try:
        if action == "save":
            out = ap.save(sid, eid, rev, b.get("data"))
        elif action == "submit":
            await run_in_threadpool(ap.notify_turn, ap.submit(sid, eid, rev), base_url(request))
        elif action == "return":
            await run_in_threadpool(ap.notify_turn, ap.give_back(sid, eid, b.get("reason")), base_url(request))
        elif action == "appeal":
            ap.appeal(sid, eid, b.get("reason"))
        elif action == "ack" and s["employee_id"] == eid and s["step"] == "final":
            execute("UPDATE ap_subjects SET ack_at=COALESCE(ack_at, ?) WHERE id=?", (ap._now(), sid))
        else:
            return JSONResponse({"ok": False, "message": "잘못된 요청입니다"}, status_code=400)
    except ap.AppraisalError as ex:
        return JSONResponse({"ok": False, "message": str(ex), "problems": ex.problems}, status_code=409 if action == "save" else 400)
    return {"ok": True, **out}
