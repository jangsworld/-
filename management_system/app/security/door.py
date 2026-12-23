"""평가지 전용 문: 회사 도메인(Cloudflare 터널)으로 들어온 요청에는 인사평가 평가지만 열어 줌.

- 도메인으로 온 요청은 평가지 화면과 그 화면이 쓰는 파일 말고는 모두 404. 로그인 화면이 있다는 것도 알리지 않음.
- Cloudflare 를 거친 표시가 있으면 어떤 주소로 왔든 이 문으로 봄 → 터널에 다른 주소를 잘못 연결해도 BMS 는 안 열림.
- 설정의 '평가지 접속 주소'를 비우면 문이 바로 닫힘.
"""
import re
from urllib.parse import urlparse

from starlette.requests import Request

from app.config import settings
from app.db import query_one

CF_HEADERS = ("cf-connecting-ip", "cf-ray", "cf-visitor", "cf-ipcountry", "cdn-loop")
PAGE = re.compile(r"/appraisal/[A-Za-z0-9_-]{20,64}(/code|/s/\d{1,9}(/(save|submit|return|appeal|ack))?)?")
STATIC = re.compile(r"/static/(css/app\.css|js/appraisal\.js|vendor/bootstrap/bootstrap\.min\.css"
                    r"|vendor/bootstrap-icons/(bootstrap-icons\.min\.css|(fonts/)?bootstrap-icons\.woff2?))")
URL_RE = re.compile(r"https://[a-z0-9-]+(\.[a-z0-9-]+)+")


def clean_url(text: str) -> str:
    """설정 칸에 넣은 주소를 정리. 비우면 '', 형식이 다르면 ValueError."""
    u = (text or "").strip().rstrip("/").lower()
    if u and not URL_RE.fullmatch(u):
        raise ValueError("https:// 로 시작하는 주소만 넣어 주세요 (뒤에 경로는 붙이지 않습니다)")
    return u


def url() -> str:
    row = query_one("SELECT value FROM settings WHERE key='appraisal_url'")
    return (row["value"] or "") if row else ""


def entered(request: Request) -> bool:
    """도메인으로 들어온 요청인지. 표시를 꾸며 내도 볼 수 있는 것이 줄어들 뿐임."""
    if any(h in request.headers for h in CF_HEADERS):
        return True
    host = urlparse(url()).netloc
    return bool(host) and request.headers.get("host", "").lower() == host


def allowed(request: Request) -> bool:
    host = urlparse(url()).netloc
    if not host or request.headers.get("host", "").lower() != host:
        return False
    path, method = request.url.path, request.method
    if STATIC.fullmatch(path):
        return method in ("GET", "HEAD")
    m = PAGE.fullmatch(path)
    if not m:
        return False
    writes = m.group(1) == "/code" or bool(m.group(2))
    return method == "POST" if writes else method in ("GET", "HEAD")


def client_ip(request: Request) -> str:
    """접속자 주소. X-Forwarded-For 의 첫 값은 접속자가 꾸며 낼 수 있어 Cloudflare 가 직접 쓰는 값만 믿음."""
    peer = request.client.host if request.client else ""
    return request.headers.get("cf-connecting-ip", "").strip()[:45] or peer if peer in settings.trusted_proxies else peer
