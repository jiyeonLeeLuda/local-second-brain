"use client";

import { useState } from "react";
import { ErrorNotice } from "@/components/ErrorNotice/ErrorNotice";
import type { RequestFailure } from "@/hooks/useRequest";
import { api, toErrorMessage } from "@/lib/api/client";
import type {
  ConnectionAnswer,
  ConnectionPattern,
  InsightDirection,
  InsightReaction,
} from "@/lib/api/types";
import { formatScore } from "@/lib/format";
import styles from "./Connections.module.css";

/** percentile 1 = 가장 가까움 → "상위 1%" */
export function topPercent(percentile: number): string {
  return `상위 ${Math.max(1, Math.round((1 - percentile) * 100))}%`;
}

export const DIRECTION_LABEL: Record<InsightDirection, { chip: string; hint: string }> = {
  link: { chip: "의외의 연결", hint: "고민과 멀지만 이어지는, 생각해 본 적 없을 법한 과거 문장" },
  contradiction: { chip: "모순", hint: "놓치고 있을 법한, 반대편의 과거 문장" },
  assumption: { chip: "가정", hint: "고민 속에 숨은, 틀릴 수도 있는 가정" },
};

/** 한 번의 탭 반응 (plan §10, 2026-12-18 좋아 / 별로로 줄임). 고르지 않으면 중립 */
export const REACTION_LABEL: Record<InsightReaction, string> = {
  good: "좋아",
  bad: "별로",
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
  const hasNote = Boolean(ev || answer.pattern);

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

      {answer.pattern && <PatternNote pattern={answer.pattern} />}

      {ev?.kind === "general" && (
        <aside className={styles.footnote}>
          <p>
            <span className={styles.theoryLabel}>일반 지식 · 확인 필요</span> {ev.theory}
          </p>
        </aside>
      )}

      {answer.log_id !== null && <Reactions logId={answer.log_id} />}
    </>
  );
}

/**
 * 답 하나에 좋아 / 별로 중 하나. 다른 것을 누르면 바뀌고, 고른 것을 다시 누르면 지운다(중립).
 * 누르는 즉시 표시하고, 저장에 실패하면 이전 상태로 되돌린다.
 */
function Reactions({ logId }: { logId: number }) {
  const [current, setCurrent] = useState<InsightReaction | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function choose(reaction: InsightReaction) {
    const previous = current;
    const next = current === reaction ? null : reaction;
    setCurrent(next);
    setError(null);
    try {
      await api.react(logId, next);
    } catch (err) {
      setCurrent(previous);
      setError(`반응을 저장하지 못했습니다. ${toErrorMessage(err)}`);
    }
  }

  return (
    <div className={styles.reactions}>
      <div className={styles.reactionList} role="group" aria-label="이 답에 대한 반응">
        {(Object.keys(REACTION_LABEL) as InsightReaction[]).map((r) => (
          <button
            key={r}
            type="button"
            className={styles.reaction}
            aria-pressed={current === r}
            aria-label={REACTION_LABEL[r]}
            title={REACTION_LABEL[r]}
            onClick={() => void choose(r)}
          >
            <ThumbIcon down={r === "bad"} />
          </button>
        ))}
      </div>
      {error && (
        <p className={styles.reactionError} role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

/** 엄지 아이콘 (Lucide thumbs-up 모양, ISC). 별로는 같은 모양을 뒤집는다. 눌리면 CSS가 속을 채운다. */
function ThumbIcon({ down }: { down: boolean }) {
  return (
    <svg
      className={styles.reactionIcon}
      viewBox="0 0 24 24"
      width="16"
      height="16"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <g transform={down ? "rotate(180 12 12)" : undefined}>
        <path d="M7 10v12" />
        <path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z" />
      </g>
    </svg>
  );
}

/** 되풀이되는 생각 각주. 날짜와 횟수는 코드가 센 사실이다. */
function PatternNote({ pattern }: { pattern: ConnectionPattern }) {
  const first = pattern.dates[0];
  const last = pattern.dates[pattern.dates.length - 1];
  return (
    <aside className={styles.footnote}>
      <p>
        <span className={styles.patternLabel}>되풀이되는 생각</span> {pattern.days}일에 나옴
      </p>
      <p className={styles.noteSub}>
        {first} ~ {last} 사이 아침 글 {pattern.written_days}편 중 {pattern.days}편 · 가장 긴 공백{" "}
        {pattern.longest_gap_days}일 · 마지막으로 나온 뒤 {pattern.since_last_days}일
      </p>
      <p className={styles.patternDates}>
        {pattern.dates.map((d) => (
          <span key={d} className={styles.patternDate}>
            {d.slice(5)}
          </span>
        ))}
      </p>
      {pattern.sentences.map((st) => (
        <p key={st.chunk_id}>
          <span className={styles.noteDate}>{st.date ?? "날짜 없음"}</span> {st.text}
        </p>
      ))}
    </aside>
  );
}
