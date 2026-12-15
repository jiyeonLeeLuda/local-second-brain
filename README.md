# Serendipity Journal (가칭)

감정과 직관에 논리를 보충해주고, 두서없이 쏟아낸 문장들 속에서 인사이트를 얻고자 이 도구를 개발하게 되었다. 모닝페이지라는 도구를 디지털 데이터로 옮겨와 키워드들간의 연결을 통해 새로운 영감, 창의성을 발견할 수 있는 시스템을 구축하고자 한다. 결과적으로 사용자는 이 시스템을 통해 창조성을 회복하고 생생활활한 삶을 살아갈 동기를 부여하며 스스로를 성찰하는 시간을 만들 수 있다.

모든 데이터와 모델은 집에 있는 Mac mini 안에서만 돕니다. 전체 계획은 [docs/plan-v0.3.md](docs/plan-v0.3.md)에 있습니다.

현재 단계는 **Phase 3: 오늘의 연결** 첫 버전(2026-12-03)입니다. 스터디 Q&A(Phase 1)는 그대로 동작합니다.

## 구조

```
backend/     FastAPI. 가져오기 → 청킹 → 임베딩 → Postgres+pgvector → 검색 → LLM
frontend/    Next.js. 오늘의 연결, 스터디 Q&A 화면
demo-data/   공개 가능한 데모 노트 (실제 개인 기록은 저장소 밖 ~/Notes)
eval/        검색 평가 질문
scripts/     Phase 0 점검 스크립트
docs/        계획서, 설계 결정 기록(ADR), 측정 결과
```

## 맥북에서 개발

