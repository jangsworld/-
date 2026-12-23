"""BMS 경영관리업무시스템 FastAPI 애플리케이션."""
import logging
import os
from collections import Counter
from contextlib import asynccontextmanager
from logging.handlers import TimedRotatingFileHandler
from urllib.parse import quote, urlencode

from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse, HTMLResponse
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.common import templates
from app.config import APP_DIR, SYSTEM_CODE, SYSTEM_NAME, settings
from app.db import audit, init_db, get_settings, set_setting, DEFAULT_SETTINGS, DEPT_LEVELS, dept_tree, dept_text, dept_path, dept_scope, get_codes
from app.modules import MODULES
from app import brand, mailer
from app import company as company_mod
from app import archive, archive_ops, trash
from app import files as files_mod
from app.files import router as files_router
from app.trash_routes import router as trash_router
from app.modules.ga import cartax, company as company_alerts, contract_intake
from app.modules.ga.constants import ASSET_BEHAVIORS
from app.modules.hr import intake, repo as hr_repo
from app.modules.hr.routes import router as hr_router
from app.modules.hr.signing import router as sign_router
from app.modules.hr.leave_routes import router as leave_router, public_router as leave_public_router
from app.modules.hr.ecount_routes import router as ecount_router
from app.modules.hr.dual_routes import router as dual_router
from app.modules.hr.salary_routes import router as salary_router
from app.modules.hr.appoint_routes import router as appoint_router
from app.modules.hr.offboard_routes import onboard_router, router as offboard_router
from app.modules.hr.health_routes import router as health_router
from app.modules.ga.routes import router as ga_router, public_router as ga_public_router
from app.modules.ga.fleet_routes import router as fleet_router, public_router as fleet_public_router
from app.modules.ga import repo as ga_repo
from app.modules.mgmt import fin as mgmt_fin
from app.modules.mgmt.routes import router as mgmt_router, company_router
from app.modules.mgmt.appraisal_routes import router as appraisal_router, public_router as appraisal_public_router
from app.security import auth
from app.security.middleware import SecurityMiddleware, BodyLimitMiddleware
from app.security.crypto import enc
from app.security.routes import router as auth_router

log = logging.getLogger("bms")
INITIAL_PW_FILE = os.path.join(settings.secrets_dir, "initial_admin_password.txt")


def _setup_logging():
    os.makedirs(settings.log_dir, exist_ok=True)
    h = TimedRotatingFileHandler(os.path.join(settings.log_dir, "bms.log"), when="midnight", backupCount=400,
                                 encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)


def _bootstrap_admin():
    """사용자가 한 명도 없으면 초기 관리자(admin) 생성 + 임시 비밀번호를 콘솔·비밀폴더 파일로 1회 안내."""
    if auth.count_users():
        return
    pw = os.environ.get("BMS_INITIAL_ADMIN_PASSWORD") or auth.generate_temp_password()
    auth.create_user("admin", "시스템관리자", "admin", pw, must_change=True)
    os.makedirs(settings.secrets_dir, exist_ok=True)
    with open(INITIAL_PW_FILE, "w", encoding="utf-8") as f:
        f.write(f"BMS 초기 관리자 계정\n아이디: admin\n임시 비밀번호: {pw}\n"
                "최초 로그인 시 비밀번호 변경·2단계 인증 등록 후 이 파일은 자동 삭제됩니다.\n")
    print(f"\n  👤 초기 관리자 계정 생성: admin / {pw}")
    print(f"     (같은 내용이 {INITIAL_PW_FILE} 에 저장됨. 최초 로그인 후 자동 삭제)\n")


