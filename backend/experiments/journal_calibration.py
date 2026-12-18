"""아침 글로 '오늘의 연결' 기준값을 실측한다 (계획서 §9-5 열린 과제).

재는 것:
  1. 최소 문장 길이 (journal_min_sentence_chars): 길이별로 '여러 날에 되풀이되는 문장' 비율
  2. 중복 제거 기준 (connection_dedup_score): 유사도 구간별로 글자가 얼마나 같은지
  3. 의외의 연결 구간 (connection_bridge_band, connection_far_max_percentile):
     하루씩 고민으로 삼아 앱과 같은 방식으로 A·B·C를 골라 보고, 각 쌍이 전체 쌍 분포에서 어디쯤인지

출력은 숫자뿐이다 (점수, 길이, 개수, 날짜). 원문은 한 글자도 터미널에 내지 않는다.
경계 근처 예문을 직접 보고 싶으면 CALIB_EXAMPLES 에 파일 경로를 준다. 그 파일에만 원문이 들어간다.
그 파일은 레포 밖에 두고, 개발 보조 AI에게 보여 주지 않는다.

실행 (backend 폴더에서, numpy는 이 실험에만 쓴다):
  CALIB_DIR=<아침 글 폴더> \\
    uv run --with numpy python -m experiments.journal_calibration
  # 예문 파일까지:
  CALIB_EXAMPLES=~/Desktop/calibration-examples.md CALIB_DIR=... uv run --with numpy python -m ...
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import random
import re
import statistics
from pathlib import Path

import numpy as np

from app.config import Settings
from app.ingest.chunking import chunk_by_sentence
from app.ingest.document import parse_file
from app.llm.embeddings import make_embedder

CALIB_DIR = Path(os.environ.get("CALIB_DIR", "")).expanduser()
EXAMPLES = os.environ.get("CALIB_EXAMPLES")
CACHE_DIR = Path(os.environ.get("CALIB_CACHE", "/tmp/journal-calibration-cache")).expanduser()
LENGTHS = [1, 5, 8, 10, 12, 15, 20, 25, 30]
REPEAT_SIM = 0.90  # 다른 날 문장과 이만큼 비슷하면 '되풀이'로 센다
BANDS = [  # (bridge band, far max percentile)
    ((0.55, 0.85), 0.40),  # 현재 설정
    ((0.40, 0.70), 0.40),
    ((0.70, 0.95), 0.40),
    ((0.55, 0.85), 0.20),
    ((0.55, 0.85), 0.60),
]
BRIDGE_TRIES = 6
SEEDS = 5


def norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", text).lower()


# ---------------------------------------------------------------- 읽기와 임베딩


def load_sentences() -> list[dict]:
    out = []
    for path in sorted(CALIB_DIR.glob("*.md")):
        doc = parse_file(path)
        day = str(doc.date or path.stem)
        for d in chunk_by_sentence(doc.body, min_chars=1):
            out.append({"day": day, "text": d.text})
    return out


def embed_all(texts: list[str], settings: Settings) -> np.ndarray:
    """벡터는 문장 해시를 키로 캐시한다 (원문은 캐시에 넣지 않음)."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / f"{re.sub(r'[^A-Za-z0-9]+', '_', settings.embed_model)}.json"
    cache = json.loads(cache_file.read_text()) if cache_file.exists() else {}
    keys = [hashlib.sha256(t.encode()).hexdigest() for t in texts]
    missing = sorted({(k, t) for k, t in zip(keys, texts, strict=True) if k not in cache})
    if missing:
        embedder = make_embedder(settings)
        vecs = embedder.embed([t for _, t in missing])
        for (k, _), v in zip(missing, vecs, strict=True):
            cache[k] = list(v)
        cache_file.write_text(json.dumps(cache))
    m = np.array([cache[k] for k in keys], dtype=np.float32)
    return m / np.linalg.norm(m, axis=1, keepdims=True)


def pct(values, q) -> float:
    return float(np.percentile(values, q))


# ---------------------------------------------------------------- 1. 최소 길이


