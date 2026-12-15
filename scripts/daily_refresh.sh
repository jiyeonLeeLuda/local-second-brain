#!/usr/bin/env bash
# 맥미니 자동 갱신 (launchd가 30분마다 부릅니다. 설치: scripts/install_daily_refresh.sh)
#   1. [매 실행] 노트 볼트(HOST_NOTES_DIR): 로컬 변경 커밋 → pull --rebase → push  (맥북프로와 같은 30분 주기)
#   2. [하루 1회] 앱 저장소를 fetch → 새 커밋이 있거나 컨테이너가 꺼져 있으면 ./deploy.sh (pull + 재빌드)
#   3. [하루 1회] 컨테이너 안에서 노트 인덱싱 (기본: study journal)
# 2~3은 DAILY_AT(기본 09:00) 이후 첫 실행에서 하루 한 번만 돕니다 (오늘 했는지는 로그 폴더의 스탬프 파일로 판단).
# 출력은 ~/Library/Logs/local-second-brain/daily-refresh.log 에 쌓입니다. 일기 본문은 로그에 남지 않습니다
# (인덱싱 보고는 파일 수와 오류만 출력합니다).
#
# 직접 실행:  ./scripts/daily_refresh.sh          (볼트 동기화 + 오늘 아직 안 했으면 재배포·인덱싱)
#             ./scripts/daily_refresh.sh --full   (시각·스탬프와 상관없이 재배포·인덱싱까지)
# 환경 변수:  REFRESH_SOURCES="study journal"  VAULT_DIR=<볼트 경로, 기본은 .env의 HOST_NOTES_DIR>
#             DAILY_AT=09:00 (launchd plist가 넣어 줍니다)
set -uo pipefail

# launchd는 로그인 셸의 PATH를 모릅니다. docker는 /usr/local/bin 에 있습니다.
export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

cd "$(dirname "$0")/.." || exit 1
REPO=$(pwd)

log() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
fail() { log "FAIL: $*"; exit 1; }

[[ -f .env ]] || fail ".env 없음 ($REPO)"
env_value() { grep -E "^$1=" .env | head -1 | cut -d= -f2- | sed -E "s/^['\"]//; s/['\"]$//"; }

VAULT="${VAULT_DIR:-$(env_value HOST_NOTES_DIR)}"
SOURCES="${REFRESH_SOURCES:-study journal}"
DAILY_AT="${DAILY_AT:-09:00}"
STAMP_DIR="$HOME/Library/Logs/local-second-brain"
STAMP="$STAMP_DIR/daily-refresh.last-full"

# 오늘 재배포·인덱싱을 할 차례인가: --full 이거나, DAILY_AT 이 지났고 오늘 스탬프가 없을 때
FULL=0
if [[ "${1:-}" == "--full" ]]; then
  FULL=1