@asynccontextmanager
async def lifespan(_app):
    from app.seed import ensure_templates, seed_sample, seed_ga_sample, upgrade_cert_templates
    _setup_logging()
    is_new = init_db()
    os.makedirs(os.path.join(os.path.dirname(settings.db_path), "asset_photos"), exist_ok=True)   # 백업 대상
    ensure_templates()
    upgrade_cert_templates()
    from app.modules.mgmt.review import convert_overrides
    convert_overrides()
    ga_repo.ensure_event_rules()
    if is_new and settings.seed_sample:
        seed_sample()
        seed_ga_sample()
    _bootstrap_admin()
    auth.purge_expired()
    try:
        from app.modules.hr import repo as hr_repo
        moved = hr_repo.split_hire_route_once()
        if moved:
            log.info("채용경로 분리: %s명", moved)
        filled = hr_repo.backfill_employee_codes_once()
        if filled:
            log.info("구분값 자동 추가(기존 자료): %s", {g: len(v) for g, v in filled.items()})
        ga_repo.ensure_qr_tokens()
        from app.modules.hr import ecount
        ecount.baseline_once()
    except Exception:   # 정리 작업 실패로 시스템이 안 뜨는 일은 없게
        log.exception("시작 시 자료 정리 실패")
    log.info("BMS started on port %s", settings.port)
    if settings.employee_drafts:
        intake.start_worker()
    cartax.start_worker()
    if settings.contract_drafts:
        contract_intake.start_worker()
    company_alerts.start_worker()          # 회사 관리 만기 알림 메일
    archive.start_worker()                 # 차량 점검 사진을 보관함으로 (놓친 것 다시)
    from app.modules.hr import appoint
    appoint.start_worker()                 # 예정 인사발령: 발령일에 자동 적용
    trash.start_worker()                   # 휴지통: 60일 지난 자료 자동 완전삭제
    yield
    intake.stop_worker()
    cartax.stop_worker()
    contract_intake.stop_worker()
    company_alerts.stop_worker()
    archive.stop_worker()
    appoint.stop_worker()
    trash.stop_worker()


app = FastAPI(title=SYSTEM_NAME, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SecurityMiddleware)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
app.add_middleware(BodyLimitMiddleware)          # 가장 바깥: 실제 받은 바이트로 크기 제한
app.mount("/static", StaticFiles(directory=os.path.join(APP_DIR, "static")), name="static")
app.include_router(auth_router)
app.include_router(leave_router)
app.include_router(ecount_router)
app.include_router(dual_router)
app.include_router(salary_router)
app.include_router(appoint_router)
app.include_router(offboard_router)
app.include_router(onboard_router)
app.include_router(health_router)
app.include_router(leave_public_router)
app.include_router(hr_router)
app.include_router(sign_router)
app.include_router(files_router)
app.include_router(trash_router)
app.include_router(appraisal_router)
app.include_router(appraisal_public_router)
app.include_router(mgmt_router)
app.include_router(company_router)        # /ga/company: 일반 총무 경로보다 먼저
app.include_router(fleet_router)          # /ga/vehicles/labels 등: 일반 차량 경로보다 먼저
app.include_router(ga_router)
app.include_router(fleet_public_router)
app.include_router(ga_public_router)

templates.env.globals["MODULES"] = MODULES
templates.env.globals["SYSTEM_CODE"] = SYSTEM_CODE
templates.env.globals["company"] = lambda: get_settings().get("company_name", "")
templates.env.globals["co"] = company_mod          # 두 회사 구분: 탭·배지 (app/company.py)
templates.env.globals["CO_TAB_PATHS"] = {it["url"] for m in MODULES if m["key"] in ("home", "hr", "ga") for it in m.get("menus", []) if it.get("url")} \
    | {"/hr/insurances", "/hr/ecount"}
templates.env.globals["att_counts"] = archive.counts   # 메뉴별 붙임 서류 수 {대상 번호: 개수}
templates.env.globals["pending_for"] = files_mod.pending_for   # 폴더에 새로 넣었지만 대장에 없는 파일 알림
templates.env.globals["pending_map"] = archive.pending_map
templates.env.globals["brand_css"] = brand.css     # 증명서 도장·로고 자리 (정해진 글자로만 만들어지는 CSS)
templates.env.globals["ROLE_NAMES"] = auth.ROLES
templates.env.globals["dept_text"] = dept_text     # 부서 선택 목록: 하위 부서 들여쓰기
templates.env.globals["dept_path"] = dept_path
templates.env.globals["dept_scope"] = dept_scope


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    if request.url.path.startswith("/hr/api/") or request.url.path.startswith("/static/"):
        from fastapi.responses import JSONResponse
        return JSONResponse({"ok": False, "message": str(exc.detail)}, status_code=exc.status_code)
    return templates.TemplateResponse(request, "error.html", {"status": exc.status_code, "message": exc.detail},
                                      status_code=exc.status_code)


