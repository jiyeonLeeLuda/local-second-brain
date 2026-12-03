"""demo-data 스터디 노트를 청크로 잘라 임베딩하고, 모든 청크 쌍의 유사도를 높은 순으로 본다.

목적: "여기까지는 같은 주제, 여기부터는 아니다"라고 느껴지는 점수가 어디인지 실제 데이터로 보기.
실행 (backend 폴더에서):
  EMBED_BASE_URL=http://100.110.99.46:13305/api/v1 uv run python -m experiments.chunk_pairs
"""
import os
import re
from pathlib import Path

from app.config import Settings
from app.ingest.chunking import chunk_by_headings
from app.ingest.document import parse_file
from app.llm.embeddings import make_embedder

# 어느 폴더를 볼지. 기본은 demo-data. 개인 기록을 볼 때는 PAIRS_DIR 로 경로를 주고 FACTS_ONLY 를 켠다.
NOTES_DIR = Path(os.environ.get("PAIRS_DIR", Path(__file__).resolve().parents[2] / "demo-data" / "study"))
# 1 이면 본문을 한 글자도 출력하지 않는다 (점수, 파일명, 개수만). 일기에는 반드시 켠다.
FACTS_ONLY = os.environ.get("PAIRS_FACTS_ONLY") == "1"
# 1 이면 제목/소제목 접두어 없이 본문만 임베딩한다 (접두어 공유 효과를 빼고 보기)
NO_HEADING = os.environ.get("PAIRS_NO_HEADING") == "1"
# 비교 단위: chunk (앱과 같은 1200자 청크) | paragraph (빈 줄 기준 문단) | sentence (문장)
UNIT = os.environ.get("PAIRS_UNIT", "chunk")
MIN_CHARS = int(os.environ.get("PAIRS_MIN_CHARS", "10"))   # 이보다 짧은 조각은 버린다
TOP_N = 30          # 높은 순으로 몇 쌍을 보여 줄지

_SENT_END = re.compile(r"(?<=[.!?。])\s+|\n+")


def split_units(body: str) -> list[str]:
  if UNIT == "paragraph":
    parts = re.split(r"\n\s*\n", body)
  elif UNIT == "sentence":
    parts = _SENT_END.split(body)
  else:
    raise ValueError(UNIT)
  return [p.strip() for p in parts if p and len(p.strip()) >= MIN_CHARS]


# ---------- 배관: 읽기 → 자르기 → 임베딩 (레포 코드 재활용) ----------

def load_chunks(settings: Settings) -> list[dict]:
  """노트 전부를 청크로 자른다. 청크 하나는 {"note": 파일명, "heading": 제목 경로, "text": 본문}."""
  chunks = []
  for path in sorted(NOTES_DIR.glob("*.md")):
    doc = parse_file(path)
    if UNIT != "chunk":
      for k, text in enumerate(split_units(doc.body)):
        chunks.append({"note": path.stem, "heading": "", "text": text, "k": k})
      continue
    drafts = chunk_by_headings(
      doc.body, title=doc.title,
      max_chars=settings.chunk_max_chars, min_chars=settings.chunk_min_chars,
    )
    for d in drafts:
      text = d.text if NO_HEADING else d.embedding_text()
      chunks.append({"note": path.stem, "heading": d.heading_path, "text": text, "k": len([c for c in chunks if c["note"] == path.stem])})
  return chunks


def embed_chunks(settings: Settings, chunks: list[dict]) -> list[list[float]]:
  embedder = make_embedder(settings)
  return embedder.embed([c["text"] for c in chunks])


# ---------- 몸통: 여기부터 직접 채우기 ----------

def dot(a, b):
  # similarity_pairs.py 에서 쓴 것과 같다. 벡터가 정규화되어 있으니 내적 = 코사인.
  total = 0
  for x, y in zip(a, b):
    total = total + (x * y)
  return total


