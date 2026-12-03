"""단어 쌍의 임베딩 유사도를 내 예상과 비교하는 실험.

실행 (backend 폴더에서):
  EMBED_BASE_URL=http://100.110.99.46:13305/api/v1 uv run python -m experiments.similarity_pairs
단어를 문장에 넣어 비교하려면 틀을 환경변수로 준다. {} 자리에 단어가 들어간다:
  PAIR_TEMPLATE='오늘 모닝페이지에 {}에 대해 썼다.' EMBED_BASE_URL=... uv run python -m experiments.similarity_pairs
"""
import math
import os

from app.config import Settings
from app.llm.embeddings import make_embedder

TEMPLATE = os.environ.get("PAIR_TEMPLATE", "{}")

# (단어1, 단어2, 내 예상 점수). 앞 5쌍은 유의어, 뒤 5쌍은 무관한 쌍
pairs = [
  ("믿음", "신뢰", 0.8),
  ("불안", "걱정", 0.85),
  ("고통", "괴로움", 0.9),
  ("회피", "방어기제", 0.6),
  ("보람", "기쁨", 0.75),
  ("신뢰", "임베딩", 0.3),
  ("괴로움", "식사", 0.35),
  ("기도", "개발", 0.2),
  ("회피", "산책", 0.4),
  ("보람", "AI", 0.5),
]


def dot(a, b):
  total = 0
  for x, y in zip(a, b):
    total = total + (x * y)
  return total


def cosine(a, b):
  dot_ab = dot(a, b)                 # 1. 두 벡터의 내적
  length_a = math.sqrt(dot(a, a))    # 2. a의 길이 = 자기 자신과의 내적에 제곱근
  length_b = math.sqrt(dot(b, b))    # 3. b의 길이
  return dot_ab / (length_a * length_b)   # 4. 내적 ÷ (길이 × 길이)


# 1. 함수 검사 (둘 다 0.96 이어야 함. 틀리면 여기서 멈춤)
small_a = [0.6, 0.8, 0.0]
small_b = [0.8, 0.6, 0.0]
assert round(dot(small_a, small_b), 2) == 0.96
assert round(cosine(small_a, small_b), 2) == 0.96

# 2. 10쌍에 나오는 단어를 전부 모아 한 번에 임베딩
words = []
for a, b, s in pairs:
  for w in (a, b):
    if w not in words:          # 같은 단어는 한 번만
      words.append(w)

texts = [TEMPLATE.format(w) for w in words]   # 틀이 없으면 단어 그대로
print("임베딩 입력 예:", texts[0])

settings = Settings()
embedder = make_embedder(settings)
vecs = embedder.embed(texts)                 # 입력 순서대로 벡터가 옴
vectors = dict(zip(words, vecs))             # {"믿음": [...], "신뢰": [...], ...}

# 3. 쌍마다 예상 vs 실제
print(f"{'쌍':<14}{'예상':>6}{'실제':>6}{'차이':>7}")
actuals = []
for a, b, expected in pairs:
  actual = cosine(vectors[a], vectors[b])
  actuals.append(actual)
  print(f"{a + '-' + b:<14}{expected:>6.2f}{actual:>6.2f}{actual - expected:>+7.2f}")

# 4. 유의어 최저점과 무관한 쌍 최고점 사이가 기준선이 들어갈 자리
synonym_low = min(actuals[:5])
unrelated_high = max(actuals[5:])
print()
print(f"유의어 5쌍 최저점:   {synonym_low:.2f}")
print(f"무관한 5쌍 최고점:   {unrelated_high:.2f}")
print(f"사이 간격:           {synonym_low - unrelated_high:+.2f}  (양수면 기준선을 그 사이에 둘 수 있음)")