@app.exception_handler(ValueError)
@app.exception_handler(KeyError)
async def input_error(request: Request, exc: Exception):
    """숫자·날짜 칸이 비었거나 형식이 다를 때: 서버 오류(500) 대신 원래 화면으로 돌아가 안내."""
    log.warning("입력값 오류 %s %s: %s", request.method, request.url.path, type(exc).__name__)
    msg = "입력값을 확인해 주세요 (빈 칸이거나 숫자·날짜 형식이 맞지 않습니다)"
    if request.url.path.startswith("/hr/api/") or "/api/" in request.url.path:
        from fastapi.responses import JSONResponse
        return JSONResponse({"ok": False, "message": msg}, status_code=400)
    ref = request.headers.get("referer") or ""
    from urllib.parse import urlparse
    u = urlparse(ref)
    if request.method == "POST" and u.netloc == request.headers.get("host", "") and u.path.startswith("/"):
        back = u.path + ("?" + u.query if u.query else "")
        back = back.split("msg=")[0].rstrip("&?")
        return RedirectResponse(back + ("&" if "?" in back else "?") + "msg=" + quote(msg), status_code=303)
    return templates.TemplateResponse(request, "error.html", {"status": 400, "message": msg}, status_code=400)


@app.exception_handler(Exception)
async def server_error(request: Request, exc: Exception):
    log.exception("Unhandled error on %s", request.url.path)  # 상세 내용은 서버 로그에만 기록
    return templates.TemplateResponse(request, "error.html",
                                      {"status": 500, "message": "처리 중 오류가 발생했습니다. 관리자에게 문의하세요."},
                                      status_code=500)


@app.get("/", include_in_schema=False)
def root(request: Request):
    """총괄 대시보드: 인사·교육·법정의무·총무에서 지금 챙길 것만."""
    from app.modules import home
    return templates.TemplateResponse(request, "home.html", {
        "d": home.build(request.state.user["role"]), "active_menu": "home",
        "msg": request.query_params.get("msg", "")})


SETTING_LABELS = {
    "company_name": "회사명", "ceo_name": "대표자", "company_address": "회사 주소",
    "business_no": "사업자등록번호", "company_phone": "대표 전화", "pay_day": "임금지급일(매월)",
    "min_wage_hourly": "최저임금(시간급, 원)", "monthly_std_hours": "월 소정근로시간(시간)",
    "alert_days": "만료·복직 사전알림(일)", "doc_prefix": "발신 문서번호 접두어",
}