def all_pair_scores(vectors: list[list[float]]) -> list[tuple[float, int, int]]:
  """모든 청크 쌍 (i, j), i < j 의 점수를 [(점수, i, j), ...] 로 돌려준다."""
  pairs = []
  n = len(vectors)
  for i in range(n):
    for j in range(i + 1, n):          # j 를 i+1 부터: 같은 쌍 두 번 세지 않고, 자기 자신도 제외
      pairs.append((dot(vectors[i], vectors[j]), i, j))
  return pairs


def one_line(text: str, n: int = 60) -> str:
  return text.replace("\n", " ")[:n]


def describe(chunks, k) -> str:
  c = chunks[k]
  if FACTS_ONLY:                       # 본문도 소제목도 내보내지 않는다
    return f"[{c['note']}] {UNIT}#{c['k']} ({len(c['text'])}자)"
  return f"[{c['note']}] {c['heading'] or '(제목 없음)'} :: {one_line(c['text'])}"


def print_top_pairs(pairs, chunks, top_n=TOP_N):
  """점수 높은 순으로 top_n 쌍. 같은 노트 안의 쌍은 '같은', 다른 노트 사이는 '다른' 으로 표시."""
  print(f"=== 점수 높은 순 {top_n}쌍 ===")
  for score, i, j in sorted(pairs, reverse=True)[:top_n]:
    kind = "같은" if chunks[i]["note"] == chunks[j]["note"] else "다른"
    print(f"{score:.3f} {kind}")
    print(f"       A {describe(chunks, i)}")
    print(f"       B {describe(chunks, j)}")


def print_score_summary(pairs, chunks):
  """기준선마다 그 이상인 쌍 수. 같은 노트 / 다른 노트 로 나눠 센다."""
  print("=== 점수 분포 ===")
  print(f"전체 쌍 {len(pairs)}개")
  print(f"{'기준':>6}{'전체':>8}{'같은 노트':>10}{'다른 노트':>10}")
  for t in (0.9, 0.8, 0.7, 0.6, 0.5, 0.4):
    same = sum(1 for s, i, j in pairs if s >= t and chunks[i]["note"] == chunks[j]["note"])
    diff = sum(1 for s, i, j in pairs if s >= t and chunks[i]["note"] != chunks[j]["note"])
    print(f"{t:>6.1f}{same + diff:>8}{same:>10}{diff:>10}")


def print_band_examples(pairs, chunks, per_band=3):
  """점수 구간마다 '다른 노트' 쌍 몇 개씩. 기준선을 어디에 둘지 눈으로 판단하는 재료."""
  print("=== 구간별 예시 (다른 노트 사이 쌍만) ===")
  ordered = sorted(pairs, reverse=True)
  for hi, lo in ((0.9, 0.8), (0.8, 0.7), (0.7, 0.6), (0.6, 0.5), (0.5, 0.4)):
    band = [(s, i, j) for s, i, j in ordered
            if lo <= s < hi and chunks[i]["note"] != chunks[j]["note"]]
    print(f"--- {lo:.1f} ~ {hi:.1f}  ({len(band)}쌍) ---")
    step = max(1, len(band) // per_band)
    for s, i, j in band[::step][:per_band]:   # 구간 안에서 고르게 뽑기
      print(f"{s:.3f}")
      print(f"       A {describe(chunks, i)}")
      print(f"       B {describe(chunks, j)}")


if __name__ == "__main__":
  settings = Settings()
  print(f"폴더: {'(비공개)' if FACTS_ONLY else NOTES_DIR}  단위: {UNIT}  접두어: {'없음' if NO_HEADING or UNIT != 'chunk' else '제목 포함'}  출력: {'사실만' if FACTS_ONLY else '본문 포함'}")
  chunks = load_chunks(settings)
  print(f"노트 {len(set(c['note'] for c in chunks))}편 → 청크 {len(chunks)}개")
  if not chunks:
    raise SystemExit("노트가 없습니다. PAIRS_DIR 을 확인하세요.")
  vectors = embed_chunks(settings, chunks)
  print(f"임베딩 {len(vectors)}개, 차원 {len(vectors[0])}")

  pairs = all_pair_scores(vectors)
  print()
  print_score_summary(pairs, chunks)
  print()
  print_band_examples(pairs, chunks)
  print()
  print_top_pairs(pairs, chunks)
