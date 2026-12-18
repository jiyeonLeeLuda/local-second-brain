"use client";

import { useId, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useElapsedSeconds } from "@/hooks/useElapsedSeconds";
import { useRequest } from "@/hooks/useRequest";
import { api } from "@/lib/api/client";
import type {
  ConnectionAnswer,
  ConnectionRequest,
  ConnectionResponse,
  InsightDirection,
} from "@/lib/api/types";
import { formatCount } from "@/lib/format";
import { ConnectionCard } from "./ConnectionCard";
import styles from "./Connections.module.css";

const DIRECTIONS: InsightDirection[] = ["link", "contradiction", "assumption"];

const newSeed = () => Math.floor(Math.random() * 2 ** 31);

const connectFn = (body: ConnectionRequest, signal: AbortSignal) => api.connections(body, signal);

type Answers = Record<InsightDirection, ConnectionAnswer[]>;
type Raws = Record<InsightDirection, string | null>;

const emptyAnswers = (): Answers => ({ link: [], contradiction: [], assumption: [] });
const emptyRaws = (): Raws => ({ link: null, contradiction: null, assumption: null });

/**
 * 오늘의 연결 (plan §9, 2026-12-08). 입력창의 글이 "지금의 고민"이고, 비워 두면 실행하지 않는다
 * (2026-12-18: 아침 글 하루 전체를 고민으로 쓰면 의외의 연결이 멀지 않아 빈 입력을 없앰).
 * 연결 / 모순 / 가정에서 답을 하나씩 받아 보여 준다. 로컬 모델 서버는 한 번에 하나씩 답하므로
 * 세 방향은 차례로 요청한다 (동시에 보내면 뒤의 요청이 줄 서다 시간 초과, 2026-12-07 확인).
 * 카드의 "더 뽑기"는 지금까지 보여 준 문장을 빼고 답을 하나 더 받아 아래에 붙인다.
 */
export function ConnectionsWorkspace() {
  const [text, setText] = useState("");
  const [answers, setAnswers] = useState<Answers>(emptyAnswers);
  const [raws, setRaws] = useState<Raws>(emptyRaws);
  const [meta, setMeta] = useState<ConnectionResponse | null>(null);
  // 이번 실행에서 아직 첫 요청을 보내지 않은 방향 (차례 대기)
  const [waiting, setWaiting] = useState<Set<InsightDirection>>(new Set());
  const inputId = useId();
  // 이번 입력에 대해 이미 보여준 문장 id (세 카드 공통). 새로 실행하면 비운다.
  const shownRef = useRef<{ text: string; ids: number[] }>({ text: "", ids: [] });
  // 진행 중인 "세 방향으로 보기" 실행의 번호. 취소나 새 실행이 오면 남은 방향은 건너뛴다.
  const runIdRef = useRef(0);

  const link = useRequest(connectFn);
  const contradiction = useRequest(connectFn);
  const assumption = useRequest(connectFn);
  const requests: Record<InsightDirection, typeof link> = { link, contradiction, assumption };

  const anyLoading = DIRECTIONS.some((d) => requests[d].state.status === "loading");
  const canRun = !anyLoading && text.trim() !== "";
  const started = meta !== null || anyLoading || waiting.size > 0;
  const elapsed = useElapsedSeconds(anyLoading);

  async function fetchOne(direction: InsightDirection, trimmed: string, runId: number) {
    const body: ConnectionRequest = { direction, text: trimmed, seed: newSeed(), count: 1 };
    if (shownRef.current.ids.length) body.exclude_chunk_ids = shownRef.current.ids;
    setWaiting((prev) => {
      const next = new Set(prev);
      next.delete(direction);
      return next;
    });
    const data = await requests[direction].run(body);
    if (!data || runIdRef.current !== runId) return;
    shownRef.current.ids = [...shownRef.current.ids, ...data.shown_chunk_ids];
    setMeta((prev) => prev ?? data);
    setAnswers((prev) => ({ ...prev, [direction]: [...prev[direction], ...data.answers] }));
    setRaws((prev) => ({ ...prev, [direction]: data.answers.length ? null : data.raw }));
  }

  async function runAll() {
    const trimmed = text.trim();
    shownRef.current = { text: trimmed, ids: [] };
    const runId = ++runIdRef.current;
    setAnswers(emptyAnswers());
    setRaws(emptyRaws());
    setMeta(null);
    setWaiting(new Set(DIRECTIONS));
    for (const d of DIRECTIONS) {
      if (runIdRef.current !== runId) return; // 취소되었거나 새 실행이 시작됨
      await fetchOne(d, trimmed, runId);
    }
  }

  function more(direction: InsightDirection) {
    // 같은 고민에 대해 더 뽑는다. 입력창을 고쳤더라도 지금 보이는 결과의 고민을 쓴다.
    void fetchOne(direction, shownRef.current.text, runIdRef.current);
  }

  function cancelAll() {
    runIdRef.current += 1;
    setWaiting(new Set());
    for (const d of DIRECTIONS) requests[d].cancel();
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (canRun) void runAll();
  }

  function handleKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.nativeEvent.isComposing) return;
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      if (canRun) void runAll();
    }
  }

  return (
    <div className={styles.workspace}>
      <form className={styles.form} onSubmit={handleSubmit}>
        <label htmlFor={inputId} className="visually-hidden">
          지금의 고민
        </label>
        <textarea
          id={inputId}
          className={styles.textarea}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="지금의 고민을 적어 주세요."
          rows={3}
        />
        <div className={styles.actions}>
          <span className={styles.hint}>
            <kbd>⌘</kbd>/<kbd>Ctrl</kbd> + <kbd>Enter</kbd>
          </span>
          {anyLoading && (
            <button type="button" className={styles.secondary} onClick={cancelAll}>
              취소
            </button>
          )}
          <button type="submit" className={styles.primary} disabled={!canRun}>
            {anyLoading ? "처리 중…" : "세 방향으로 보기"}
          </button>
        </div>
      </form>

      <div className={styles.results} aria-live="polite">
        {meta && (
          <p className={styles.inputLine}>
            {meta.input.kind === "journal"
              ? `${meta.input.date ?? "날짜 없음"}의 아침 글`
              : "입력한 고민"}
            {" · "}
            {formatCount(meta.input.sentences)}문장
            {" · 과거 문장 "}
            {formatCount(meta.candidates)}개와 비교
          </p>
        )}

        {started && (
          <div className={styles.cards}>
            {DIRECTIONS.map((d) => {
              const state = requests[d].state;
              return (
                <ConnectionCard
                  key={d}
                  direction={d}
                  answers={answers[d]}
                  raw={raws[d]}
                  loading={state.status === "loading"}
                  error={state.status === "error" ? state.error : null}
                  elapsed={elapsed}
                  waiting={waiting.has(d)}
                  // 모델 서버는 한 번에 하나만 처리하므로 다른 요청이 도는 동안에는 숨긴다.
                  canMore={!anyLoading && waiting.size === 0}
                  onMore={() => more(d)}
                />
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