CODE_SECTIONS = {
    "공통": {"DEPT": "부서", "RANK": "직급", "TITLE": "직책", "LOCATION": "근무지"},
    "인사관리": {"EMPLOYMENT_TYPE": "고용형태", "EMERGENCY_RELATION": "비상연락처 관계", "EDU_LEVEL": "학력",
              "QUAL_GRADE": "기술자 자격등급", "APPOINTMENT_TYPE": "인사발령 구분", "SALARY_REASON": "연봉 변경사유",
              "REWARD_포상": "포상 종류", "REWARD_징계": "징계 종류", "INTAKE_DOC": "입사 필수서류",
              "ONBOARD": "입사 체크리스트", "OFFBOARD": "퇴사 체크리스트"},
    "총무관리": {"ASSET_EVENT": "자산 처리 구분", "ASSET_LOC": "자산 보관위치", "FUEL": "차량 연료",
              "VEHICLE_OWNERSHIP": "차량 소유형태", "MAINT_CATEGORY": "차량 정비 구분", "DOC_METHOD": "문서 수발 방법",
              "RETENTION": "문서 보존기간", "SEAL_TYPE": "관인 종류", "GA_CONTRACT": "계약 구분",
              "COMPANY_ITEM": "면허·보험·인증 구분",
              "EVENT_CATEGORY": "경조 구분", "EVENT_RELATION": "경조 관계"},
}
CODE_HINTS = {
    "RANK": "인건비·연봉의 직급별 차트가 이 순서로 정렬됩니다.",
    "INTAKE_DOC": "파일명에 이 단어가 있으면 제출로 표시됩니다. 학위|졸업 처럼 | 로 여러 단어를 지정할 수 있습니다.",
    "ONBOARD": "인사기록카드의 체크리스트 탭에 표시됩니다.",
    "OFFBOARD": "퇴사일이 있는 직원의 체크리스트 탭에 표시됩니다.",
    "ASSET_EVENT": "항목마다 처리할 때 자산 상태를 어떻게 바꿀지 정합니다.",
}


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    return templates.TemplateResponse(request, "settings.html", {
        "s": get_settings(), "labels": SETTING_LABELS,
        "brand": {k: {"label": v, "has": bool(brand.get(k))} for k, v in brand.KINDS.items()},
        "brand2": {k: {"label": v, "has": bool(brand.get(k, "2"))} for k, v in brand.KINDS.items()},
        "co2": {**company_mod.info("2"), "company_short": get_settings().get("co2_company_short", ""),
                "company_short_1": get_settings().get("company_short", "")},
        "ga_depts": get_codes("DEPT"), "ga_people": ga_repo.ga_staff(), "arch": archive.status(), "arch_auto": archive_ops.auto_on(), "arch_hold": archive_ops.held(),
        "brand_msg": request.query_params.get("bmsg", ""), "brand_ok": request.query_params.get("bok") == "1",
        "active_menu": "settings", "msg": request.query_params.get("msg", ""),
        "cfg": {"포트": settings.port, "HTTPS": "사용" if settings.https else "미사용(내부 테스트용)",
                "2단계 인증": "필수" if settings.require_2fa else "선택",
                "자동 로그아웃": f"{settings.session_idle_minutes}분 동안 쓰지 않으면 (계속 써도 {settings.session_max_hours}시간)",
                "2단계 인증 다시 묻기": f"사내 같은 PC 는 {settings.mfa_trust_hours}시간 뒤, 밖에서는 매번" if settings.mfa_trust_hours else "로그인할 때마다",
                "문서 보관 위치": archive.root(),
                "메일 서버": settings.smtp_host or "미설정(서명 링크를 화면에 표시)",
                "DB 위치": settings.db_path, "비밀키 폴더": settings.secrets_dir},
    })


def _settings_redirect(msg: str, anchor: str) -> RedirectResponse:
    return RedirectResponse("/settings?msg=" + quote(msg) + "#" + anchor, status_code=303)


MAIL_FIELDS = ("mail_host", "mail_port", "mail_user", "mail_from_name", "mail_from", "mail_cc", "mail_reply_to",
               "mail_signature", "public_url")


@app.post("/settings/mail")
async def settings_mail(request: Request):
    form = await request.form()
    if "appraisal_url" in form:
        from app.security import door
        try:
            new = door.clean_url(str(form["appraisal_url"]))
        except ValueError as ex:
            return _settings_redirect(f"평가지 접속 주소: {ex}", "mail")
        if new != door.url():
            set_setting("appraisal_url", new)
            audit("system", "평가지 접속 주소 변경", new or "비움(닫음)")
    for k in MAIL_FIELDS:
        if k in form:
            set_setting(k, str(form[k]).strip())
    if str(form.get("mail_password", "")).strip():  # 비워 두면 기존 앱 비밀번호 유지
        set_setting("mail_password", enc(str(form["mail_password"]).replace(" ", "")))
    audit("system", "메일 설정 변경", "", "")
    return _settings_redirect("메일 설정이 저장되었습니다", "mail")


@app.post("/settings/mail/test")
def settings_mail_test(request: Request, to: str = Form("")):
    try:
        mailer.send(to, "[BMS] 시험 메일", "BMS시스템 메일 설정이 정상입니다.")
    except mailer.MailError as ex:
        return _settings_redirect(str(ex), "mail")
    audit("system", "시험 메일 발송", "", "")
    return _settings_redirect(f"{to} 로 시험 메일을 보냈습니다", "mail")


@app.post("/settings/cartax")
async def settings_cartax(request: Request):
    form = await request.form()
    key = str(form.get("cartax_api_key", "")).strip()
    if key:
        set_setting("cartax_api_key", enc(key))
        audit("system", "카택스 API 키 변경", "", "")
    return _settings_redirect("카택스 설정이 저장되었습니다" if key else "API 키를 입력하세요", "cartax")


