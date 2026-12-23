"""SQLite 연결 및 스키마 관리 (경영관리시스템 공통)."""
import contextvars
import os
import sqlite3
import threading
from contextlib import contextmanager

from app.config import APP_DIR as BASE_DIR, settings
from app.security.crypto import dec_row, check_params

DB_PATH = settings.db_path
SCHEMA_VERSION = "6"

# 요청 단위 사용자·IP (감사로그 기록용, 미들웨어에서 설정)
current_actor: contextvars.ContextVar[tuple] = contextvars.ContextVar("bms_actor", default=(None, "system", ""))


# 다른 쪽이 쓰는 중이면 실패하지 않고 기다리는 시간(초). 기본 5초는 대량 저장 중 화면 오류(database is locked)를 냄
BUSY_TIMEOUT_SEC = 30

# 같은 스레드에서 batch() 안에 있으면 query/execute 가 그 트랜잭션 하나를 함께 씁니다
_local = threading.local()


def get_connection() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=BUSY_TIMEOUT_SEC)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = NORMAL")     # WAL 에서 안전한 권장값 (정전 시 마지막 저장만 잃을 수 있고 DB 는 깨지지 않음)
    return conn


@contextmanager
def tx():
    """트랜잭션 컨텍스트: 정상 종료 시 commit, 예외 시 rollback.
    batch() 안에서 부르면 바깥 트랜잭션에 합류합니다(커밋은 batch 가 끝날 때 한 번)."""
    shared = getattr(_local, "conn", None)
    if shared is not None:
        yield shared
        return
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def batch():
    """여러 건 저장을 한 번에 커밋합니다(대량 동기화용). 건마다 커밋하면 그동안 다른 화면이 DB 를 못 읽습니다."""
    if getattr(_local, "conn", None) is not None:      # 이미 batch 안
        yield _local.conn
        return
    with tx() as conn:
        _local.conn = conn
        try:
            yield conn
        finally:
            _local.conn = None


def query(sql: str, params=()) -> list[dict]:
    """SELECT 결과를 dict 로 반환. 암호화 필드(enc:v1:)는 자동 복호화."""
    with tx() as conn:
        return [dec_row(dict(r)) for r in conn.execute(sql, params).fetchall()]


def query_one(sql: str, params=()) -> dict | None:
    with tx() as conn:
        row = conn.execute(sql, params).fetchone()
        return dec_row(dict(row)) if row else None


def execute(sql: str, params=()) -> int:
    """INSERT/UPDATE/DELETE 실행 후 lastrowid 반환."""
    check_params(params)
    with tx() as conn:
        cur = conn.execute(sql, params)
        return cur.lastrowid


