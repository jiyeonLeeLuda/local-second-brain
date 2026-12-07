"use client";

import { useId, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useElapsedSeconds } from "@/hooks/useElapsedSeconds";
import { useRequest } from "@/hooks/useRequest";
import { api } from "@/lib/api/client";
import type { ConnectionRequest, ConnectionResponse, InsightDirection } from "@/lib/api/types";
import { formatCount } from "@/lib/format";
import { ConnectionCard } from "./ConnectionCard";
import styles from "./Connections.module.css";

const DIRECTIONS: InsightDirection[] = ["link", "contradiction", "assumption"];

const newSeed = () => Math.floor(Math.random() * 2 ** 31);

const connectFn = (body: ConnectionRequest, signal: AbortSignal) => api.connections(body, signal);

/**
 * 오늘의 연결 (plan §9, 2026-12-07). 입력창의 글이 "지금의 고민"이고, 비워 두면 가장 최근 아침 글.
 * 연결 / 모순 / 가정 세 방향을 차례로 요청해 끝나는 카드부터 보여 준다. 로컬 모델 서버는 한 번에
 * 하나씩 답하므로 동시에 보내면 뒤의 요청이 줄 서다 시간 초과가 난다 (2026-12-07 맥미니에서 확인).
 * 카드별 "다시 고르기"는 같은 입력으로 지금까지 보여준 문장을 빼고 그 방향만 다시 고른다.
 */
export function ConnectionsWorkspace() {
  const [text, setText] = useState("");
  const inputId = useId();
  // 이번 입력에 대해 이미 보여준 문장 id (세 카드 공통). 입력이 바뀌면 비운다.
  const shownRef = useRef<{ text: string; ids: number[] }>({ text: "", ids: [] });
  // 진행 중인 "세 방향으로 보기" 실행의 번호. 취소나 새 실행이 오면 남은 방향은 건너뛴다.
  const runIdRef = useRef(0);

  const link = useRequest(connectFn);
  const contradiction = useRequest(connectFn);
  const assumption = useRequest(connectFn);
  const requests: Record<InsightDirection, typeof link> = { link, contradiction, assumption };

  const anyLoading = DIRECTIONS.some((d) => requests[d].state.status === "loading");
  const started = DIRECTIONS.some((d) => requests[d].state.status !== "idle");
  const elapsed = useElapsedSeconds(anyLoading);
  const first = DIRECTIONS.map((d) => requests[d].state.data).find(Boolean) as
    | ConnectionResponse
    | undefined;

  async function runOne(direction: InsightDirection, trimmed: string, seed: number) {
    const body: ConnectionRequest = { direction, seed };
    if (trimmed) body.text = trimmed;
    if (shownRef.current.ids.length) body.exclude_chunk_ids = shownRef.current.ids;
    const data = await requests[direction].run(body);
    if (data) shownRef.current.ids = [...shownRef.current.ids, ...data.shown_chunk_ids];
  }

  async function runAll() {
    const trimmed = text.trim();
    shownRef.current = { text: trimmed, ids: [] };
    const seed = newSeed();
    const runId = ++runIdRef.current;
    for (const d of DIRECTIONS) {
      if (runIdRef.current !== runId) return; // 취소되었거나 새 실행이 시작됨
      await runOne(d, trimmed, seed);
    }
  }

  function reroll(direction: InsightDirection) {
    const trimmed = text.trim();
    if (shownRef.current.text !== trimmed) shownRef.current = { text: trimmed, ids: [] };
    void runOne(direction, trimmed, newSeed());
  }

  function cancelAll() {
    runIdRef.current += 1;
    for (const d of DIRECTIONS) requests[d].cancel();
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!anyLoading) void runAll();
  }

  function handleKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.nativeEvent.isComposing) return;
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      if (!anyLoading) void runAll();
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
          placeholder="지금의 고민을 적어 주세요. 비워 두면 가장 최근 아침 글을 고민으로 삼습니다."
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
          <button type="submit" className={styles.primary} disabled={anyLoading}>
            {anyLoading ? "처리 중…" : "세 방향으로 보기"}
          </button>
        </div>
      </form>

      <div className={styles.results} aria-live="polite">
        {first && (
          <p className={styles.inputLine}>
            {first.input.kind === "journal"
              ? `${first.input.date ?? "날짜 없음"}의 아침 글`
              : "입력한 고민"}
            {" · "}
            {formatCount(first.input.sentences)}문장
            {" · 과거 문장 "}
            {formatCount(first.candidates)}개와 비교
          </p>
        )}

        {started && (
          <div className={styles.cards}>
            {DIRECTIONS.map((d) => (
              <ConnectionCard
                key={d}
                direction={d}
                state={requests[d].state}
                elapsed={elapsed}
                onReroll={() => reroll(d)}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