@app.post("/settings/cartax/test")
def settings_cartax_test():
    try:
        return _settings_redirect(cartax.test_connection(), "cartax")
    except cartax.CartaxError as ex:
        return _settings_redirect(f"연결 실패: {ex}", "cartax")


@app.post("/settings/fund")
async def settings_fund(request: Request):
    """fund 연결: 주소·인증서 지문·열쇠. 열쇠는 fund 설정 화면에서 만든 값을 사용자가 직접 붙여 넣습니다."""
    form = await request.form()
    url = str(form.get("fund_url", "")).strip()
    fp = str(form.get("fund_cert_sha256", "")).strip().upper()
    key = str(form.get("fund_token", "")).strip()
    name = str(form.get("fund_tls_name", "")).strip()
    name = name.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0].strip()      # 주소를 통째로 붙여 넣어도 이름 부분만 남김
    if name and not mgmt_fin.NAME_RE.match(name):
        return _settings_redirect("인증서 이름은 fund 접속 주소의 이름 부분만 넣어 주세요 (https:// 와 :3103 은 빼고)", "fund")
    if url and not url.startswith("https://"):
        return _settings_redirect("fund 주소는 https:// 로 시작해야 합니다", "fund")
    if fp and len("".join(c for c in fp if c in "0123456789ABCDEF")) != 64:
        return _settings_redirect("인증서 지문은 SHA-256 (64자리, 콜론 포함 가능)이어야 합니다", "fund")
    if url:
        set_setting("fund_url", url)
    if "fund_tls_name" in form:
        set_setting("fund_tls_name", name)
        set_setting("fund_cert_sha256", fp)          # 이름 칸이 있는 새 화면: 지문을 비우면 지워짐
    elif fp:
        set_setting("fund_cert_sha256", fp)
    if key:
        set_setting("fund_token", enc(key))
    if form.get("clear"):
        set_setting("fund_token", "")
    audit("system", "fund 연결 설정 변경", "", "열쇠 변경" if key else "")
    return _settings_redirect("fund 연결 설정이 저장되었습니다", "fund")


@app.post("/settings/fund/test")
def settings_fund_test():
    from app.common import today
    try:
        d = mgmt_fin.fetch_fund(today().year)
    except mgmt_fin.FundError as ex:
        return _settings_redirect(f"연결 실패: {ex}", "fund")
    return _settings_redirect(f"연결 성공: {today().year}년 {d.get('basis')} 자료 ({d.get('as_of')} 기준, 항목 {len(d.get('items') or {})}개)", "fund")


@app.post("/settings")
async def settings_save(request: Request):
    form = await request.form()
    for k in list(DEFAULT_SETTINGS) + ["company_short"] + ["co2_" + x for x in company_mod.INFO_KEYS] + ["co2_company_short"]:
        if k in form:
            set_setting(k, str(form[k]).strip()[:200])
    audit("system", "설정 변경", "회사정보", "")
    return RedirectResponse("/settings?msg=" + quote("설정이 저장되었습니다"), status_code=303)


@app.post("/settings/archive-auto")
async def settings_archive_auto(request: Request):
    """NAS 에 직접 넣은 파일을 자동으로 대장에 올릴지 (관리자만: /settings 규칙)."""
    on = "1" if (await request.form()).get("on") == "1" else "0"
    set_setting("archive_auto", on)
    if on == "1":
        archive_ops.release()
    audit("system", "설정 변경", "NAS 파일 자동으로 대장에 올리기", "켬" if on == "1" else "끔")
    return RedirectResponse("/settings?msg=" + quote("NAS 파일 자동 올리기를 " + ("켰습니다" if on == "1" else "껐습니다")), status_code=303)