SCHEMA = """
-- ── 공통 ────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS codes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    group_code TEXT NOT NULL,          -- DEPT / RANK / TITLE / LOCATION
    name       TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    behavior   TEXT,                   -- ASSET_EVENT: 처리 시 자산 상태 변경 방식
    parent_id  INTEGER,                -- DEPT: 상위 부서(codes.id). 비어 있으면 대분류
    UNIQUE(group_code, name)
);

-- 개인정보 접속기록 겸 감사로그 (개인정보 안전성 확보조치 기준: 1년 이상 보관·월 1회 점검)
CREATE TABLE IF NOT EXISTS audit_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER,
    username   TEXT,
    ip         TEXT,
    module     TEXT NOT NULL,
    action     TEXT NOT NULL,
    target     TEXT,
    detail     TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ── 보안: 사용자 / 세션 / 로그인 시도 ──────────────────────────────
CREATE TABLE IF NOT EXISTS users (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    username            TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name        TEXT NOT NULL,
    role                TEXT NOT NULL CHECK(role IN ('admin','hr','ga','viewer')),
    password_hash       TEXT NOT NULL,
    must_change_pw      INTEGER NOT NULL DEFAULT 1,
    pw_changed_at       TEXT,
    totp_secret         TEXT,                 -- 암호화 저장
    totp_enabled        INTEGER NOT NULL DEFAULT 0,
    totp_last_step      INTEGER,              -- OTP 재사용 방지
    failed_count        INTEGER NOT NULL DEFAULT 0,
    locked_until        TEXT,
    is_active           INTEGER NOT NULL DEFAULT 1,
    last_login_at       TEXT,
    last_login_ip       TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash   TEXT PRIMARY KEY,            -- 쿠키 토큰의 SHA-256 (원문은 저장하지 않음)
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf_token   TEXT NOT NULL,
    mfa_passed   INTEGER NOT NULL DEFAULT 0,
    ip           TEXT,
    user_agent   TEXT,
    created_at   TEXT NOT NULL,
    last_seen    TEXT NOT NULL
);

-- 2단계 인증 상태: 계정 기준 (세션·브라우저가 바뀌어도 이어짐)
CREATE TABLE IF NOT EXISTS mfa_state (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    code_mac   TEXT,                          -- 인증번호의 서버 비밀 지문 (번호 자체는 저장하지 않음)
    code_exp   TEXT,
    code_tries INTEGER NOT NULL DEFAULT 0,    -- 이 번호를 틀린 횟수
    sends      TEXT NOT NULL DEFAULT '',      -- 최근 발송 시각들 (쉼표)
    fails      TEXT NOT NULL DEFAULT ''       -- 최근 2단계 인증 실패 시각들 (쉼표). 2단계까지 성공해야 지움
);

CREATE TABLE IF NOT EXISTS login_attempts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ip         TEXT,
    username   TEXT,
    success    INTEGER NOT NULL,
    reason     TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ── 인사: 임직원 ────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS employees (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    emp_no            TEXT NOT NULL UNIQUE,
    name              TEXT NOT NULL,
    birth_date        TEXT,
    gender            TEXT,
    phone             TEXT,
    email             TEXT,
    address           TEXT,
    emergency_contact TEXT,
    emergency_relation TEXT,              -- 비상연락처 관계 (배우자, 아들 등)
    emergency_name TEXT,                  -- 비상연락처 관계 성명 (그 사람 이름)
    hire_route TEXT,                      -- 채용경로 (소개·공개채용 등, 직접 입력)
    department        TEXT,
    rank              TEXT,               -- 직급
    title             TEXT,               -- 직책
    job_duty          TEXT,               -- 담당업무
    employment_type   TEXT NOT NULL DEFAULT '정규직',
    work_location     TEXT,
    hire_date         TEXT NOT NULL,
    probation_end     TEXT,               -- 수습 종료일
    resign_date       TEXT,
    resign_reason     TEXT,
    bank_name         TEXT,
    bank_account      TEXT,
    education         TEXT,               -- 최종학력 요약 (edu_* 로 자동 작성)
    edu_level         TEXT,               -- 박사/석사/학사/전문학사/고졸
    edu_school        TEXT,
    edu_major         TEXT,
    edu_grad_year     TEXT,
    certificates      TEXT,               -- 기타 보유 자격
    folder_name       TEXT,               -- 임직원 서류 폴더명 (employee_root 하위)
    memo              TEXT,
    created_at        TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at        TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 주민등록번호: 일반 조회(SELECT * FROM employees)에 섞이지 않도록 별도 테이블에 암호화 저장
CREATE TABLE IF NOT EXISTS employee_rrn (
    employee_id INTEGER PRIMARY KEY REFERENCES employees(id) ON DELETE CASCADE,
    rrn         TEXT NOT NULL,            -- 암호화
    updated_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 보유자격: 정보통신공사기술자 / 전기공사기술자 / 소프트웨어경력증명서
CREATE TABLE IF NOT EXISTS employee_qualifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,
    license_no  TEXT,                     -- 암호화
    grade       TEXT,
    main_cert   TEXT,                     -- 대표 국가기술자격증
    UNIQUE(employee_id, kind)
);

-- 임직원 서류 폴더에서 자동 생성된 등록 초안 (담당자 확인 전에는 employees 에 넣지 않음)
CREATE TABLE IF NOT EXISTS employee_drafts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_name TEXT NOT NULL UNIQUE,
    status      TEXT NOT NULL DEFAULT '확인필요',  -- 확인필요/등록완료/제외
    signature   TEXT,                     -- 폴더 내용 서명 (서류 추가 시 초안 갱신)
    data        TEXT,                     -- 추출 항목(JSON, 암호화). OCR 원문은 저장하지 않음
    employee_id INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    detected_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ── 인사: 발령 이력 ─────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS appointments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    appt_date   TEXT NOT NULL,
    appt_type   TEXT NOT NULL,             -- 입사/승진/전보/직책변경/고용형태변경/퇴사 등
    from_value  TEXT,
    to_value    TEXT,
    note        TEXT,
    field       TEXT,                      -- 바뀐 칸 (department/rank/title/work_location/employment_type)
    status      TEXT,                      -- 적용 / 예정(발령일에 자동 적용) / 이력(소급, 정보는 안 바꿈). 비어 있으면 적용
    batch_title TEXT,                      -- 발령 묶음 이름 (예: 2026-12 조직개편)
    created_by  TEXT
);

-- ── 인사: 문서 템플릿 (근로계약서 / 증명서) ─────────────────────────
CREATE TABLE IF NOT EXISTS doc_templates (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_group  TEXT NOT NULL DEFAULT 'contract',   -- contract / certificate
    category   TEXT NOT NULL,                      -- 정규직/기간제/단시간/연봉계약/재직증명/경력증명
    name       TEXT NOT NULL,
    content    TEXT NOT NULL,
    is_active  INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ── 인사: 작성 문서 (근로계약서 / 증명서 발급) ──────────────────────
CREATE TABLE IF NOT EXISTS hr_documents (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_group     TEXT NOT NULL DEFAULT 'contract',
    employee_id   INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    template_id   INTEGER REFERENCES doc_templates(id) ON DELETE SET NULL,
    category      TEXT NOT NULL,
    title         TEXT NOT NULL,
    doc_no        TEXT,                    -- 증명서 발급번호
    purpose       TEXT,                    -- 증명서 용도
    start_date    TEXT,
    end_date      TEXT,
    annual_salary TEXT,                    -- 암호화
    weekly_hours  REAL,
    params        TEXT,                    -- 작성 시 입력값(JSON, 암호화)
    content       TEXT NOT NULL,           -- 문서 본문(HTML, 암호화)
    pdf_path      TEXT,                    -- NAS 보관 PDF 경로
    pdf_sha256    TEXT,                    -- 위·변조 확인용 해시
    pdf_saved_at  TEXT,
    emailed_at    TEXT,                    -- 직원에게 메일 전송한 일시
    status        TEXT NOT NULL DEFAULT '작성중',  -- 작성중/서명대기/체결완료/만료/해지/발급완료
    signed_date   TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 문서(증명서 등) 메일 발송 기록: 누구에게(인사기록카드/직접 입력) 언제 보냈는지
CREATE TABLE IF NOT EXISTS hr_doc_mails (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id      INTEGER NOT NULL REFERENCES hr_documents(id) ON DELETE CASCADE,
    target      TEXT NOT NULL,            -- 인사기록카드 / 직접입력
    to_addr     TEXT NOT NULL,            -- 암호화
    sent_by     TEXT,
    sent_at     TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ── 인사: 연차 (메일플러그 휴가 내역 엑셀 → 현황·촉진) ──────────────
-- 메일플러그 휴가 문서 (연차 종류만 보관, 사유·보건휴가는 저장하지 않음)
CREATE TABLE IF NOT EXISTS leave_records (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_no      TEXT NOT NULL UNIQUE,     -- 메일플러그 문서번호
    employee_id INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    mp_name     TEXT NOT NULL,            -- 메일플러그 이름 (직원 연결 전 표시용)
    mp_dept     TEXT,
    mp_rank     TEXT,
    leave_type  TEXT NOT NULL,
    start_date  TEXT NOT NULL,
    end_date    TEXT NOT NULL,
    time_text   TEXT,                     -- 1d (8h) / 오후 (4h)
    days        REAL NOT NULL,
    status      TEXT NOT NULL,
    import_id   INTEGER,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS leave_imports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    filename    TEXT NOT NULL,
    period_from TEXT NOT NULL,
    period_to   TEXT NOT NULL,
    total       INTEGER, added INTEGER, changed INTEGER, removed INTEGER, skipped INTEGER,
    imported_by TEXT,
    imported_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
-- 메일플러그 '직원 연차현황' (직원·연도별 최근 올린 값: 총 연차·사용·잔여)
CREATE TABLE IF NOT EXISTS leave_status (
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    year        INTEGER NOT NULL,         -- 기준일의 연도
    base_date   TEXT NOT NULL,            -- 엑셀의 기준일
    period_from TEXT, period_to TEXT,     -- 산정 기간
    first_days  REAL NOT NULL DEFAULT 0,  -- 1년 미만 연차
    annual_days REAL NOT NULL DEFAULT 0,  -- 근속연차
    total       REAL NOT NULL DEFAULT 0,
    used        REAL NOT NULL DEFAULT 0,
    remain      REAL NOT NULL DEFAULT 0,
    mp_name     TEXT,
    import_id   INTEGER,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (employee_id, year)
);
-- 메일플러그 이름 ↔ 임직원 (동명이인·영문 이름 등 담당자가 한 번 연결)
CREATE TABLE IF NOT EXISTS leave_name_map (
    mp_name     TEXT PRIMARY KEY,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE
);
-- 직원·연도별 조정 (올리기 전 사용분, 이월, 메일플러그와 차이 등)
CREATE TABLE IF NOT EXISTS leave_adjust (
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    year        INTEGER NOT NULL,
    days        REAL NOT NULL DEFAULT 0,  -- 발생 가감 (+이월, -조정)
    used_before REAL NOT NULL DEFAULT 0,  -- 엑셀로 올리지 않은 기간의 사용일수
    note        TEXT,
    PRIMARY KEY (employee_id, year)
);
-- 연차 사용 촉진 (근로기준법 제61조): 1차 = 잔여 통보 + 사용시기 회신 요청, 2차 = 회사 지정 통보
CREATE TABLE IF NOT EXISTS leave_promotions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id     INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    year            INTEGER NOT NULL,
    round           INTEGER NOT NULL,      -- 1 / 2
    remaining       REAL NOT NULL,
    deadline        TEXT,                  -- 1차: 회신 기한
    to_addr         TEXT,                  -- 암호화
    mailed          INTEGER NOT NULL DEFAULT 0,
    token_hash      TEXT UNIQUE,
    token           TEXT,                  -- 암호화 (담당자 재안내용)
    fail_count      INTEGER NOT NULL DEFAULT 0,
    session_hash    TEXT,
    session_expires TEXT,
    opened_at       TEXT,
    responded_at    TEXT,
    responder_ip    TEXT,
    status          TEXT NOT NULL,         -- 회신대기/회신완료/취소/지정통보
    doc_id          INTEGER REFERENCES hr_documents(id) ON DELETE SET NULL,
    sent_by         TEXT,
    sent_at         TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
-- 사용 계획 (직원 회신 또는 회사 지정)
CREATE TABLE IF NOT EXISTS leave_plans (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id  INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    year         INTEGER NOT NULL,
    plan_date    TEXT NOT NULL,
    part         TEXT NOT NULL DEFAULT '종일',   -- 종일/오전/오후
    source       TEXT NOT NULL,                  -- 직원회신/회사지정
    promotion_id INTEGER REFERENCES leave_promotions(id) ON DELETE SET NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 급여·연말정산 정보: 이카운트 사원등록(급여지급사항·기타설정)에 넣을 값
CREATE TABLE IF NOT EXISTS employee_payroll (
    employee_id     INTEGER PRIMARY KEY REFERENCES employees(id) ON DELETE CASCADE,
    householder     TEXT,                 -- 세대주 Y/N
    dependents      INTEGER,              -- 부양가족 수 (본인 제외)
    children_8_20   INTEGER,              -- 8~20세 자녀 수
    insured_monthly INTEGER,              -- 건강보험 보수월액
    pension_monthly INTEGER,              -- 국민연금 기준소득월액
    employ_monthly  INTEGER,              -- 고용보험 보수월액
    pay_items       TEXT,                 -- 급여항목별 월 금액 JSON {"기본급": 3000000, ...}
    note            TEXT,
    updated_at      TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 이카운트 사원등록 반영 기록 (기록이 없으면 '반영 대기')
CREATE TABLE IF NOT EXISTS ecount_sync (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    action      TEXT NOT NULL,            -- 신규/퇴사
    status      TEXT NOT NULL,            -- 완료/제외
    method      TEXT,                     -- 엑셀/도우미/직접/기존
    note        TEXT,
    done_by     TEXT,
    done_at     TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(employee_id, action)
);

-- 이카운트 사원등록 로봇 일감 (담당자가 요청 → 로봇이 가져가 처리 → 결과)
CREATE TABLE IF NOT EXISTS ecount_robot_jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id  INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    action       TEXT NOT NULL,            -- 신규/퇴사
    status       TEXT NOT NULL,            -- 요청/처리중/완료/실패/취소
    requested_by TEXT,
    requested_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    claimed_at   TEXT,
    finished_at  TEXT,
    message      TEXT,
    detail       TEXT                      -- JSON: 못 넣은 칸·다른 칸의 '이름'만 (값은 담지 않음)
);

-- 상해공제(단체상해보험) 가입 이력: 안전사고 대비 직원별 가입
CREATE TABLE IF NOT EXISTS employee_insurances (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    product     TEXT NOT NULL,            -- 공제명(상품명)
    insurer     TEXT,                     -- 보험사·공제조합
    joined_on   TEXT,                     -- 가입일(청약일)
    start_date  TEXT,                     -- 보장 시작
    end_date    TEXT,                     -- 보장 종료(만기)
    policy_no   TEXT,                     -- 증권·가입번호
    premium     TEXT,                     -- 공제료(원)
    note        TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 입사·퇴사 체크리스트 완료 기록 (항목은 구분값 설정의 ONBOARD/OFFBOARD)
CREATE TABLE IF NOT EXISTS employee_checks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,            -- ONBOARD / OFFBOARD
    item        TEXT NOT NULL,
    done_date   TEXT NOT NULL,
    done_by     TEXT,
    UNIQUE(employee_id, kind, item)
);

-- 전자서명 요청 (직원 메일 링크)
CREATE TABLE IF NOT EXISTS hr_sign_requests (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id          INTEGER NOT NULL REFERENCES hr_documents(id) ON DELETE CASCADE,
    token_hash      TEXT NOT NULL UNIQUE,
    token           TEXT,                  -- 담당자 재안내용, 암호화
    email           TEXT,                  -- 암호화
    status          TEXT NOT NULL DEFAULT '대기',  -- 대기/완료/취소
    content_sha256  TEXT NOT NULL,         -- 발송 시점 본문 해시
    expires_at      TEXT NOT NULL,
    sent_at         TEXT NOT NULL,
    mailed          INTEGER NOT NULL DEFAULT 0,
    fail_count      INTEGER NOT NULL DEFAULT 0,
    session_hash    TEXT,
    session_expires TEXT,
    opened_at       TEXT,
    signed_at       TEXT,
    signer_ip       TEXT,
    signer_ua       TEXT
);

-- ── 인사: 연봉 이력 ─────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS salaries (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id    INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    year           INTEGER NOT NULL,
    effective_date TEXT,
    annual_salary  TEXT NOT NULL,          -- 암호화
    reason         TEXT DEFAULT '정기인상',   -- 신규/정기인상/승진/특별인상/조정/동결
    note           TEXT,
    UNIQUE(employee_id, year)
);

-- 같은 해에 연봉이 여러 번 바뀐 경우: 그 해 '마지막' 금액은 salaries 에, 그 전에 적용되던 금액은 여기에
CREATE TABLE IF NOT EXISTS salary_steps (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id    INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    year           INTEGER NOT NULL,
    effective_date TEXT NOT NULL,          -- 이 금액이 적용되기 시작한 날
    annual_salary  TEXT NOT NULL,          -- 암호화
    reason         TEXT,
    UNIQUE(employee_id, effective_date)
);

-- ── 인사: 퇴사 절차 안내 (퇴직 예정일은 여기에만. 인사기록카드 퇴사일은 실제 퇴직일에 입력) ──
CREATE TABLE IF NOT EXISTS offboardings (
    employee_id  INTEGER PRIMARY KEY REFERENCES employees(id) ON DELETE CASCADE,
    last_day     TEXT NOT NULL,            -- 퇴직 예정일(마지막 근무일)
    handover_due TEXT,                     -- 인수인계 기한
    successor    TEXT,                     -- 인수자
    note         TEXT,
    closed_at    TEXT,                     -- 절차 완료 표시한 날
    created_by   TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS offboard_checks (
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    key         TEXT NOT NULL,             -- 단계 항목 (a1, b1 …)
    done_by     TEXT,
    done_at     TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (employee_id, key)
);
CREATE TABLE IF NOT EXISTS offboard_mails (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    how         TEXT NOT NULL,             -- 메일(인사기록카드) / 메일(직접입력) / 직접 전달
    to_addr     TEXT,                      -- 암호화
    subject     TEXT,
    body        TEXT,                      -- 암호화 (보낸 글 그대로)
    sent_by     TEXT,
    sent_at     TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    fmt         TEXT                       -- 'html' = 글씨 편집기로 쓴 글, 비어 있으면 글자만
);

-- ── 인사: 입사 절차 안내 (퇴사 절차 안내와 같은 모양. last_day = 입사일, handover_due = 서류 제출 기한, successor = 안내 담당) ──
CREATE TABLE IF NOT EXISTS onboardings (
    employee_id  INTEGER PRIMARY KEY REFERENCES employees(id) ON DELETE CASCADE,
    last_day     TEXT NOT NULL,            -- 입사일
    handover_due TEXT,                     -- 서류 제출 기한
    successor    TEXT,                     -- 안내 담당
    note         TEXT,
    closed_at    TEXT,                     -- 절차 완료 표시한 날
    created_by   TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS onboard_checks (
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    key         TEXT NOT NULL,             -- 단계 항목 (a1, b1 …)
    done_by     TEXT,
    done_at     TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (employee_id, key)
);
CREATE TABLE IF NOT EXISTS onboard_mails (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    how         TEXT NOT NULL,             -- 메일(인사기록카드) / 메일(직접입력) / 직접 전달
    to_addr     TEXT,                      -- 암호화
    subject     TEXT,
    body        TEXT,                      -- 암호화 (보낸 글 그대로)
    sent_by     TEXT,
    sent_at     TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    fmt         TEXT                       -- 'html' = 글씨 편집기로 쓴 글, 비어 있으면 글자만
);

-- ── 인사: 건강검진 (수검 여부만. 검진 결과는 받지 않음) ──────────────
CREATE TABLE IF NOT EXISTS health_checks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    check_date  TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT '일반',   -- 일반/특수/배치 전/채용/종합
    institution TEXT,
    note        TEXT,                          -- 암호화
    created_by  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_health_emp ON health_checks(employee_id, check_date);
CREATE TABLE IF NOT EXISTS health_cycles (     -- 직원별 일반 검진 주기 ('1' 매년 / '2' 2년에 1회). 없으면 기본값
    employee_id INTEGER PRIMARY KEY REFERENCES employees(id) ON DELETE CASCADE,
    cycle       TEXT NOT NULL
);

-- ── 인사: 상벌 ──────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS rewards (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id   INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK(kind IN ('포상','징계')),
    category      TEXT NOT NULL,
    action_date   TEXT NOT NULL,
    reason        TEXT,
    amount        TEXT,                    -- 암호화
    period_start  TEXT,
    period_end    TEXT,
    expunge_date  TEXT,                    -- 징계 말소(효력 종료) 예정일
    issuer        TEXT,
    note          TEXT
);

-- ── 인사: 근로특이사항 (휴직·단축근무·모성보호 등) ──────────────────
CREATE TABLE IF NOT EXISTS work_specials (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id    INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    category       TEXT NOT NULL,
    start_date     TEXT NOT NULL,
    end_date       TEXT,
    actual_end     TEXT,                   -- 실제 종료/복직일 (조기복귀 등)
    reduced_hours  REAL,                   -- 단축 후 주 소정근로시간
    child_name     TEXT,
    child_birth    TEXT,
    replacement    TEXT,                   -- 대체인력
    subsidy        TEXT,                   -- 정부지원금 신청 현황
    note           TEXT
);

-- 프로젝트 이중가입: 프로젝트 때문에 다른 사업장에도 4대보험이 가입된 직원 (연봉은 바꾸지 않고 여기에만 기록)
CREATE TABLE IF NOT EXISTS dual_enrollments (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id  INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    workplace    TEXT NOT NULL,            -- 상대 사업장
    project      TEXT,                     -- 프로젝트(사업) 이름
    client       TEXT,                     -- 발주처
    start_date   TEXT NOT NULL,
    end_date     TEXT,                     -- 종료 예정일
    actual_end   TEXT,                     -- 실제 종료일
    reason       TEXT,
    reason_note  TEXT,
    ins_pension  TEXT, ins_health TEXT, ins_employ TEXT, ins_accident TEXT,   -- '1' = 이중가입된 보험
    pay_type     TEXT NOT NULL DEFAULT '그대로',   -- 그대로 / 조정
    our_before   TEXT,                     -- 우리 회사 월 금액: 조정 전 (암호화)
    our_after    TEXT,                     -- 우리 회사 월 금액: 조정 후 (암호화)
    other_pay    TEXT,                     -- 상대 사업장 월 금액 (암호화)
    checks       TEXT,                     -- 처리 체크 JSON {"s_report": "2026-01-02", ...}
    note         TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_dual_emp ON dual_enrollments(employee_id);

CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_login_attempts ON login_attempts(ip, created_at);
-- ════════════════════════════════════════════════════════════════════
-- 총무(GA)
-- ════════════════════════════════════════════════════════════════════
CREATE TABLE IF NOT EXISTS ga_assets (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_no       TEXT NOT NULL UNIQUE,          -- IT-2026-001
    category       TEXT NOT NULL,
    name           TEXT NOT NULL,
    model          TEXT,
    serial_no      TEXT,
    vendor         TEXT,                          -- 구입처
    acquired_date  TEXT,
    cost           INTEGER DEFAULT 0,             -- 취득가
    useful_years   INTEGER DEFAULT 5,             -- 내용연수
    location       TEXT,
    status         TEXT NOT NULL DEFAULT '사용중', -- 사용중/보관/수리중/분실/폐기
    holder_id      INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    warranty_end   TEXT,                          -- 보증(AS)·라이선스 만료일
    disposed_date  TEXT,
    memo           TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS ga_asset_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id    INTEGER NOT NULL REFERENCES ga_assets(id) ON DELETE CASCADE,
    event_date  TEXT NOT NULL,
    event_type  TEXT NOT NULL,                    -- 취득/지급/반납/이동/수리/폐기/점검
    holder_id   INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    cost        INTEGER DEFAULT 0,
    note        TEXT
);

CREATE TABLE IF NOT EXISTS ga_vehicles (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    plate_no         TEXT NOT NULL UNIQUE,
    model            TEXT NOT NULL,
    model_year       INTEGER,
    fuel             TEXT,
    ownership        TEXT DEFAULT '소유',          -- 소유/리스/장기렌트
    acquired_date    TEXT,
    lease_end        TEXT,
    monthly_cost     INTEGER DEFAULT 0,            -- 리스·렌트 월 납입액
    insurer          TEXT,
    insurance_end    TEXT,
    inspection_due   TEXT,                         -- 정기검사 만료
    manager_id       INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    status           TEXT NOT NULL DEFAULT '운행', -- 운행/정비중/매각
    odometer_start   INTEGER DEFAULT 0,
    memo             TEXT
);
CREATE TABLE IF NOT EXISTS ga_vehicle_logs (           -- 운행기록부
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id   INTEGER NOT NULL REFERENCES ga_vehicles(id) ON DELETE CASCADE,
    drive_date   TEXT NOT NULL,
    driver_id    INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    purpose      TEXT NOT NULL DEFAULT '일반업무',  -- 일반업무/출퇴근/비업무/확인필요
    destination  TEXT,                              -- 암호화
    km_start     INTEGER NOT NULL,
    km_end       INTEGER NOT NULL,
    fuel_cost    INTEGER DEFAULT 0,
    toll_cost    INTEGER DEFAULT 0,
    note         TEXT
);
CREATE TABLE IF NOT EXISTS ga_vehicle_maint (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id  INTEGER NOT NULL REFERENCES ga_vehicles(id) ON DELETE CASCADE,
    maint_date  TEXT NOT NULL,
    category    TEXT NOT NULL,                     -- 정비/소모품/보험/세금/검사/사고/기타
    detail      TEXT,
    km          INTEGER,
    cost        INTEGER DEFAULT 0,
    vendor      TEXT
);

CREATE TABLE IF NOT EXISTS ga_vehicle_assign (        -- 차량 사용자 이력 (끝나지 않은 줄 = 현재 사용자)
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id    INTEGER NOT NULL REFERENCES ga_vehicles(id) ON DELETE CASCADE,
    employee_id   INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    start_date    TEXT NOT NULL,
    end_date      TEXT,
    inspection_id INTEGER,
    note          TEXT,
    created_by    TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS ga_vehicle_inspections (   -- 인수인계·반납·정기 사진 점검
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id    INTEGER NOT NULL REFERENCES ga_vehicles(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL,                     -- 신차인수/사용자변경/반납/정기점검/수시점검/파손신고
    insp_date     TEXT NOT NULL,
    from_emp_id   INTEGER REFERENCES employees(id) ON DELETE SET NULL,   -- 인계자
    to_emp_id     INTEGER REFERENCES employees(id) ON DELETE SET NULL,   -- 인수자
    odometer      INTEGER,
    fuel_level    TEXT,
    note          TEXT,
    status        TEXT NOT NULL DEFAULT '촬영중',    -- 촬영중/확인대기/확정
    prev_id       INTEGER,                           -- 비교 기준 점검
    result        TEXT,                              -- 이상없음/새파손
    responsible_id INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    created_by    TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    shot_done_at  TEXT,
    from_ok_at    TEXT, from_ok_by TEXT,
    to_ok_at      TEXT, to_ok_by TEXT,
    reviewed_at   TEXT, reviewed_by TEXT
);
CREATE TABLE IF NOT EXISTS ga_vehicle_photos (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    inspection_id INTEGER NOT NULL REFERENCES ga_vehicle_inspections(id) ON DELETE CASCADE,
    slot          TEXT NOT NULL,                     -- front/rear/left/right/driver/rear_seat/dash/trunk/damage
    note          TEXT,
    verdict       TEXT,                              -- 이상없음/새파손/기존파손
    size          INTEGER,
    sha256        TEXT,                              -- 저장 파일 지문 (바뀌지 않았음을 확인)
    uploaded_by   TEXT,
    uploaded_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS ga_vehicle_damages (       -- 사고·파손·고장
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id    INTEGER NOT NULL REFERENCES ga_vehicles(id) ON DELETE CASCADE,
    occur_date    TEXT NOT NULL,
    kind          TEXT NOT NULL DEFAULT '파손',       -- 사고/파손/고장
    part          TEXT,
    detail        TEXT,
    driver_id     INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    inspection_id INTEGER,
    photo_id      INTEGER,
    insurance     TEXT DEFAULT '미정',               -- 보험처리/회사부담/미정
    repair_cost   INTEGER DEFAULT 0,
    self_pay      INTEGER DEFAULT 0,                 -- 본인 부담금
    responsibility TEXT DEFAULT '미정',              -- 미정/운전자/회사/상대방
    status        TEXT NOT NULL DEFAULT '접수',       -- 접수/수리중/수리완료/종결
    reported_by   TEXT,
    note          TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS ga_vehicle_fines (         -- 과태료·범칙금
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id    INTEGER NOT NULL REFERENCES ga_vehicles(id) ON DELETE CASCADE,
    violation_at  TEXT NOT NULL,                     -- YYYY-MM-DD HH:MM
    kind          TEXT,
    place         TEXT,
    amount        INTEGER DEFAULT 0,
    due_date      TEXT,
    driver_id     INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    driver_source TEXT,                              -- 운행기록/사용자/직접
    status        TEXT NOT NULL DEFAULT '접수',       -- 접수/운전자확인/납부완료/급여공제/이의신청/종결
    paid_date     TEXT,
    note          TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS ga_vehicle_access (        -- 차량 QR 본인확인 세션
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id    INTEGER NOT NULL REFERENCES ga_vehicles(id) ON DELETE CASCADE,
    employee_id   INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    session_hash  TEXT NOT NULL UNIQUE,
    expires       TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS ga_docs (                   -- 문서 수발 대장
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    direction    TEXT NOT NULL CHECK(direction IN ('수신','발신')),
    doc_no       TEXT NOT NULL UNIQUE,
    doc_date     TEXT NOT NULL,
    counterpart  TEXT NOT NULL,                     -- 발신처/수신처
    title        TEXT NOT NULL,
    department   TEXT,
    handler_id   INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    method       TEXT,                              -- 우편/등기/이메일/팩스/방문/전자문서
    status       TEXT NOT NULL DEFAULT '접수',       -- 접수/처리중/완료/회신필요
    due_date     TEXT,                              -- 회신·처리 기한
    retention    TEXT DEFAULT '5년',
    note         TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS ga_seal_logs (              -- 관인(인감) 사용 대장
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    use_date      TEXT NOT NULL,
    seal_type     TEXT NOT NULL,                     -- 법인인감/사용인감/직인/대표자 개인인감
    purpose       TEXT NOT NULL,
    submit_to     TEXT,
    copies        INTEGER DEFAULT 1,
    requester_id  INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    status        TEXT NOT NULL DEFAULT '신청',       -- 신청/승인/반려/사용완료
    approver      TEXT,
    approved_at   TEXT,
    note          TEXT
);

CREATE TABLE IF NOT EXISTS ga_contracts (              -- 계약·임대차
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    category       TEXT NOT NULL,                    -- 임대차/용역/유지보수/리스·렌탈/구매/보험/기타
    title          TEXT NOT NULL,
    counterparty   TEXT NOT NULL,
    contract_no    TEXT,
    start_date     TEXT,
    end_date       TEXT,
    amount         INTEGER DEFAULT 0,
    pay_cycle      TEXT DEFAULT '월',                 -- 월/분기/반기/연/일시
    deposit        INTEGER DEFAULT 0,                 -- 보증금
    auto_renew     INTEGER DEFAULT 0,
    notice_days    INTEGER DEFAULT 30,                -- 해지·갱신 통보 기한(만료 N일 전)
    manager_id     INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    status         TEXT NOT NULL DEFAULT '유효',      -- 유효/해지/종료
    memo           TEXT
);

CREATE TABLE IF NOT EXISTS ga_contract_drafts (        -- 계약서 폴더에서 읽은 등록 초안
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_name TEXT NOT NULL UNIQUE,
    signature   TEXT,                                -- 폴더 파일 목록 해시 (바뀌면 다시 읽음)
    data        TEXT,                                -- 암호화: 추출 항목·파일 목록
    status      TEXT NOT NULL DEFAULT '확인필요',     -- 확인필요/등록완료/삭제/제외
    contract_id INTEGER REFERENCES ga_contracts(id) ON DELETE SET NULL,
    detected_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS ga_event_rules (            -- 경조 규정
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    category    TEXT NOT NULL,                       -- 결혼/출산/사망/회갑·칠순/입원/기타
    relation    TEXT NOT NULL,                       -- 본인/자녀/부모/배우자 부모/조부모/형제자매
    amount      INTEGER DEFAULT 0,
    leave_days  INTEGER DEFAULT 0,
    flower      INTEGER DEFAULT 0,                   -- 화환·조화 지원
    UNIQUE(category, relation)
);
CREATE TABLE IF NOT EXISTS ga_events (                 -- 경조사 내역
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id  INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    category     TEXT NOT NULL,
    relation     TEXT NOT NULL,
    event_date   TEXT NOT NULL,
    amount       INTEGER DEFAULT 0,
    leave_days   INTEGER DEFAULT 0,
    flower       INTEGER DEFAULT 0,
    paid_date    TEXT,
    status       TEXT NOT NULL DEFAULT '신청',        -- 신청/지급완료/취소
    detail       TEXT,                               -- 암호화 (장소·대상자 등)
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS mfa_devices (               -- 2단계 인증을 몇 시간 다시 묻지 않는 사내 PC (쿠키 열쇠의 해시만, 계정당 한 대)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash  TEXT NOT NULL UNIQUE,
    expires     TEXT NOT NULL,
    ip          TEXT,
    user_agent  TEXT,
    created_at  TEXT NOT NULL
);

-- ── 경영관리 ──────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS mgmt_fin_year (             -- 연도별 손익 요약 (fund 읽기 전용 또는 직접 입력)
    year        INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,                       -- fund/직접입력
    basis       TEXT,                                -- 확정/진행 중
    data        TEXT NOT NULL,                       -- 암호화 JSON {period, as_of, items:{매출액:{실적,연말예상,확정}}}
    fetched_at  TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    fetched_by  TEXT
);
CREATE TABLE IF NOT EXISTS review_cycles (             -- 인사평가·연봉조정 (성과연도 단위)
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    year           INTEGER NOT NULL UNIQUE,          -- 성과연도 (예: 2026)
    apply_year     INTEGER NOT NULL,                 -- 인상 반영 연도 (예: 2027)
    eval_start     TEXT,
    eval_end       TEXT,
    scenarios      TEXT,                             -- JSON [5,6,7]
    grades         TEXT,                             -- JSON [[등급, 가산%p], ...]
    inputs         TEXT,                             -- 암호화 JSON (물가·최저임금·메모)
    base_rate      REAL,                             -- 정한 고정인상률(%)
    round_unit     INTEGER DEFAULT 10000,
    effective_date TEXT,
    status         TEXT NOT NULL DEFAULT '준비',      -- 준비/평가중/확정/반영완료
    decided_at     TEXT, decided_by TEXT,
    applied_at     TEXT, applied_by TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS review_items (              -- 직원별 평가·최종 인상률
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id     INTEGER NOT NULL REFERENCES review_cycles(id) ON DELETE CASCADE,
    employee_id  INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    grade        TEXT,
    add_rate     REAL,                               -- 평가 가산(%p) — 비우면 등급 기준
    final_rate   REAL,                               -- (예전 방식) 최종 인상률 직접 — 비우면 고정+가산+추가
    extra_rate   REAL,                               -- 추가 조정(%p): 고정 + 등급 가산 위에 더하거나 뺌
    comment      TEXT,                               -- 암호화
    evaluator    TEXT,
    updated_at   TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(cycle_id, employee_id)
);
CREATE TABLE IF NOT EXISTS ap_cycles (                 -- 인사평가(평가지 발송) 연도별
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    year         INTEGER NOT NULL UNIQUE,
    date_from    TEXT NOT NULL, date_to TEXT NOT NULL,
    due          TEXT,                               -- JSON {d0:자기평가, d1~d3:차수별 마감}
    policy       TEXT NOT NULL,                      -- JSON 배점·비율·등급·문항 (발송하면 고정)
    library      TEXT NOT NULL,                      -- JSON 직무별 역량 항목 (그 해 것으로 보관)
    status       TEXT NOT NULL DEFAULT '준비',        -- 준비/진행/공개/종료
    opened_at    TEXT, published_at TEXT, pushed_at TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS ap_subjects (               -- 평가 대상자
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id     INTEGER NOT NULL REFERENCES ap_cycles(id) ON DELETE CASCADE,
    employee_id  INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    snap         TEXT NOT NULL,                      -- JSON 당시 부서·직급·직책
    line         TEXT NOT NULL,                      -- JSON 1~3차 평가자 employees.id
    group_key    TEXT NOT NULL, job_key TEXT,
    step         TEXT NOT NULL DEFAULT 's0',         -- s0 본인, s1~s3 평가자, done 평가 완료, final 확정
    excluded     INTEGER NOT NULL DEFAULT 0,
    back_reason  TEXT, adjust TEXT, result TEXT,     -- 암호화
    seen_at      TEXT, ack_at TEXT,
    UNIQUE(cycle_id, employee_id)
);
CREATE TABLE IF NOT EXISTS ap_sheets (                 -- 평가지 (0 본인, 1~3 평가자)
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id   INTEGER NOT NULL REFERENCES ap_subjects(id) ON DELETE CASCADE,
    stage        INTEGER NOT NULL,
    writer_id    INTEGER NOT NULL,
    body         TEXT NOT NULL,                      -- 암호화 JSON
    rev          INTEGER NOT NULL DEFAULT 1,
    status       TEXT NOT NULL DEFAULT '작성중',      -- 작성중/제출
    updated_at   TEXT, submitted_at TEXT,
    UNIQUE(subject_id, stage)
);
CREATE TABLE IF NOT EXISTS ap_history (                -- 제출·돌려보냄 때의 내용
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id   INTEGER NOT NULL REFERENCES ap_subjects(id) ON DELETE CASCADE,
    stage        INTEGER NOT NULL, action TEXT NOT NULL,
    body         TEXT, reason TEXT,                  -- 암호화
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS ap_links (                  -- 사람마다 하나인 평가 링크
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id     INTEGER NOT NULL REFERENCES ap_cycles(id) ON DELETE CASCADE,
    employee_id  INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    token_hash   TEXT NOT NULL UNIQUE,
    token        TEXT NOT NULL,                      -- 암호화 (다시 보내기용)
    code_mac     TEXT, code_expires TEXT, code_fails INTEGER NOT NULL DEFAULT 0,
    code_sent_at TEXT, code_count INTEGER NOT NULL DEFAULT 0,
    session_hash TEXT, session_expires TEXT,
    mailed_at    TEXT, mail_error TEXT, opened_at TEXT,
    UNIQUE(cycle_id, employee_id)
);
CREATE TABLE IF NOT EXISTS ap_appeals (                -- 이의신청 (한 사람 한 번)
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id   INTEGER NOT NULL UNIQUE REFERENCES ap_subjects(id) ON DELETE CASCADE,
    text         TEXT NOT NULL, reply TEXT,          -- 암호화
    status       TEXT NOT NULL DEFAULT '접수',        -- 접수/받아들임/기각
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    decided_by   TEXT, decided_at TEXT
);
CREATE TABLE IF NOT EXISTS incentive_years (           -- 인센티브 연간 총예산
    year   INTEGER PRIMARY KEY,
    total  INTEGER NOT NULL DEFAULT 0,
    note   TEXT
);
CREATE TABLE IF NOT EXISTS incentive_budgets (         -- 부서별 배정
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    year        INTEGER NOT NULL,
    department  TEXT NOT NULL,
    amount      INTEGER NOT NULL DEFAULT 0,
    note        TEXT,
    UNIQUE(year, department)
);
CREATE TABLE IF NOT EXISTS incentive_payments (        -- 지급 기록
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    year         INTEGER NOT NULL,
    pay_date     TEXT NOT NULL,
    department   TEXT NOT NULL,
    employee_id  INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    amount       TEXT NOT NULL,                      -- 암호화 (개인 지급액)
    reason       TEXT,
    note         TEXT,
    created_by   TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS training_courses (          -- 교육 과정 (법정의무·산업안전·특별교육)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    category    TEXT NOT NULL DEFAULT '법정의무교육',
    cycle       TEXT NOT NULL DEFAULT '매년',         -- 매년/반기/분기/최초 1회/2년/3년
    hours       REAL DEFAULT 0,                      -- 주기당 필요 시간 (0 = 시간 기준 없음)
    target      TEXT NOT NULL DEFAULT '전 직원',      -- 전 직원/지정 직원
    basis       TEXT,
    note        TEXT,
    is_active   INTEGER NOT NULL DEFAULT 1,
    sort_order  INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS training_targets (          -- 지정 직원 과정의 대상자
    course_id    INTEGER NOT NULL REFERENCES training_courses(id) ON DELETE CASCADE,
    employee_id  INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    PRIMARY KEY(course_id, employee_id)
);
CREATE TABLE IF NOT EXISTS training_records (          -- 직원별 이수 기록
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id    INTEGER NOT NULL REFERENCES training_courses(id) ON DELETE CASCADE,
    employee_id  INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    edu_date     TEXT NOT NULL,
    hours        REAL DEFAULT 0,
    method       TEXT,                               -- 집합/온라인/외부 위탁
    provider     TEXT,
    note         TEXT,
    created_by   TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS compliance_tasks (          -- 법정의무 일정 (신고·납부·회의·점검)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    category    TEXT NOT NULL DEFAULT '신고·납부',
    cycle       TEXT NOT NULL DEFAULT '매년',         -- 매년/반기/분기/매월/한 번
    month       INTEGER,                             -- 매년: 기한 월
    day         INTEGER,                             -- 기한 일 (말일보다 크면 말일)
    due_date    TEXT,                                -- 한 번: 기한
    basis       TEXT,
    owner       TEXT,
    note        TEXT,
    is_active   INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS compliance_done (           -- 일정별 처리 기록
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL REFERENCES compliance_tasks(id) ON DELETE CASCADE,
    period     TEXT NOT NULL,                        -- 2026 / 2026-H1 / 2026-Q1 / 2026-03 / once
    done_date  TEXT NOT NULL,
    done_by    TEXT,
    note       TEXT,
    UNIQUE(task_id, period)
);
CREATE TABLE IF NOT EXISTS ga_company_items (          -- 회사 관리 만기 (면허·인허가·등기·보험·인증·인감·카드)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    category    TEXT NOT NULL,
    name        TEXT NOT NULL,
    number      TEXT,
    agency      TEXT,                                -- 발급·관리 기관
    start_date  TEXT,
    expire_date TEXT,                                -- 만기·갱신·신고 기한
    cycle       TEXT DEFAULT '없음',                  -- 없음/매년/2년/3년/5년
    owner       TEXT,
    alert_days  INTEGER DEFAULT 60,
    status      TEXT NOT NULL DEFAULT '유효',         -- 유효/갱신중/만료/해지
    note        TEXT,
    emp_insurance TEXT,                              -- '1' = 임직원 상해공제: 재직 직원 인사기록카드에 반영
    alert_email TEXT,                                -- 만기 알림 받을 담당자 메일 (쉼표로 여러 명)
    alert_sent  TEXT,                                -- 보낸 알림 표시 '만기일:단계' (같은 알림을 두 번 보내지 않음)
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS ga_company_history (        -- 갱신 이력
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id     INTEGER NOT NULL REFERENCES ga_company_items(id) ON DELETE CASCADE,
    old_expire  TEXT,
    new_expire  TEXT,
    done_date   TEXT NOT NULL,
    done_by     TEXT,
    note        TEXT
);
CREATE INDEX IF NOT EXISTS idx_incentive_pay ON incentive_payments(year, department);
CREATE INDEX IF NOT EXISTS idx_training_rec ON training_records(course_id, employee_id, edu_date);

CREATE INDEX IF NOT EXISTS idx_vlogs ON ga_vehicle_logs(vehicle_id, drive_date);
CREATE INDEX IF NOT EXISTS idx_ga_docs ON ga_docs(direction, doc_date);
CREATE INDEX IF NOT EXISTS idx_salaries_year ON salaries(year);
CREATE INDEX IF NOT EXISTS idx_docs_emp ON hr_documents(employee_id);
CREATE INDEX IF NOT EXISTS idx_doc_mails ON hr_doc_mails(doc_id);
CREATE INDEX IF NOT EXISTS idx_leave_emp ON leave_records(employee_id, start_date);
CREATE INDEX IF NOT EXISTS idx_leave_promo ON leave_promotions(employee_id, year);
CREATE INDEX IF NOT EXISTS idx_leave_plans ON leave_plans(employee_id, year);
-- 문서 보관함: 건마다 실제로 쓰는 폴더 (이름이 바뀌면 폴더째 따라가고, 지운 건의 폴더에 새 건이 섞이지 않게)
CREATE TABLE IF NOT EXISTS archive_folders (
    menu   TEXT NOT NULL,
    ref_id INTEGER NOT NULL,
    rel    TEXT NOT NULL,
    PRIMARY KEY (menu, ref_id)
);
-- 문서 보관함: 각 메뉴에 붙인 서류 대장 (파일은 NAS 의 메뉴별 폴더, app/archive.py)
CREATE TABLE IF NOT EXISTS attachments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    menu        TEXT NOT NULL,               -- hr.employees / ga.vehicles / ga.fines ...
    ref_id      INTEGER NOT NULL,            -- 그 메뉴의 대상 번호 (직원·차량·과태료 등)
    company     TEXT,
    rel_path    TEXT NOT NULL,               -- 보관함 안의 상대 경로
    orig_name   TEXT NOT NULL,
    mime        TEXT NOT NULL,
    size        INTEGER NOT NULL,
    sha256      TEXT NOT NULL,
    note        TEXT,
    uploaded_by TEXT,
    uploaded_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    deleted_at  TEXT,
    deleted_by  TEXT,
    mtime       TEXT,                        -- 마지막으로 확인한 파일의 고친 시각(나노초). NAS 에서 고쳤는지 알아보는 데 씀
    modified_at TEXT,                        -- NAS 에서 고친 내용을 받아들인 때
    subdir      TEXT                         -- 대상 폴더 안의 하위 폴더 (담당자가 만든 '기타서류' 등). 없으면 빈 값
    , trashed_to TEXT                        -- 지운 파일이 옮겨 간 _삭제함 안의 자리 (되살리기에 씀)
    , trash_why  TEXT                        -- 지운 까닭 (바꿔 넣기로 바뀐 이전 판 등)
);
CREATE INDEX IF NOT EXISTS idx_att_ref ON attachments(menu, ref_id);
-- 휴지통: 화면에서 지운 자료와 딸린 자료를 통째로 (app/trash.py)
CREATE TABLE IF NOT EXISTS trash_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    table_name  TEXT NOT NULL,
    root_id     INTEGER NOT NULL,
    title       TEXT NOT NULL,
    kids        TEXT,                        -- 딸린 자료 이름별 건수 (JSON)
    data        TEXT NOT NULL,               -- 자료 전체 (JSON, 암호화)
    deleted_by  TEXT,
    deleted_at  TEXT NOT NULL,
    seen_days   INTEGER NOT NULL DEFAULT 0,  -- 자동 정리가 실제로 지켜본 날 수
    seen_on     TEXT
);
CREATE INDEX IF NOT EXISTS idx_rewards_emp ON rewards(employee_id);
CREATE INDEX IF NOT EXISTS idx_specials_emp ON work_specials(employee_id);
CREATE INDEX IF NOT EXISTS idx_ins_emp ON employee_insurances(employee_id);
"""

