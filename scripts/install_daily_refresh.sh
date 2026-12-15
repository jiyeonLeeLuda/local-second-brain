#!/usr/bin/env bash
# 맥미니에 자동 갱신(scripts/daily_refresh.sh)을 launchd 사용자 에이전트로 등록합니다.
# 30분마다 볼트를 커밋·pull·push 하고(맥북프로와 같은 주기), 재배포·인덱싱은 --at 시각 이후 하루 한 번 합니다.
# 맥미니에서 로그인한 사용자로 실행합니다 (화면 공유 터미널이나 SSH 둘 다 됩니다).
#
#   ./scripts/install_daily_refresh.sh              # 30분마다 볼트 동기화, 09:00 이후 하루 1회 재배포·인덱싱
#   ./scripts/install_daily_refresh.sh --at 07:30   # 하루 1회 작업 시각 변경
#   ./scripts/install_daily_refresh.sh --every 15   # 볼트 동기화 주기(분) 변경
#   ./scripts/install_daily_refresh.sh --run-now    # 등록하고 바로 한 번 실행
#   ./scripts/install_daily_refresh.sh --status     # 등록 상태와 최근 로그
#   ./scripts/install_daily_refresh.sh --uninstall
#
# 왜 cron이 아니라 launchd 사용자 에이전트인가: Docker Desktop이 이미지를 빌드할 때 로그인 키체인을 읽는데,
# gui 도메인의 에이전트는 콘솔에 로그인된 사용자 세션 안에서 돌아가므로 키체인이 열려 있습니다.
# SSH 세션이나 cron에서는 "keychain cannot be accessed" 오류로 빌드가 실패합니다.
set -euo pipefail

LABEL="com.local-second-brain.daily-refresh"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG_DIR="$HOME/Library/Logs/local-second-brain"
LOG="$LOG_DIR/daily-refresh.log"
REPO=$(cd "$(dirname "$0")/.." && pwd)
DOMAIN="gui/$(id -u)"
AT="09:00"
EVERY=30
ACTION="install"
RUN_NOW=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --at) AT="$2"; shift 2 ;;
    --every) EVERY="$2"; shift 2 ;;
    --run-now) RUN_NOW=1; shift ;;
    --status) ACTION="status"; shift ;;
    --uninstall) ACTION="uninstall"; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

[[ "$AT" =~ ^([01]?[0-9]|2[0-3]):([0-5][0-9])$ ]] || { echo "--at 은 HH:MM 형식 (예: 09:00)" >&2; exit 2; }
HOUR=$((10#${BASH_REMATCH[1]}))
MINUTE=$((10#${BASH_REMATCH[2]}))
[[ "$EVERY" =~ ^[0-9]+$ && "$EVERY" -ge 5 ]] || { echo "--every 는 5 이상의 분 단위 정수" >&2; exit 2; }

status() {
  if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
    echo "등록됨: $LABEL ($PLIST)"
    launchctl print "$DOMAIN/$LABEL" | grep -E "state|last exit code|run interval|program " | sed 's/^/  /'
  else
    echo "등록 안 됨: $LABEL"
  fi
  if [[ -f "$LOG" ]]; then
    echo "최근 로그 ($LOG):"
    tail -n 12 "$LOG" | sed 's/^/  /'
  fi
}

uninstall() {
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "해제됨: $LABEL (로그는 $LOG 에 남아 있습니다)"
}

install() {
  [[ -x "$REPO/scripts/daily_refresh.sh" ]] || chmod +x "$REPO/scripts/daily_refresh.sh"
  [[ -f "$REPO/.env" ]] || { echo "$REPO/.env 가 없습니다. 먼저 deploy.sh 가 돌아가는 상태여야 합니다." >&2; exit 1; }
  mkdir -p "$(dirname "$PLIST")" "$LOG_DIR"

  cat >"$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$REPO/scripts/daily_refresh.sh</string>
  </array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>StartInterval</key><integer>$((EVERY * 60))</integer>
  <key>EnvironmentVariables</key>
  <dict>
    <key>DAILY_AT</key><string>$(printf '%02d:%02d' "$HOUR" "$MINUTE")</string>
  </dict>
  <key>RunAtLoad</key><false/>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
EOF
  plutil -lint -s "$PLIST"

  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  launchctl bootstrap "$DOMAIN" "$PLIST"
  printf '등록됨: %d분마다 %s 실행 (볼트 동기화), 재배포·인덱싱은 %02d:%02d 이후 하루 1회\n' "$EVERY" "$REPO/scripts/daily_refresh.sh" "$HOUR" "$MINUTE"
  echo "로그: $LOG"

  if [[ "$RUN_NOW" == 1 ]]; then
    echo "지금 한 번 실행합니다 (몇 분 걸릴 수 있습니다)..."
    launchctl kickstart "$DOMAIN/$LABEL"
    for _ in $(seq 1 120); do
      sleep 5
      if [[ -f "$LOG" ]] && tail -n 3 "$LOG" | grep -qE "daily refresh done|FAIL:"; then break; fi
    done
    tail -n 15 "$LOG" | sed 's/^/  /'
  fi
}

case "$ACTION" in
  install) install ;;
  status) status ;;
  uninstall) uninstall ;;
esac
