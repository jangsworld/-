#!/usr/bin/env bash
# 인사평가 평가지 화면만 회사 도메인으로 여는 문 (BMS 서버 cpo-server 에서 관리자 계정으로 실행)
#
#   bash appraisal_door.sh check            보기만 (아무것도 바꾸지 않음)
#   sudo bash appraisal_door.sh install     프로그램·통로 준비 (밖으로는 아직 안 열림)
#   sudo bash appraisal_door.sh start       터널 토큰을 넣고 연결 (토큰은 화면에 안 보이고 파일로만 저장)
#   bash appraisal_door.sh test             밖에서 보이는 것 확인
#   sudo bash appraisal_door.sh off         바로 닫기
#
# 길: 인터넷 → Cloudflare → cloudflared(나가는 연결만) → /run/bms-eval-door.sock → 127.0.0.1:3102 → BMS 가 평가지만 응답
# cloudflared 는 서버 안팎의 사설 주소에 전혀 연결할 수 없고 위 통로 하나만 쓸 수 있음. 방화벽에 여는 포트는 없음.
set -euo pipefail
# 주소 이름은 공개 저장소에 두지 않음: EVAL_HOST 또는 서버의 /etc/bms/eval_host 한 줄에서 읽음
HOST="${EVAL_HOST:-$(head -n1 /etc/bms/eval_host 2>/dev/null | tr -d '[:space:]' || true)}"
[ -n "$HOST" ] || { printf '중단: 평가지 주소 이름이 없습니다. EVAL_HOST=주소 로 실행하거나 /etc/bms/eval_host 에 적어 주세요\n' >&2; exit 1; }
[[ "$HOST" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]] || { printf '중단: 주소 이름 형식이 아닙니다: %s\n' "$HOST" >&2; exit 1; }
PORT=3102
TOML="${BMS_TOML:-/etc/bms/bms.toml}"
UNITS="${UNIT_DIR:-/etc/systemd/system}"
SOCK=/run/bms-eval-door.sock
CONF=/etc/cloudflared-bms
# cloudflared 를 가두는 규칙. 유닛 파일과 install 의 자체 시험이 똑같은 목록을 씀
#  - /run 을 빈 칸으로 덮고 평가지 통로 하나만 보이게 함 (SSH·Tailscale·dbus 같은 다른 소켓에 닿지 못함)
#  - /etc/resolv.conf 가 /run 안을 가리키는 서버도 있어 두 곳 모두에 전용 DNS 파일을 붙임
#  - 서버 자신·사내망·Tailscale 주소로는 연결 자체가 안 됨
SANDBOX=(
  NoNewPrivileges=yes ProtectSystem=strict ProtectHome=yes PrivateTmp=yes PrivateDevices=yes
  ProtectKernelTunables=yes ProtectKernelModules=yes ProtectControlGroups=yes RestrictSUIDSGID=yes LockPersonality=yes
  CapabilityBoundingSet= AmbientCapabilities=
  "InaccessiblePaths=-/srv -/mnt -/etc/bms -/etc/cpo"
  TemporaryFileSystem=/run:ro
  "BindPaths=$SOCK"
  "BindReadOnlyPaths=$CONF/resolv.conf:/etc/resolv.conf $CONF/resolv.conf:/run/systemd/resolve/stub-resolv.conf"
  "IPAddressDeny=127.0.0.0/8 ::1/128 169.254.0.0/16 fe80::/10 224.0.0.0/4 ff00::/8 0.0.0.0/8 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 fc00::/7"
)
say() { printf '%s\n' "$*"; }
die() { printf '중단: %s\n' "$*" >&2; exit 1; }
root() { [ "$(id -u)" = 0 ] || die "sudo 로 실행해 주세요"; }
code() { curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$@" || true; }

# BMS 가 도메인으로 온 요청을 막는지. 이것이 확인되지 않으면 절대 연결하지 않음
guard() {
  local p c
  for p in / /login /healthz /hr/employees /mgmt/appraisal /static/js/common.js; do
    c=$(code "$@" -H "Host: $HOST" -H 'CF-Connecting-IP: 203.0.113.9' "http://127.0.0.1:$PORT$p")
    [ "$c" = 404 ] || { say "  $p → $c (404 여야 함)"; return 1; }
  done
}

write_units() {
  cat > "$UNITS/bms-eval-door.socket" <<EOF
[Unit]
Description=BMS 평가지 문 (cloudflared 전용 통로)
[Socket]
ListenStream=$SOCK
SocketUser=cloudflared-bms
SocketGroup=cloudflared-bms
SocketMode=0600
[Install]
WantedBy=sockets.target
EOF
  cat > "$UNITS/bms-eval-door.service" <<EOF
[Unit]
Description=BMS 평가지 문 → 127.0.0.1:$PORT
Requires=bms-eval-door.socket
After=bms-eval-door.socket
[Service]
ExecStart=/usr/lib/systemd/systemd-socket-proxyd 127.0.0.1:$PORT
DynamicUser=yes
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
CapabilityBoundingSet=
IPAddressDeny=any
IPAddressAllow=localhost
EOF
  cat > "$UNITS/cloudflared-bms.service" <<EOF
[Unit]
Description=Cloudflare 터널 (BMS 평가지 전용, 나가는 연결만)
After=network-online.target bms-eval-door.socket
Wants=network-online.target
Requires=bms-eval-door.socket
PartOf=bms-eval-door.socket
ConditionPathExists=$CONF/token
[Service]
User=cloudflared-bms
Group=cloudflared-bms
ExecStart=/usr/bin/cloudflared --no-autoupdate tunnel run --token-file $CONF/token
Restart=always
RestartSec=5
MemoryMax=256M
$(printf '%s\n' "${SANDBOX[@]}")
[Install]
WantedBy=multi-user.target
EOF
}

# cloudflared 와 똑같이 가둔 상태에서 실제로 무엇에 닿는지 시험 (root). 하나라도 어긋나면 실패
probe() {
  local a=() s
  for s in "${SANDBOX[@]}"; do a+=(-p "$s"); done
  systemd-run --quiet --wait --pipe --collect -p User=cloudflared-bms -p Group=cloudflared-bms "${a[@]}" \
    --setenv=H="$HOST" --setenv=S="$SOCK" /bin/bash -c "$PROBE"
}
PROBE='
bad=0; no() { echo "  실패: $*"; bad=1; }
[ -S "$S" ] || no "평가지 통로가 안 보임"
for f in /run/tailscale /run/ssh-unix-local /run/dbus/system_bus_socket /run/snapd.socket /run/systemd/private /etc/bms /etc/cpo /srv/apps /mnt; do
  ls "$f" >/dev/null 2>&1 && no "$f 가 보임"
done
gw=$(ip route show default 2>/dev/null | { read -r _ _ g _; echo "$g"; })
for ip in 127.0.0.1 $(hostname -I) $gw; do
  for port in 22 80 443 445 3101 3102 3103 5000 8443; do
    timeout 2 bash -c "</dev/tcp/$ip/$port" 2>/dev/null && no "$ip:$port 에 닿음"
  done
done
getent hosts region1.v2.argotunnel.com >/dev/null || no "DNS 가 안 됨"
timeout 6 bash -c "</dev/tcp/region1.v2.argotunnel.com/7844" 2>/dev/null || no "Cloudflare 로 나가는 길이 안 됨"
c=$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 --unix-socket "$S" -H "CF-Connecting-IP: 203.0.113.9" "http://$H/login")
[ "$c" = 404 ] || no "통로로 /login → $c (404 여야 함)"
c=$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 --unix-socket "$S" -H "CF-Connecting-IP: 203.0.113.9" "http://$H/hr/employees")
[ "$c" = 404 ] || no "통로로 /hr/employees → $c (404 여야 함)"
exit $bad
'

