"use client";

import { ErrorNotice } from "@/components/ErrorNotice/ErrorNotice";
import type { RequestFailure } from "@/hooks/useRequest";
import type { ConnectionAnswer, InsightDirection } from "@/lib/api/types";
import { formatScore } from "@/lib/format";
import styles from "./Connections.module.css";

/** percentile 1 = 가장 가까움 → "상위 1%" */
export function topPercent(percentile: number): string {
  return `상위 ${Math.max(1, Math.round((1 - percentile) * 100))}%`;
}

export const DIRECTION_LABEL: Record<InsightDirection, { chip: string; hint: string }> = {
  link: { chip: "연결", hint: "생각해 본 적 없을 법한 과거 문장과 이어 보기" },
  contradiction: { chip: "모순", hint: "놓치고 있을 법한, 반대편의 과거 문장" },
  assumption: { chip: "가정", hint: "고민 속에 숨은, 틀릴 수도 있는 가정" },
};

interface ConnectionCardProps {
  direction: InsightDirection;
  answers: ConnectionAnswer[];
  /** 모델 답을 형식대로 읽지 못했을 때의 원문 (가장 최근 요청) */
  raw: string | null;
  loading: boolean;
  error: RequestFailure | null;
  elapsed: number;
  /** 아직 한 번도 요청하지 않음 (세 방향 차례 대기 중) */
  waiting: boolean;
  /** 더 뽑기를 보여 줄지 (다른 요청이 돌고 있으면 false) */
  canMore: boolean;
  onMore: () => void;
}

/**
 * 한 방향의 카드. 답 하나는 질문 → 배경 → 각주(근거) 순서로 보인다.
 * "더 뽑기"는 기존 답을 그대로 두고 아래에 새 답을 하나 더한다.
 */
export function ConnectionCard({
  direction,
  answers,
  raw,
  loading,
  error,
  elapsed,
  waiting,
  canMore,
  onMore,
}: ConnectionCardProps) {
  const label = DIRECTION_LABEL[direction];

  return (
    <article className={styles.card} data-kind={direction} aria-busy={loading}>
      <header className={styles.cardHeader}>
        <span className={styles.chip}>{label.chip}</span>
        <span className={styles.cardHint}>{label.hint}</span>
      </header>

      {answers.length > 0 && (
        <ol className={styles.answers}>
          {answers.map((a, i) => (
            <li key={i} className={styles.answer}>
              <AnswerBlock answer={a} />
            </li>
          ))}
        </ol>
      )}

      {waiting && !loading && answers.length === 0 && <p className={styles.none}>차례를 기다리는 중…</p>}

      {loading && (
        <p className={styles.loading}>
          {answers.length ? "하나 더 찾는 중" : "찾는 중"}… {elapsed}초
        </p>
      )}

      {error && <ErrorNotice error={error} />}

      {!loading && raw && (
        <details className={styles.rawBox}>
          <summary>모델 답을 형식대로 읽지 못했습니다. 원문 보기</summary>
          <p className={styles.raw}>{raw}</p>
        </details>
      )}

      {!loading && !waiting && !error && !raw && answers.length === 0 && (
        <p className={styles.none}>근거가 될 문장을 고르지 못했습니다.</p>
      )}

      {canMore && (
        <button type="button" className={styles.more} onClick={onMore}>
          더 뽑기
        </button>
      )}
    </article>
  );
}

function AnswerBlock({ answer }: { answer: ConnectionAnswer }) {
  const ev = answer.evidence;
  const hasNote = Boolean(ev);

  return (
    <>
      {answer.question && <p className={styles.question}>{answer.question}</p>}

      {(answer.assumption || answer.reason) && (
        <div className={styles.background}>
          {answer.assumption && (
            <p className={styles.assumption}>
              <span className={styles.assumptionLabel}>숨은 가정</span> {answer.assumption}
            </p>
          )}
          {answer.reason && (
            <p className={styles.reason}>
              {answer.reason}
              {hasNote && <sup className={styles.noteMark}>근거</sup>}
            </p>
          )}
        </div>
      )}

      {ev?.kind === "journal" && ev.chunk && (
        <aside className={styles.footnote}>
          <p>
            <span className={styles.noteDate}>{ev.chunk.date ?? "날짜 없음"}</span> {ev.chunk.text}
          </p>
          {ev.bridge && (
            <p className={styles.noteSub}>
              <span className={styles.noteDate}>다리 · {ev.bridge.date ?? "날짜 없음"}</span>{" "}
              {ev.bridge.text}
            </p>
          )}
          {answer.input_sentence && (
            <p className={styles.noteSub}>
              <span className={styles.noteDate}>고민 문장</span> {answer.input_sentence}
            </p>
          )}
          <p className={styles.facts}>
            {ev.bridge
              ? `고민과 ${formatScore(ev.score_to_input ?? NaN)} · 다리와 ${formatScore(ev.chunk.score)}`
              : `고민과 ${formatScore(ev.chunk.score)} · ${topPercent(ev.chunk.percentile)}`}
          </p>
        </aside>
      )}

      {ev?.kind === "general" && (
        <aside className={styles.footnote}>
          <p>
            <span className={styles.theoryLabel}>일반 지식 · 확인 필요</span> {ev.theory}
          </p>
        </aside>
      )}
    </>
  );
}