DEFAULT_SETTINGS = {
    "ga_dept": "경영관리부",          # 만기 알림 부서: 만기 알림 받을 사람을 이 부서(하위 포함) 직원에서 고름 (담당자는 전 직원)
    "company_name": "(주)샘플컴퍼니",
    "ceo_name": "홍길동",
    "company_address": "서울특별시 중구 세종대로 110",
    "business_no": "123-45-67890",
    "company_phone": "02-000-0000",
    "pay_day": "25",
    "min_wage_hourly": "10320",      # 2026년 최저임금(시간급)
    "monthly_std_hours": "209",       # 주 40시간 기준 월 소정근로시간(유급주휴 포함)
    "alert_days": "60",               # 만료·복직 등 사전 알림 기간(일)
    "doc_prefix": "총무",             # 발신 문서번호 접두어 (예: 총무-2026-0001)
    "doc_font": "맑은 고딕",          # 계약서·증명서 기본 글꼴 (app/common.py DOC_FONTS)
}

ASSET_EVENT_BEHAVIOR = {"지급": "지급", "반납": "반납", "수리": "수리", "수리완료": "수리완료", "폐기": "폐기"}

DEFAULT_CODES = {
    "DEPT": ["경영지원팀", "인사팀", "재무팀", "영업팀", "기술팀", "연구소"],
    "RANK": ["사원", "주임", "대리", "과장", "차장", "부장", "이사", "상무", "대표이사"],
    "TITLE": ["팀원", "파트장", "팀장", "본부장", "연구소장", "대표"],
    "LOCATION": ["본사", "지사", "현장"],
    "ASSET_LOC": ["본사 3층 사무실", "본사 4층 회의실", "본사 창고", "지사 사무실"],
}