elif (( 10#$(date +%H%M) >= 10#$(tr -d : <<<"$DAILY_AT") )) && [[ "$(cat "$STAMP" 2>/dev/null)" != "$(date +%F)" ]]; then
  FULL=1
fi
[[ "$FULL" == 1 ]] && log "=== daily refresh start (repo=$REPO)"

# ---- 1. 노트 볼트 commit + pull + push ---------------------------------------
# 맥북프로가 30분마다 같은 원격에 pull/push 합니다. 그래서 맥미니는
#   - 자기 변경을 먼저 커밋하고
#   - pull --rebase 로 맥북 커밋 위에 올린 뒤
#   - push 합니다 (force push는 절대 하지 않음).
# 맥북이 그 사이에 push 해서 거절되면 rebase+push를 몇 번 다시 시도합니다.
# rebase 충돌이 나면 abort 하고 로컬 커밋만 남겨 둡니다 (다음 날 다시 시도, 로그에 FAIL 대신 경고).
# 커밋 메시지·로그에는 파일 수만 남기고 노트 본문은 남기지 않습니다.
vault_git() { git -C "$VAULT" "$@"; }

vault_sync() {
  local changed out attempt
  # 이전 실행이 rebase 도중 멈췄다면 손대지 않습니다.
  if [[ -d "$VAULT/.git/rebase-merge" || -d "$VAULT/.git/rebase-apply" || -f "$VAULT/.git/MERGE_HEAD" ]]; then
    log "vault: rebase/merge 진행 중인 상태라 건너뜀 (직접 확인 필요)"
    return 1
  fi

  changed=$(vault_git status --porcelain | wc -l | tr -d ' ')
  if [[ "$changed" -gt 0 ]]; then
    vault_git add -A \
      && vault_git commit --quiet -m "vault: mac-mini auto-commit $(date '+%F %H:%M') (${changed} files)" \
      || { log "vault: commit 실패"; return 1; }
    log "vault: 로컬 변경 ${changed}개 커밋"
  fi

  local before
  before=$(vault_git rev-parse '@{u}' 2>/dev/null)
  for attempt in 1 2 3; do
    if ! out=$(vault_git pull --rebase --quiet 2>&1); then
      vault_git rebase --abort >/dev/null 2>&1
      log "vault: pull --rebase 충돌, abort 후 로컬 커밋 유지 (push 안 함): $(tail -n1 <<<"$out")"
      return 1
    fi
    if [[ -n "$before" && "$(vault_git rev-parse '@{u}')" != "$before" ]]; then
      log "vault: 원격에서 $(vault_git rev-list --count "$before..@{u}")개 커밋 받음"
      before=$(vault_git rev-parse '@{u}')
    fi
    # 원격보다 앞선 커밋이 없으면 push할 것 없음
    if [[ "$(vault_git rev-list --count '@{u}..HEAD')" -eq 0 ]]; then
      # 30분마다 도니 변경 없는 실행은 로그를 남기지 않습니다 (하루 1회 실행 때만 한 줄).
      [[ "$FULL" == 1 ]] && log "vault: 동기화 완료 (push할 것 없음)"
      return 0
    fi
    if out=$(vault_git push --quiet 2>&1); then
      log "vault: push 완료"
      return 0
    fi
    log "vault: push 거절 (시도 $attempt), 다시 pull: $(tail -n1 <<<"$out")"
    sleep 10
  done
  log "vault: push 3회 실패, 로컬 커밋 유지"
  return 1
}

if [[ -n "$VAULT" && -d "$VAULT/.git" ]]; then
  # 볼트 동기화 실패는 치명적이지 않습니다. 지금 디스크에 있는 노트로 계속 진행합니다.
  vault_sync || log "vault sync 실패 (계속 진행)"
else
  log "vault: git 저장소가 아니거나 경로 없음 ($VAULT), 동기화 건너뜀"
fi

# 하루 1회 작업은 여기서 갈라집니다.
[[ "$FULL" == 1 ]] || exit 0

# ---- 2. Docker 준비 ---------------------------------------------------------
if ! docker info >/dev/null 2>&1; then
  log "docker not running, starting Docker Desktop"
  open -a Docker || fail "Docker Desktop을 열 수 없음"
  for _ in $(seq 1 36); do
    docker info >/dev/null 2>&1 && break
    sleep 5
  done
  docker info >/dev/null 2>&1 || fail "docker가 3분 안에 뜨지 않음"
fi

# ---- 3. 앱 pull + 재배포 (변경이 있을 때만) -----------------------------------
git fetch --quiet origin || fail "git fetch 실패"
local_rev=$(git rev-parse HEAD)
remote_rev=$(git rev-parse '@{u}')
running=$(docker compose ps --status running --services 2>/dev/null | wc -l | tr -d ' ')

if [[ "$local_rev" != "$remote_rev" || "$running" -lt 3 ]]; then
  log "deploy: $(git rev-parse --short HEAD) -> $(git rev-parse --short '@{u}') (running services: $running)"
  ./deploy.sh || fail "deploy.sh 실패"
else
  log "deploy: 변경 없음 ($(git rev-parse --short HEAD)), 재빌드 건너뜀"
fi

# ---- 4. 인덱싱 ---------------------------------------------------------------
# shellcheck disable=SC2086  # SOURCES는 공백으로 나눈 여러 인자
if docker compose exec -T backend python -m app.cli ingest --source $SOURCES; then
  log "ingest ok ($SOURCES)"
else
  fail "ingest 실패 (모델 서버가 꺼져 있는지 확인: ./scripts/phase0/check_model_server.sh localhost)"
fi

mkdir -p "$STAMP_DIR" && date +%F >"$STAMP"
log "=== daily refresh done"