case "${1:-}" in
check)
  say "주소: $HOST"
  say "BMS: $(code "http://127.0.0.1:$PORT/healthz") (200 이면 정상)"
  command -v cloudflared >/dev/null && cloudflared --version || say "cloudflared: 없음"
  for u in bms-eval-door.socket cloudflared-bms.service; do say "$u: $(systemctl is-active "$u" 2>/dev/null || true)"; done
  for r in region1 region2; do timeout 6 bash -c "</dev/tcp/$r.v2.argotunnel.com/7844" 2>/dev/null && say "$r 나가는 길: 됨" || say "$r 나가는 길: 안 됨"; done
  guard && say "BMS 의 평가지 전용 규칙: 동작함" || say "BMS 의 평가지 전용 규칙: 아직 아님 (새 BMS 반영과 install 뒤에 동작)"
  ;;
install)
  root
  [ -f "$TOML" ] || die "$TOML 이 없습니다"
  grep -q '^allowed_hosts *= *\[' "$TOML" || die "$TOML 에 allowed_hosts 줄이 없습니다"
  if ! grep -q "\"$HOST\"" "$TOML"; then
    bak="$TOML.bak-eval-$(date +%Y%m%d-%H%M%S)"; cp -a "$TOML" "$bak"
    sed -i "s/^\(allowed_hosts *= *\[\)/\1\"$HOST\", /" "$TOML"
    systemctl restart bms
    for _ in $(seq 30); do [ "$(code "http://127.0.0.1:$PORT/healthz")" = 200 ] && break; sleep 1; done
    if [ "$(code "http://127.0.0.1:$PORT/healthz")" != 200 ] || ! guard; then
      cp -a "$bak" "$TOML"; systemctl restart bms
      die "BMS 가 도메인 요청을 막지 않아 설정을 되돌렸습니다. 새 BMS 가 먼저 반영되어야 합니다"
    fi
    say "BMS 설정에 $HOST 추가 (이전 설정: $bak)"
  fi
  guard || die "BMS 가 도메인 요청을 막지 않습니다"
  if ! command -v cloudflared >/dev/null; then
    install -d -m 755 /etc/apt/keyrings
    curl -fsSL https://pkg.cloudflare.com/cloudflare-public-v2.gpg -o /etc/apt/keyrings/cloudflare-public-v2.gpg
    echo 'deb [arch=amd64 signed-by=/etc/apt/keyrings/cloudflare-public-v2.gpg] https://pkg.cloudflare.com/cloudflared any main' > /etc/apt/sources.list.d/cloudflared.list
    apt-get update -q
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends cloudflared
  fi
  id cloudflared-bms >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin cloudflared-bms
  install -d -o root -g cloudflared-bms -m 750 "$CONF"
  printf 'nameserver 1.1.1.1\nnameserver 1.0.0.1\n' > "$CONF/resolv.conf"; chmod 644 "$CONF/resolv.conf"
  write_units
  systemctl daemon-reload
  systemctl enable --now bms-eval-door.socket
  say "가둔 상태 시험 (cloudflared 와 같은 규칙):"
  if ! probe; then systemctl disable --now bms-eval-door.socket bms-eval-door.service 2>/dev/null || true; die "가둔 상태 시험 실패. 통로를 다시 닫았습니다"; fi
  say "  모두 막힘·평가지 통로만 열림·Cloudflare 로 나가는 길 됨"
  say "준비 끝. 밖으로는 아직 열리지 않았습니다. 다음: sudo bash $0 start"
  ;;
start)
  root
  [ -d "$CONF" ] || die "install 을 먼저 실행해 주세요"
  guard || die "BMS 가 도메인 요청을 막지 않아 연결하지 않습니다"
  if [ ! -s "$CONF/token" ]; then
    read -rsp '터널 토큰을 붙여 넣고 Enter (화면에 보이지 않습니다): ' t; echo
    t="${t##* }"                                   # 대시보드의 설치 명령을 통째로 붙여 넣어도 마지막 토큰만
    [[ "$t" =~ ^[A-Za-z0-9_=-]{100,}$ ]] || die "토큰 모양이 아닙니다"
    ( umask 077; printf '%s' "$t" > "$CONF/token" ); unset t
    chown cloudflared-bms:cloudflared-bms "$CONF/token"; chmod 400 "$CONF/token"
  fi
  probe || die "가둔 상태 시험 실패. 연결하지 않습니다"
  systemctl enable --now cloudflared-bms.service
  sleep 6
  systemctl is-active --quiet cloudflared-bms.service || die "터널이 켜지지 않았습니다: journalctl -u cloudflared-bms -n 30"
  if journalctl -u cloudflared-bms --since '-30s' --no-pager | grep -q 'Registered tunnel connection'; then say "터널 연결됨"; else say "아직 연결 기록이 없습니다. 잠시 뒤 check 로 다시 확인해 주세요"; fi
  ;;
test)
  bad=0
  for p in / /login /healthz /hr/employees /mgmt/appraisal /settings /static/js/common.js /robot/ecount/x; do
    c=$(code "https://$HOST$p"); [ "$c" = 404 ] && r=정상 || { r='확인 필요'; bad=1; }
    say "$p → $c $r"
  done
  c=$(code "https://$HOST/appraisal/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"); [ "$c" = 200 ] && r=정상 || { r='확인 필요 (BMS 설정의 평가지 접속 주소를 넣었는지)'; bad=1; }
  say "평가지(없는 링크) → $c $r"
  exit $bad
  ;;
off)
  root
  systemctl disable --now cloudflared-bms.service bms-eval-door.socket bms-eval-door.service 2>/dev/null || true
  say "닫았습니다. 다시 열기: systemctl enable --now bms-eval-door.socket cloudflared-bms"
  ;;
units) UNITS="${2:?폴더}"; write_units ;;           # 시험용: 유닛 파일만 만들어 봄
*) sed -n '2,12p' "$0"; exit 1 ;;
esac