def _enable_wal():
    """WAL 방식: 누가 저장하는 동안에도 다른 화면이 읽을 수 있음. 파일에 한 번 기록되면 계속 유지됩니다.
    (백업은 sqlite 온라인 백업을 쓰므로 WAL 파일까지 일관되게 담깁니다.)"""
    conn = sqlite3.connect(DB_PATH, timeout=BUSY_TIMEOUT_SEC)
    try:
        if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
            conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass                                   # 다른 프로세스가 쓰는 중이면 다음 시작 때 다시 시도
    finally:
        conn.close()


def init_db() -> bool:
    """마스터키 로드 + 스키마 생성 + 기본값 삽입. 최초 생성 여부를 반환."""
    from app.security.crypto import load_or_create_key
    is_new = not os.path.exists(DB_PATH)
    load_or_create_key(allow_create=is_new)
    _enable_wal()
    with tx() as conn:
        if not is_new:
            has_users = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
            if not has_users:
                raise RuntimeError("[BMS] 보안 기능 이전 버전의 DB 입니다. 샘플 DB 라면 삭제 후 다시 시작하세요: " + DB_PATH)
            _migrate_users_role(conn)
        conn.executescript(SCHEMA)
        _add_columns(conn)
        conn.execute("INSERT INTO settings(key, value) VALUES ('schema_version', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (SCHEMA_VERSION,))
        for k, v in DEFAULT_SETTINGS.items():
            conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
        for group, names in _all_default_codes().items():
            if conn.execute("SELECT COUNT(*) FROM codes WHERE group_code=?", (group,)).fetchone()[0]:
                continue
            for i, n in enumerate(names):
                conn.execute("INSERT INTO codes(group_code, name, sort_order, behavior) VALUES (?,?,?,?)",
                             (group, n, i, ASSET_EVENT_BEHAVIOR.get(n) if group == "ASSET_EVENT" else None))
        _seed_mgmt(conn)
        _migrate_pay_items(conn)
    return is_new


def _migrate_pay_items(conn):
    """급여항목 목록을 새 구성(2026-11)으로 한 번 바꾸고, 저장된 금액·엑셀 양식의 예전 이름을 새 이름으로 옮깁니다."""
    if conn.execute("SELECT 1 FROM settings WHERE key='pay_items_v2'").fetchone():
        return
    import json
    from app.modules.hr.ecount import PAY_ITEM_RENAMES, PAY_ITEMS_DEFAULT
    conn.execute("INSERT INTO settings(key, value) VALUES ('ecount_pay_items', ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (PAY_ITEMS_DEFAULT,))
    for r in conn.execute("SELECT employee_id, pay_items FROM employee_payroll").fetchall():
        try:
            items = json.loads(r[1] or "{}")
        except ValueError:
            continue
        new = {PAY_ITEM_RENAMES.get(k, k): v for k, v in items.items()}
        if new != items:
            conn.execute("UPDATE employee_payroll SET pay_items=? WHERE employee_id=?",
                         (json.dumps(new, ensure_ascii=False), r[0]))
    row = conn.execute("SELECT value FROM settings WHERE key='ecount_template'").fetchone()
    if row and row[0]:
        raw = row[0]
        for old, new in PAY_ITEM_RENAMES.items():
            raw = raw.replace(f'"pay:{old}"', f'"pay:{new}"')
        conn.execute("UPDATE settings SET value=? WHERE key='ecount_template'", (raw,))
    conn.execute("INSERT INTO settings(key, value) VALUES ('pay_items_v2', '1')")


def _seed_mgmt(conn):
    """교육 과정·법정의무 일정 기본 목록 (비어 있을 때 한 번만). 화면에서 고치거나 끌 수 있습니다."""
    from app.modules.mgmt import constants as mc
    if not conn.execute("SELECT COUNT(*) FROM training_courses").fetchone()[0]:
        for i, c in enumerate(mc.DEFAULT_COURSES):
            conn.execute("INSERT INTO training_courses(name, category, cycle, hours, target, basis, note, sort_order) "
                         "VALUES (?,?,?,?,?,?,?,?)", (*c, i))
    if not conn.execute("SELECT COUNT(*) FROM compliance_tasks").fetchone()[0]:
        from app.common import today
        # 이 날 이전 일정은 '기록 전'으로 보고 밀린 일로 세지 않습니다 (설정 compliance_since 로 바꿀 수 있음)
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES ('compliance_since', ?)", (today().isoformat(),))
        for t in mc.DEFAULT_TASKS:
            conn.execute("INSERT INTO compliance_tasks(title, category, cycle, month, day, basis, note) "
                         "VALUES (?,?,?,?,?,?,?)", t)


def _all_default_codes() -> dict:
    """구분값 기본 목록. 설정 화면에서 바꾼 값은 그대로 유지됩니다(비어 있는 그룹만 채움)."""
    from app.modules.ga import constants as ga
    from app.modules.hr import constants as hr
    return {
        **DEFAULT_CODES,
        "EMPLOYMENT_TYPE": hr.EMPLOYMENT_TYPES, "EMERGENCY_RELATION": hr.EMERGENCY_RELATIONS, "EDU_LEVEL": hr.EDU_LEVELS,
        "APPOINTMENT_TYPE": hr.APPOINTMENT_TYPES, "SALARY_REASON": hr.SALARY_REASONS,
        "REWARD_포상": hr.REWARD_CATEGORIES["포상"], "REWARD_징계": hr.REWARD_CATEGORIES["징계"],
        "QUAL_GRADE": hr.QUALIFICATION_GRADES, "INTAKE_DOC": hr.INTAKE_DOCS, "ONBOARD": hr.ONBOARD_ITEMS,
        "OFFBOARD": hr.OFFBOARD_ITEMS,
        "ASSET_EVENT": ga.ASSET_EVENTS, "FUEL": ga.FUEL_TYPES, "VEHICLE_OWNERSHIP": ga.VEHICLE_OWNERSHIP,
        "MAINT_CATEGORY": ga.MAINT_CATEGORIES, "DOC_METHOD": ga.DOC_METHODS, "RETENTION": ga.RETENTION,
        "SEAL_TYPE": ga.SEAL_TYPES, "GA_CONTRACT": ga.CONTRACT_CATEGORIES, "EVENT_CATEGORY": ga.EVENT_CATEGORIES,
        "EVENT_RELATION": ga.EVENT_RELATIONS,
        "COMPANY_ITEM": _company_item_defaults(),
    }


def _company_item_defaults() -> list:
    from app.modules.mgmt.constants import COMPANY_CATEGORIES
    return list(COMPANY_CATEGORIES)


# v3→v4: 기존 DB 에 없는 컬럼 추가 (CREATE TABLE IF NOT EXISTS 는 기존 테이블을 바꾸지 않음)
ADDED_COLUMNS = {
    "attachments": ["subdir", "mtime", "modified_at", "trashed_to", "trash_why"],
    "employees": ["emergency_relation", "emergency_name", "hire_route", "edu_level", "edu_school", "edu_major", "edu_grad_year", "folder_name"],
    "hr_documents": ["emailed_at", "cancel_reason", "canceled_at", "canceled_by"],   # 증명서 발급취소 사유·일시·처리자
    "codes": ["behavior"],
    "employee_qualifications": ["expires_on"],
    "ga_assets": ["cost_vat", "photo", "qr_token"],
    "ga_asset_history": ["cost_vat"],
    "ga_vehicle_maint": ["cost_vat"],
    "ga_contracts": ["amount_vat", "folder_name", "alert_email", "alert_sent"],   # 만기 알림 메일 (회사 관리 만기와 같은 방식)
    "ga_vehicle_logs": ["external_id", "external_updated", "external_purpose"],
    "ga_vehicles": ["qr_token", "oil_interval_km"],
    "ga_company_items": ["emp_insurance", "alert_email", "alert_sent"],
    "appointments": ["field", "status", "batch_title", "created_by"],
    "offboard_mails": ["fmt"],
    "leave_imports": ["kind"],                                     # 'status' = 연차현황 엑셀, 비어 있으면 휴가 내역
    "users": ["email"],                                            # 2단계 인증 메일 받을 회사 메일
    "sessions": ["mail_code", "mail_exp", "mail_tries", "mail_sends"],  # 메일 인증번호(해시)·만료·시도
}
# 두 회사 구분 (app/company.py): '2' = 자회사, 비어 있으면 본사. 직원에 딸린 표는 직원을 따라가므로 칸이 없음
for _t in ("employees", "doc_templates", "ga_assets", "ga_vehicles", "ga_docs", "ga_seal_logs", "ga_contracts",
           "ga_company_items", "compliance_tasks", "ga_contract_drafts"):
    ADDED_COLUMNS.setdefault(_t, []).append("company")



def _add_columns(conn):
    for table, cols in ADDED_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for col in cols:
            if have and col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT")
    pay_cols = {r[1] for r in conn.execute("PRAGMA table_info(employee_payroll)")}
    if pay_cols and "pension_monthly" not in pay_cols:   # 보수월액 한 칸 → 건강·연금·고용 세 칸. 처음에는 같은 값으로 채움
        conn.execute("ALTER TABLE employee_payroll ADD COLUMN pension_monthly INTEGER")
        conn.execute("ALTER TABLE employee_payroll ADD COLUMN employ_monthly INTEGER")
        conn.execute("UPDATE employee_payroll SET pension_monthly=insured_monthly, employ_monthly=insured_monthly")
    rv_cols = {r[1] for r in conn.execute("PRAGMA table_info(review_items)")}
    if rv_cols and "extra_rate" not in rv_cols:
        conn.execute("ALTER TABLE review_items ADD COLUMN extra_rate REAL")       # 숫자 칸이어야 해서 TEXT 일괄 추가와 따로
    code_cols = {r[1] for r in conn.execute("PRAGMA table_info(codes)")}
    if code_cols and "parent_id" not in code_cols:
        conn.execute("ALTER TABLE codes ADD COLUMN parent_id INTEGER")  # 부서 대·중·소분류
    if "qr_token" in {r[1] for r in conn.execute("PRAGMA table_info(ga_assets)")}:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_asset_qr ON ga_assets(qr_token)")
    if "qr_token" in {r[1] for r in conn.execute("PRAGMA table_info(ga_vehicles)")}:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_vehicle_qr ON ga_vehicles(qr_token)")
    if "external_id" in {r[1] for r in conn.execute("PRAGMA table_info(ga_vehicle_logs)")}:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_vlog_external ON ga_vehicle_logs(external_id)")


def _migrate_users_role(conn):
    """v2→v3: users.role 에 'ga'(총무담당) 허용. SQLite 는 CHECK 변경이 안 되므로 테이블 재생성."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
    if not row or "'ga'" in row[0]:
        return
    conn.execute("PRAGMA foreign_keys = OFF")
    new_sql = row[0].replace("CREATE TABLE users", "CREATE TABLE users_v3", 1) \
                    .replace("CHECK(role IN ('admin','hr','viewer'))", "CHECK(role IN ('admin','hr','ga','viewer'))")
    conn.execute(new_sql)
    conn.execute("INSERT INTO users_v3 SELECT * FROM users")
    conn.execute("DROP TABLE users")
    conn.execute("ALTER TABLE users_v3 RENAME TO users")
    conn.execute("PRAGMA foreign_keys = ON")


def get_settings() -> dict:
    return {r["key"]: r["value"] for r in query("SELECT key, value FROM settings")}


def set_setting(key: str, value: str):
    execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def get_codes(group: str) -> list[str]:
    if group == "DEPT":  # 상위 부서 바로 아래에 하위 부서가 오도록 나무 순서
        return [r["name"] for r in dept_tree()]
    return [r["name"] for r in query(
        "SELECT name FROM codes WHERE group_code=? ORDER BY sort_order, id", (group,)
    )]


DEPT_LEVELS = {1: "대분류", 2: "중분류", 3: "소분류"}


def dept_tree() -> list[dict]:
    """부서를 나무 순서로: 대분류 → 그 아래 중분류 → 그 아래 소분류. 각 행에 level(1~3)과 path(이름 목록)."""
    rows = query("SELECT id, name, parent_id, sort_order FROM codes WHERE group_code='DEPT' ORDER BY sort_order, id")
    ids = {r["id"] for r in rows}
    children: dict = {}
    for r in rows:
        children.setdefault(r["parent_id"] if r["parent_id"] in ids else None, []).append(r)
    out, seen = [], set()

    def walk(pid, level, path):
        for r in children.get(pid, []):
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            out.append({**r, "level": level, "path": path + [r["name"]]})
            walk(r["id"], level + 1, path + [r["name"]])

    walk(None, 1, [])
    for r in rows:  # 잘못 이어진 자료가 있어도 목록에서 사라지지 않게
        if r["id"] not in seen:
            seen.add(r["id"])
            out.append({**r, "level": 1, "path": [r["name"]]})
            walk(r["id"], 2, [r["name"]])
    return out


def dept_scope(name: str) -> set[str]:
    """그 부서와 그 아래 모든 부서 이름. 조회에서 본부를 고르면 소속 팀까지 함께 보입니다."""
    if not name:
        return set()
    tree = dept_tree()
    me = next((r for r in tree if r["name"] == name), None)
    if not me:
        return {name}
    i = me["level"] - 1
    return {r["name"] for r in tree if len(r["path"]) > i and r["path"][i] == name}


def dept_text(name: str) -> str:
    """선택 목록에 보일 부서 이름(하위 부서는 들여쓰기)."""
    r = next((r for r in dept_tree() if r["name"] == name), None)
    return ("　" * (r["level"] - 1) + "└ " + name) if r and r["level"] > 1 else name


def dept_path(name: str) -> str:
    """'OO본부 > OO그룹 > OO팀' 처럼 전체 소속."""
    r = next((r for r in dept_tree() if r["name"] == name), None)
    return " > ".join(r["path"]) if r else (name or "")


def get_behaviors(group: str) -> dict[str, str]:
    return {r["name"]: r["behavior"] or "" for r in query("SELECT name, behavior FROM codes WHERE group_code=?", (group,))}


def audit(module: str, action: str, target: str = "", detail: str = ""):
    """감사로그 기록. 개인정보 원문(연봉·연락처 등)은 detail 에 넣지 않습니다."""
    uid, uname, ip = current_actor.get()
    execute(
        "INSERT INTO audit_logs(user_id, username, ip, module, action, target, detail) VALUES (?,?,?,?,?,?,?)",
        (uid, uname, ip, module, action, str(target or ""), str(detail or "")),
    )
