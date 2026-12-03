"use client";

import type { ConnectionPick } from "@/lib/api/types";
import { formatScore } from "@/lib/format";
import styles from "./Connections.module.css";

/** percentile 1 = 가장 가까움 → "상위 1%" */
export function topPercent(percentile: number): string {
  return `상위 ${Math.max(1, Math.round((1 - percentile) * 100))}%`;
}

interface ConnectionCardProps {
  kind: "related" | "surprise";
  todaySentence: string;
  past: ConnectionPick;
  bridge?: ConnectionPick | null;
  /** 의외 문장이 입력과 얼마나 먼지 */
  scoreToInput?: number;
  generated: string | null;
}

const LABEL = {
  related: { chip: "관련된 문장", hint: "오늘 글과 가장 가까운 과거 문장" },
  surprise: { chip: "의외의 문장", hint: "직접 보면 멀지만 다리 문장을 거치면 이어지는 과거 문장" },
};

export function ConnectionCard({ kind, todaySentence, past, bridge, scoreToInput, generated }: ConnectionCardProps) {
  const label = LABEL[kind];
  const facts =
    kind === "related"
      ? `유사도 ${formatScore(past.score)} · ${topPercent(past.percentile)}`
      : bridge
        ? `오늘과 ${formatScore(scoreToInput ?? NaN)} · 다리와 ${formatScore(past.score)}`
        : `오늘과 ${formatScore(scoreToInput ?? NaN)} · 다리 없음(무작위)`;

  return (
    <article className={styles.card} data-kind={kind}>
      <header className={styles.cardHeader}>
        <span className={styles.chip} title={label.hint}>
          {label.chip}
        </span>
        <span className={styles.facts}>{facts}</span>
      </header>

      <dl className={styles.pair}>
        <div>
          <dt>오늘</dt>
          <dd>{todaySentence}</dd>
        </div>
        <div>
          <dt>{past.date ?? "날짜 없음"}</dt>
          <dd>{past.text}</dd>
        </div>
      </dl>

      {bridge && (
        <details className={styles.bridge}>
          <summary>다리가 된 문장 보기</summary>
          <p className={styles.bridgeDate}>{bridge.date ?? "날짜 없음"}</p>
          <p className={styles.bridgeText}>{bridge.text}</p>
          <p className={styles.bridgeNote}>오늘 문장과는 중간 거리, 위 과거 문장과는 가까운 문장입니다.</p>
        </details>
      )}

      {generated !== null && (
        <blockquote className={styles.generated}>{generated}</blockquote>
      )}
    </article>
  );
}
