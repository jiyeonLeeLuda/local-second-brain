#!/usr/bin/env bash
# 매일 아침 맥미니에서 한 번 실행되는 갱신 작업 (launchd가 부릅니다. 설치: scripts/install_daily_refresh.sh)
#   1. 노트 볼트(HOST_NOTES_DIR)를 git pull
#   2. 앱 저장소를 fetch → 새 커밋이 있거나 컨테이너가 꺼져 있으면 ./deploy.sh (pull + 재빌드)
#   3. 컨테이너 안에서 노트 인덱싱 (기본: study journal)
# 출력은 ~/Library/Logs/local-second-brain/daily-refresh.log 에 쌓입니다. 일기 본문은 로그에 남지 않습니다
# (인덱싱 보고는 파일 수와 오류만 출력합니다).
#
# 직접 실행:  ./scripts/daily_refresh.sh
# 환경 변수:  REFRESH_SOURCES="study journal"  VAULT_DIR=<볼트 경로, 기본은 .env의 HOST_NOTES_DIR>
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
log "=== daily refresh start (repo=$REPO)"

# ---- 1. 노트 볼트 pull ------------------------------------------------------
if [[ -n "$VAULT" && -d "$VAULT/.git" ]]; then
  if out=$(git -C "$VAULT" pull --ff-only 2>&1); then
    log "vault: $(tail -n1 <<<"$out")"
  else
    # 볼트 pull 실패는 치명적이지 않습니다. 어제까지의 노트로 계속 진행합니다.
    log "vault pull failed (계속 진행): $(tail -n1 <<<"$out")"
  fi
else
  log "vault: git 저장소가 아니거나 경로 없음 ($VAULT), pull 건너뜀"
fi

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

log "=== daily refresh done"