def length_report(sents, sim, days) -> None:
    n = len(sents)
    other_day = days[:, None] != days[None, :]
    best_other = np.where(other_day, sim, -1).max(axis=1)
    repeat_days = (np.where(other_day, sim, -1) >= REPEAT_SIM)
    # 몇 개의 다른 날에 되풀이되는지
    repeat_count = np.array([len(set(days[repeat_days[i]])) for i in range(n)])
    lengths = np.array([len(s["text"]) for s in sents])

    print("\n## 1. 최소 문장 길이")
    print(f"문장 {n}개, 길이 중앙값 {int(np.median(lengths))}자, "
          f"되풀이 기준: 다른 날 문장과 유사도 ≥ {REPEAT_SIM}")
    print(f"{'길이':>9}{'문장':>6}{'되풀이':>7}{'3일+':>6}{'비율':>7}")
    edges = [0, 5, 8, 10, 12, 15, 20, 25, 30, 40, 60, 10_000]
    for lo, hi in zip(edges[:-1], edges[1:], strict=True):
        sel = (lengths >= lo) & (lengths < hi)
        k = int(sel.sum())
        if not k:
            continue
        rep = int((repeat_count[sel] >= 1).sum())
        rep3 = int((repeat_count[sel] >= 3).sum())
        label = f"{lo}-{hi - 1}" if hi < 10_000 else f"{lo}+"
        print(f"{label:>9}{k:>6}{rep:>7}{rep3:>6}{rep / k:>7.0%}")

    print("\n기준값마다: 남는 문장, 남는 되풀이 문장, 다른 날 상위 30쌍 중 짧은 문장이 낀 쌍")
    pairs = top_cross_pairs(sim, days, 30)
    for L in LENGTHS:
        keep = lengths >= L
        dropped_unique = int(((~keep) & (repeat_count == 0)).sum())
        in_top = sum(1 for i, j, _ in pairs if lengths[i] < L or lengths[j] < L)
        print(f"  ≥{L:>2}자: 남는 {int(keep.sum()):>5}, 되풀이 {int((keep & (repeat_count >= 1)).sum()):>4}, "
              f"버려지는 비되풀이 {dropped_unique:>4}, 상위30쌍 중 제외 {in_top:>2}")
    _ = best_other


def top_cross_pairs(sim, days, k):
    n = len(days)
    iu = np.triu_indices(n, 1)
    vals = sim[iu]
    mask = days[iu[0]] != days[iu[1]]
    idx = np.argsort(-np.where(mask, vals, -9))[:k]
    return [(int(iu[0][t]), int(iu[1][t]), float(vals[t])) for t in idx]


# ---------------------------------------------------------------- 2. 중복 제거


def dedup_report(sents, sim, days, min_len) -> list:
    print("\n## 2. 중복 제거 기준 (다른 날 문장 쌍, 길이 ≥", min_len, "자)")
    lengths = np.array([len(s["text"]) for s in sents])
    n = len(sents)
    iu = np.triu_indices(n, 1)
    vals = sim[iu]
    ok = (days[iu[0]] != days[iu[1]]) & (lengths[iu[0]] >= min_len) & (lengths[iu[1]] >= min_len)
    buckets = [0.80, 0.85, 0.88, 0.90, 0.92, 0.94, 0.95, 0.96, 0.98, 1.01]
    print(f"{'유사도':>11}{'쌍':>6}{'글자 일치 중앙값':>12}{'완전 동일':>8}")
    examples = []
    for lo, hi in zip(buckets[:-1], buckets[1:], strict=True):
        sel = np.where(ok & (vals >= lo) & (vals < hi))[0]
        if not len(sel):
            print(f"{lo:.2f}-{min(hi, 1):.2f}{0:>6}")
            continue
        ratios, same = [], 0
        for t in sel:
            a, b = sents[iu[0][t]]["text"], sents[iu[1][t]]["text"]
            ratios.append(difflib.SequenceMatcher(None, norm(a), norm(b)).ratio())
            same += norm(a) == norm(b)
        print(f"{lo:.2f}-{min(hi, 1):.2f}{len(sel):>6}{statistics.median(ratios):>12.2f}{same:>8}")
        for t in sel[:3]:
            examples.append((f"유사도 {vals[t]:.3f}", sents[iu[0][t]], sents[iu[1][t]]))
    return examples


# ---------------------------------------------------------------- 3. 의외의 연결 구간


