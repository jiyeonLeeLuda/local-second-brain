"use client";

import { ErrorNotice } from "@/components/ErrorNotice/ErrorNotice";
import type { RequestState } from "@/hooks/useRequest";
import type { ConnectionResponse, InsightDirection } from "@/lib/api/types";
import { formatScore } from "@/lib/format";
import styles from "./Connections.module.css";

/** percentile 1 = 가장 가까움 → "상위 1%" */
export function topPercent(percentile: number): string {
  return `상위 ${Math.max(1, Math.round((1 - percentile) * 100))}%`;
}

export const DIRECTION_LABEL: Record<InsightDirection, { chip: string; hint: string }> = {
  link: {
    chip: "연결",
    hint: "지금 고민과 잠재적으로 이어지지만 생각해 본 적 없을 법한 과거 문장과 그 이유",
  },
  contradiction: {
    chip: "모순",
    hint: "지금 고민과 모순이라 해석할 수도 있는, 놓치고 있을 법한 과거 문장과 그 이유",
  },
  assumption: {
    chip: "가정",
    hint: "지금 고민에 숨어 있는, 틀릴 수도 있는 암묵적 가정과 그 이유",
  },
};

interface ConnectionCardProps {
  direction: InsightDirection;
  state: RequestState<ConnectionResponse>;
  elapsed: number;
  onReroll: () => void;
}

export function ConnectionCard({ direction, state, elapsed, onReroll }: ConnectionCardProps) {
  const label = DIRECTION_LABEL[direction];
  const loading = state.status === "loading";
  const result = state.data;
  const ev = result?.evidence ?? null;

  return (
    <article
      className={styles.card}
      data-kind={direction}
      data-stale={(loading && result) || undefined}
      aria-busy={loading}
    >
      <header className={styles.cardHeader}>
        <span className={styles.chip} title={label.hint}>
          {label.chip}
        </span>
        <span className={styles.cardHint}>{label.hint}</span>
        {!loading && result && (
          <button type="button" className={styles.reroll} onClick={onReroll}>
            다시 고르기
          </button>
        )}
      </header>

      {loading && <p className={styles.loading}>{result ? "다시 고르는 중" : "찾는 중"}… {elapsed}초</p>}

      {state.status === "error" && <ErrorNotice error={state.error} />}

      {result && (
        <>
          {ev?.kind === "journal" && ev.chunk && (
            <dl className={styles.pair}>
              {result.input_sentence && (
                <div>
                  <dt>고민</dt>
                  <dd>{result.input_sentence}</dd>
                </div>
              )}
              {ev.bridge && (
                <div className={styles.bridgeRow}>
                  <dt>다리 · {ev.bridge.date ?? "날짜 없음"}</dt>
                  <dd>{ev.bridge.text}</dd>
                </div>
              )}
              <div>
                <dt>{ev.chunk.date ?? "날짜 없음"}</dt>
                <dd>{ev.chunk.text}</dd>
              </div>
            </dl>
          )}

          {ev?.kind === "general" && (
            <p className={styles.theory}>
              <span className={styles.theoryLabel}>일반 지식 · 확인 필요</span>{" "}
              {ev.theory}
            </p>
          )}

          {!ev && !result.raw && <p className={styles.none}>근거가 될 문장을 고르지 못했습니다.</p>}

          {result.assumption && (
            <p className={styles.assumption}>
              <span className={styles.assumptionLabel}>숨은 가정</span>{" "}
              {result.assumption}
            </p>
          )}

          {(result.reason || result.question) && (
            <blockquote className={styles.generated}>
              {result.reason && <p className={styles.reason}>{result.reason}</p>}
              {result.question && <p className={styles.question}>{result.question}</p>}
            </blockquote>
          )}

          {result.raw && (
            <details className={styles.rawBox}>
              <summary>모델 답을 형식대로 읽지 못했습니다. 원문 보기</summary>
              <p className={styles.raw}>{result.raw}</p>
            </details>
          )}

          <footer className={styles.facts}>
            {ev?.kind === "journal" && ev.chunk
              ? ev.bridge
                ? `고민과 ${formatScore(ev.score_to_input ?? NaN)} · 다리와 ${formatScore(ev.chunk.score)} · ${topPercent(ev.chunk.percentile)}`
                : `고민과 ${formatScore(ev.chunk.score)} · ${topPercent(ev.chunk.percentile)}`
              : result.near.length
                ? `가까운 문장 ${result.near.length}개를 보여 줬지만 고르지 않음`
                : ""}
          </footer>
        </>
      )}
    </article>
  );
}