@app.post("/settings/brand/{kind}")
async def settings_brand(kind: str, request: Request):
    """증명서에 넣는 법인 도장·회사 로고 그림 올리기·지우기 (관리자만: /settings 규칙)."""
    if kind not in brand.KINDS:
        raise StarletteHTTPException(404)
    form = await request.form()
    co = company_mod.norm(form.get("c"))
    label = brand.KINDS[kind] + (" (" + company_mod.short("2") + ")" if co == "2" else "")
    if form.get("remove"):
        brand.remove(kind, co)
        err, msg = "", f"{label} 그림을 지웠습니다"
    else:
        f = form.get("file")
        raw = await f.read(brand.MAX_BYTES + 1) if hasattr(f, "read") else b""
        err = await run_in_threadpool(brand.save, kind, raw, co)
        msg = f"{label}: {err}" if err else f"{label} 그림을 저장했습니다. 아래 미리보기를 확인하세요. 새로 만드는 증명서 PDF부터 들어갑니다"
    # 결과를 잠깐 뜨는 알림이 아니라 이 칸 안에 계속 보이게
    return RedirectResponse("/settings?" + urlencode({"bmsg": msg, "bok": "" if err else "1"}) + "#brand", status_code=303)


@app.get("/settings/codes", response_class=HTMLResponse)
def codes_page(request: Request, group: str = "DEPT"):
    section = next((n for n, groups in CODE_SECTIONS.items() if group in groups), None)
    if not section:
        group, section = "DEPT", "공통"
    codes = hr_repo.list_codes_all()
    rows = [c for c in codes if c["group_code"] == group]
    extra = {}
    if group == "DEPT":  # 대·중·소분류 나무 순서와 각 부서의 상위 부서 선택지
        rows = dept_tree()
        extra = {"levels": DEPT_LEVELS, "add_parents": [r for r in rows if r["level"] < 3],
                 "parent_opts": {r["id"]: hr_repo.dept_parent_choices(r["id"]) for r in rows},
                 "has_child": {r["parent_id"] for r in rows if r["parent_id"]}}
    return templates.TemplateResponse(request, "codes.html", {
        **extra,
        "sections": CODE_SECTIONS, "section": section, "group": group, "group_name": CODE_SECTIONS[section][group],
        "rows": rows, "counts": Counter(c["group_code"] for c in codes),
        "behaviors": ASSET_BEHAVIORS, "hint": CODE_HINTS.get(group, ""),
        "active_menu": "codes", "msg": request.query_params.get("msg", ""),
    })


def _codes_redirect(group: str | None, msg: str = "") -> RedirectResponse:
    query = urlencode({"group": group or "DEPT", **({"msg": msg} if msg else {})})
    return RedirectResponse("/settings/codes?" + query, status_code=303)


@app.post("/settings/codes")
async def code_add(request: Request):
    f = await request.form()
    if f.get("name"):
        hr_repo.add_code(f["group_code"], f["name"].strip(), _int_or_none(f.get("parent_id")))
    return _codes_redirect(f.get("group_code"), "추가되었습니다")


def _int_or_none(v):
    v = str(v or "").strip()
    return int(v) if v.isdigit() else None


@app.post("/settings/codes/{cid}/parent")
async def code_parent(request: Request, cid: int):
    ok = hr_repo.set_dept_parent(cid, _int_or_none((await request.form()).get("parent_id")))
    return _codes_redirect("DEPT", "소속이 바뀌었습니다" if ok else "그 부서 아래로는 옮길 수 없습니다(3단계까지)")


@app.post("/settings/codes/{cid}/rename")
async def code_rename(request: Request, cid: int):
    name = str((await request.form()).get("name", "")).strip()
    ok = bool(name) and hr_repo.rename_code(cid, name)
    return _codes_redirect(hr_repo.code_group(cid), "변경되었습니다" if ok else "같은 이름이 이미 있습니다")


@app.post("/settings/codes/{cid}/move")
async def code_move(request: Request, cid: int):
    hr_repo.move_code(cid, int((await request.form()).get("dir", 1)))
    return _codes_redirect(hr_repo.code_group(cid))


@app.post("/settings/codes/{cid}/behavior")
async def code_behavior(request: Request, cid: int):
    value = str((await request.form()).get("behavior", ""))
    if value in ASSET_BEHAVIORS:
        hr_repo.set_code_behavior(cid, value)
    return _codes_redirect(hr_repo.code_group(cid), "저장되었습니다")


@app.post("/settings/codes/{cid}/delete")
def code_delete(cid: int):
    group = hr_repo.code_group(cid)
    ok = hr_repo.delete_code(cid)
    return _codes_redirect(group, "휴지통으로 옮겼습니다" if ok else "하위 부서가 있어 삭제할 수 없습니다. 하위 부서를 먼저 옮기거나 삭제하세요")
