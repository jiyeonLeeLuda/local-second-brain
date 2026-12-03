"""실험 출력에 나온 (날짜, 번호) 조각을 내 터미널에서만 확인한다. 출력은 내 화면에만 남는다.

실행 (backend 폴더에서):
  PAIRS_DIR=<모닝페이지 폴더> PAIRS_UNIT=sentence uv run python -m experiments.show_unit 2026-11-19 14 2026-12-01 21
날짜와 번호를 짝으로 여러 개 넘길 수 있다. PAIRS_UNIT 은 실험 때와 같게 준다 (sentence | paragraph).
"""
import sys

from experiments.chunk_pairs import NOTES_DIR, UNIT, split_units
from app.ingest.document import parse_file

args = sys.argv[1:]
if len(args) < 2 or len(args) % 2:
  raise SystemExit("사용법: show_unit <날짜> <번호> [<날짜> <번호> ...]")

for date, k in zip(args[::2], args[1::2]):
  path = NOTES_DIR / f"{date}.md"
  units = split_units(parse_file(path).body)
  k = int(k)
  print(f"[{date}] {UNIT}#{k} ({len(units[k])}자)")
  print("   ", units[k])