def link_report(sents, sim, days, min_len, dedup) -> list:
    print("\n## 3. 의외의 연결 구간 (앱과 같은 방식으로 A·B·C 고르기)")
    lengths = np.array([len(s["text"]) for s in sents])
    keep = np.where(lengths >= min_len)[0]
    sub = sim[np.ix_(keep, keep)]
    d = days[keep]
    iu = np.triu_indices(len(keep), 1)
    all_pairs = np.sort(sub[iu][d[iu[0]] != d[iu[1]]])

    def pair_rank(x: float) -> float:
        return float(np.searchsorted(all_pairs, x) / len(all_pairs))

    print(f"비교 대상 문장 {len(keep)}개. 다른 날 문장 한 쌍의 유사도 분포: "
          f"50%={pct(all_pairs, 50):.3f}, 90%={pct(all_pairs, 90):.3f}, 99%={pct(all_pairs, 99):.3f}")

    unique_days = sorted(set(d))
    examples = []
    for mode in ("day", "sentence"):
        label = ("고민 = 하루 아침 글 전체 (입력창을 비웠을 때, 최대 40문장)" if mode == "day"
                 else "고민 = 문장 하나 (입력창에 짧게 적었을 때를 흉내)")
        print(f"\n### {label}")
        # A마다 후보 풀 점수(A와의 최고 유사도)의 퍼짐
        spreads = {q: [] for q in (10, 40, 55, 85, 100)}
        queries = []
        for day in unique_days:
            a_all = np.where(d == day)[0]
            if mode == "day":
                step = max(len(a_all) / 40, 1)
                a_sets = [a_all[[int(i * step) for i in range(min(40, len(a_all)))]]]
            else:
                rng = random.Random(day)
                a_sets = [np.array([i]) for i in rng.sample(list(a_all), min(3, len(a_all)))]
            for a_idx in a_sets:
                c_idx = np.where(d != day)[0]
                score = sub[np.ix_(a_idx, c_idx)].max(axis=0)
                ok = score < dedup
                pool, pscore = c_idx[ok], score[ok]
                for q in spreads:
                    spreads[q].append(pct(pscore, q))
                queries.append((day, a_idx, pool, pscore))
        print("후보 풀 점수 (A와의 유사도) 중앙값: " + ", ".join(
            f"{q}%={statistics.median(v):.3f}" for q, v in spreads.items()))
        print("(현재 설정: 다리 B는 55~85% 구간, 먼 C는 40% 이하)")

        print(f"\n{'B 구간':>11}{'C 상한':>7}{'A-B':>7}{'B-C':>7}{'A-C':>7}{'B-C 쌍순위':>10}{'C가 B 이웃 몇위':>14}")
        for band, far_max in BANDS:
            ab, bc, ac, bcr, crank = [], [], [], [], []
            for day, a_idx, pool, pscore in queries:
                if len(pool) < 10:
                    continue
                order = np.argsort(pscore)
                perc = np.empty(len(pool))
                perc[order] = np.arange(len(pool)) / (len(pool) - 1)
                bridges = pool[(perc >= band[0]) & (perc <= band[1])]
                far = pool[perc <= far_max]
                for seed in range(SEEDS):
                    rng = random.Random(seed)
                    bl = list(bridges)
                    rng.shuffle(bl)
                    best = None
                    for b in bl[:BRIDGE_TRIES]:
                        cands = far[d[far] != d[b]]
                        if not len(cands):
                            continue
                        j = cands[np.argmax(sub[b, cands])]
                        if best is None or sub[b, j] > best[0]:
                            best = (sub[b, j], b, j)
                    if best is None:
                        continue
                    _, b, c = best
                    ab.append(sub[a_idx, b].max())
                    bc.append(sub[b, c])
                    ac.append(sub[a_idx, c].max())
                    bcr.append(pair_rank(sub[b, c]))
                    others = np.where(d != d[b])[0]
                    crank.append(int((sub[b, others] > sub[b, c]).sum()) + 1)
                    if (mode == "day" and seed == 0 and band == BANDS[0][0]
                            and far_max == BANDS[0][1] and len(examples) < 6):
                        a_best = a_idx[np.argmax(sub[a_idx, b])]
                        examples.append((f"고민 {day}: A-B {ab[-1]:.3f}, B-C {bc[-1]:.3f}, A-C {ac[-1]:.3f}",
                                         sents[keep[a_best]], sents[keep[b]], sents[keep[c]]))
            m = statistics.median
            print(f"{band[0]:.2f}-{band[1]:.2f}{far_max:>7.2f}{m(ab):>7.3f}{m(bc):>7.3f}{m(ac):>7.3f}"
                  f"{m(bcr):>10.3f}{int(m(crank)):>14}")
    print("\n칸 = 중앙값. A-B·A-C 는 고민 문장들과의 최고 유사도, B-C 쌍순위는 모든 다른 날 쌍 중 위치(1=가장 가까움),")
    print("'C가 B 이웃 몇위' 는 B와 가까운 다른 날 문장 순서에서 C가 몇 번째인지")
    return examples


# ---------------------------------------------------------------- main


def main() -> None:
    if not CALIB_DIR.is_dir():
        raise SystemExit("CALIB_DIR 에 아침 글 폴더를 주세요.")
    settings = Settings()
    sents = load_sentences()
    days = np.array([s["day"] for s in sents])
    vecs = embed_all([s["text"] for s in sents], settings)
    sim = vecs @ vecs.T
    print(f"# 아침 글 기준값 실측: {len(set(days))}일 ({min(days)} ~ {max(days)}), "
          f"임베딩 {settings.embed_model}")

    length_report(sents, sim, days)
    min_len = settings.journal_min_sentence_chars
    dedup = settings.connection_dedup_score
    ex_dedup = dedup_report(sents, sim, days, min_len)
    ex_link = link_report(sents, sim, days, min_len, dedup)

    if EXAMPLES:
        path = Path(EXAMPLES).expanduser()
        lines = ["# 기준값 실측 예문 (개인 기록: 레포·AI 대화에 넣지 말 것)\n", "## 중복 제거 구간별 예\n"]
        for label, a, b in ex_dedup:
            lines += [f"- **{label}**", f"  - {a['day']}: {a['text']}", f"  - {b['day']}: {b['text']}"]
        lines.append("\n## 의외의 연결 (현재 설정) 예\n")
        for label, a, b, c in ex_link:
            lines += [f"- **{label}**", f"  - A {a['day']}: {a['text']}",
                      f"  - B {b['day']}: {b['text']}", f"  - C {c['day']}: {c['text']}"]
        path.write_text("\n".join(lines) + "\n")
        print(f"\n예문 파일: {path}")


if __name__ == "__main__":
    main()