필요한 것: Homebrew Postgres 17 + pgvector, [uv](https://docs.astral.sh/uv/), Node 22.18 이상.

```bash
brew install postgresql@17 pgvector && brew services start postgresql@17
createdb lsb_dev && createdb lsb_test
cp .env.example .env            # LLM_BASE_URL 등 기기별 값 수정

cd backend
uv sync
uv run alembic upgrade head
uv run python -m app.cli ingest --source study journal   # journal은 demo-data의 합성 일기
uv run python -m app.cli ask "JWT와 세션 인증의 차이는?"
uv run python -m app.cli connect                          # 오늘의 연결 (터미널 출력)
uv run uvicorn app.api:app --reload     # http://localhost:8000/docs

cd ../frontend
npm install && npm run dev              # http://localhost:3000
```

모델 서버 없이 돌리려면 `.env`에 `EMBED_PROVIDER=hash`를 둡니다. 검색은 되고, 답변 생성만 503을 돌려줍니다.

테스트:

```bash
cd backend && uv run pytest        # lsb_test DB 사용
cd frontend && npm test && npm run lint && npm run typecheck
```

## 오늘의 연결 (모드 1)

입력창에 적은 **지금의 고민**(비우면 가장 최근 아침 글)을 과거 아침 글의 문장 전체와 맞대어 세 방향으로 답합니다. 설계는 [계획서 §9](docs/plan-v0.3.md). 도구의 목적은 답을 주는 것이 아니라 내가 생각하게 하는 것이어서, 모든 답은 근거와 이유, 그리고 열린 질문 하나로 끝납니다.

- **의외의 연결**: 고민과 잠재적으로 이어지지만 생각해 본 적 없을 법한 과거 문장과 그 이유. 고민 A와 중간쯤 닿는 다리 문장 B를 고르고, B와는 가깝지만 A와는 먼 문장 C를 고릅니다(ABC 연결). 다리도 함께 보여 줍니다.
- **모순**: 고민과 모순이라 해석할 수도 있는, 놓치고 있을 법한 과거 문장과 그 이유. 임베딩은 반대 주장을 같은 자리에 놓으므로, 가까운 문장 몇 개를 모델에 보여 주고 반대 방향인 것을 고르게 합니다.
- **가정**: 고민에 숨어 있는, 틀릴 수도 있는 암묵적 가정과 그 이유.
- **되풀이되는 생각(도구)**: 고민과 가까운 과거 문장을 비슷한 것끼리 묶어, 여러 날에 나온 묶음마다 나온 날짜, 그 사이 쓴 아침 글 수, 가장 긴 공백, 마지막으로 나온 뒤 지난 날을 코드가 셉니다(`backend/app/patterns.py`). 세 카드 모두 이 표를 근거로 쓸 수 있고, 쓰면 각주에 날짜가 함께 나옵니다. 반복과 고민의 관계는 단정하지 않고 질문으로 돌립니다.
- 근거는 필수입니다. 내 과거 문장이면 날짜와 함께 인용하고(모델은 받은 후보 중에서만 고를 수 있음), 없으면 보편적 이론이나 연구 결과를 들되 화면에 "일반 지식 · 확인 필요"로 표시합니다.
- 방향마다 답을 **하나**씩 보여 줍니다. 카드의 "더 뽑기"는 지금까지 보여 준 문장을 빼고 답을 하나 더 받아 아래에 붙입니다. 세 방향은 차례로 요청되어 끝나는 카드부터 보입니다(로컬 모델 서버는 한 번에 하나씩 답함).
- 답은 **질문 → 배경 → 각주(근거)** 순서로 보입니다. 생각할 거리인 질문을 먼저 읽고, 왜 그 질문이 나왔는지 쉬운 설명을 본 뒤, 필요하면 근거 문장을 확인합니다.
- 모델은 심리상담가이자 예술가의 목소리로 JSON 하나를 답합니다. 프롬프트는 `backend/app/prompts/connection_persona.md`에 있고 직접 고칠 수 있습니다.
- 일기는 문장 단위로 인덱싱됩니다. 보여 준 근거는 `insight_log`에 id와 점수만 기록되고(본문 없음), 자주 나온 문장은 감점됩니다.
- 입력 문장은 URL이 아니라 POST 본문으로 보내서 접근 로그에 남지 않습니다.

## 개인 기록 보호

이 레포는 공개 레포입니다. 일기와 개인 노트는 **별도 비공개 레포(옵시디언 볼트)**에 두고, 앱은 그 폴더를 읽기만 합니다.

```
~/local-second-brain   공개. 코드와 데모 데이터만
~/<vault>              비공개. 모닝페이지, 개인 노트
```

세 겹으로 막습니다.

1. **구조**: 볼트는 이 레포 밖에 있고 `.gitignore`도 일기 폴더 패턴을 무시합니다. 앱은 볼트를 읽기 전용으로 마운트합니다.
2. **커밋 전 검사**: `scripts/privacy_guard.py`가 일기 폴더의 파일, `source_type: journal`인 노트, `.env`, 개인 경로를 막습니다. 클론한 기기마다 한 번 설치합니다.
   ```bash
   git config core.hooksPath scripts/git-hooks
   # 실제 개인 폴더 이름과 경로는 공개되지 않는 로컬 파일에 적습니다(.gitignore 대상)
   printf '%s\n' '<vault-folder-name>' '<morning-page-folder>' > .private-patterns
   ```
3. **CI 재검사**: GitHub Actions가 푸시마다 같은 검사를 다시 돌립니다.

데모용 일기가 필요하면 `demo-data/journal/`에 `synthetic: true` frontmatter를 붙인 합성 데이터만 둡니다.

## Mac mini에서 실행

```bash
git clone https://github.com/jiyeonLeeLuda/local-second-brain.git ~/local-second-brain
cd ~/local-second-brain
git config core.hooksPath scripts/git-hooks
cp .env.example .env   # POSTGRES_PASSWORD, HOST_NOTES_DIR=<볼트 경로>, SOURCE_DIRS, EMBED_* 설정
./scripts/phase0/check_model_server.sh localhost   # 모델 서버 주소, 임베딩 차원 확인
./deploy.sh            # git pull + docker compose up -d --build
```

- 노트 폴더는 컨테이너에 읽기 전용으로 마운트됩니다.
- 앱은 `BIND_ADDR`(기본 127.0.0.1)에만 열립니다. 원격 접속은 Tailscale IP를 지정합니다.
- 컨테이너는 호스트의 Lemonade를 `host.docker.internal:13305`로 호출합니다.

### 자동 갱신 (30분 볼트 동기화 + 하루 1회 재배포·인덱싱)

맥미니가 30분마다 노트 볼트의 로컬 변경을 커밋하고 `pull --rebase` 후 `push`합니다 (맥북프로 Obsidian Git과 같은 주기, force push 없음).
09:00 이후 첫 실행에서는 하루 한 번 앱에 새 커밋이 있으면 재배포하고, 공부 노트와 일기를 다시 인덱싱합니다.

```bash
./scripts/install_daily_refresh.sh --run-now   # launchd 사용자 에이전트 등록 + 지금 한 번 실행
./scripts/install_daily_refresh.sh --status    # 등록 상태와 최근 로그
./scripts/install_daily_refresh.sh --at 07:30  # 하루 1회 작업 시각 변경
./scripts/install_daily_refresh.sh --every 15  # 볼트 동기화 주기(분) 변경
./scripts/install_daily_refresh.sh --uninstall
```

- 실제 작업은 `scripts/daily_refresh.sh`이고, 로그는 `~/Library/Logs/local-second-brain/daily-refresh.log`에 쌓입니다 (파일 수와 오류만, 노트 본문은 없음).
- cron이 아니라 launchd **gui 도메인** 에이전트를 쓰는 이유: Docker Desktop이 빌드할 때 로그인 키체인을 읽으므로, 콘솔에 로그인된 사용자 세션 안에서 돌아야 합니다. SSH 세션에서 `./deploy.sh`를 돌리면 `keychain cannot be accessed` 오류가 납니다.
- 볼트 rebase가 충돌하면 abort하고 로컬 커밋만 남긴 채 push하지 않습니다. 로그에 `pull --rebase 충돌`이 보이면 볼트에서 직접 해결하세요.
- 맥미니는 잠자기가 꺼져 있어야 합니다 (`pmset -g`의 `sleep 0`). 하루 1회 작업은 09:00 이후 깨어 있는 첫 실행에서 돕니다.
- `./scripts/daily_refresh.sh --full` 은 시각과 상관없이 재배포·인덱싱까지 바로 돌립니다.

아이폰에서 받아쓴 아침 글을 볼트 저장소로 바로 보내는 단축어는 [docs/iphone-morning-page-shortcut.md](docs/iphone-morning-page-shortcut.md)를 따릅니다.

## 평가

```bash
cd backend
uv run python -m app.cli eval ../eval/study_questions.yaml --k 5      # 검색 hit@k, MRR
uv run python -m app.cli qa-eval ../eval/study_questions.yaml --out ../docs/results/qa.md
```

측정 결과는 [docs/results/](docs/results/)에 기록합니다.

## 원칙

- 원본은 언제나 내가 쓴 MD 파일입니다. 앱은 읽기만 합니다.
- 경계는 프롬프트가 아니라 권한과 코드로 강제합니다. 검색 대상 소스는 서버 코드에 고정되어 있습니다.
- 쓰는 동안 AI는 개입하지 않고, 성찰을 재촉하지 않습니다.
