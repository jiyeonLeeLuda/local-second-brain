"use client";

import { useId, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { ErrorNotice } from "@/components/ErrorNotice/ErrorNotice";
import { useElapsedSeconds } from "@/hooks/useElapsedSeconds";
import { useRequest } from "@/hooks/useRequest";
import { api } from "@/lib/api/client";
import type { ConnectionRequest, ConnectionResponse } from "@/lib/api/types";
import { formatCount } from "@/lib/format";
import { ConnectionCard } from "./ConnectionCard";
import styles from "./Connections.module.css";

const newSeed = () => Math.floor(Math.random() * 2 ** 31);

const connectFn = (body: ConnectionRequest, signal: AbortSignal) => api.connections(body, signal);

/**
 * 오늘의 연결 (plan §9). 입력은 비워 두면 가장 최근 아침 글, 적으면 그 문장.
 * "다시 고르기"는 같은 입력으로 지금까지 보여준 문장을 빼고 다시 고른다.
 */
export function ConnectionsWorkspace() {
  const [text, setText] = useState("");
  const [result, setResult] = useState<ConnectionResponse | null>(null);
  const inputId = useId();
  // 이번 입력에 대해 이미 보여준 문장 id. 입력이 바뀌면 비운다.
  const shownRef = useRef<{ text: string; ids: number[] }>({ text: "", ids: [] });
  const request = useRequest(connectFn);
  const loading = request.state.status === "loading";
  const elapsed = useElapsedSeconds(loading);
  const stale = loading || request.state.status === "error";

  async function run(reroll: boolean) {
    const trimmed = text.trim();
    if (!reroll || shownRef.current.text !== trimmed) {
      shownRef.current = { text: trimmed, ids: [] };
    }
    const body: ConnectionRequest = { seed: newSeed() };
    if (trimmed) body.text = trimmed;
    if (shownRef.current.ids.length) body.exclude_chunk_ids = shownRef.current.ids;
    const data = await request.run(body);
    if (!data) return;
    shownRef.current.ids = [...shownRef.current.ids, ...data.shown_chunk_ids];
    setResult(data);
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!loading) void run(false);
  }

  function handleKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.nativeEvent.isComposing) return;
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      if (!loading) void run(false);
    }
  }

  return (
    <div className={styles.workspace}>
      <form className={styles.form} onSubmit={handleSubmit}>
        <label htmlFor={inputId} className="visually-hidden">
          문장이나 주제
        </label>
        <textarea
          id={inputId}
          className={styles.textarea}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="비워 두면 가장 최근 아침 글로 찾습니다. 문장이나 주제를 적어도 됩니다."
          rows={3}
        />
        <div className={styles.actions}>
          <span className={styles.hint}>
            <kbd>⌘</kbd>/<kbd>Ctrl</kbd> + <kbd>Enter</kbd>
          </span>
          {loading && (
            <button type="button" className={styles.secondary} onClick={request.cancel}>
              취소
            </button>
          )}
          {!loading && result && (
            <button type="button" className={styles.secondary} onClick={() => void run(true)}>
              다시 고르기
            </button>
          )}
          <button type="submit" className={styles.primary} disabled={loading}>
            {loading ? "처리 중…" : "연결 찾기"}
          </button>
        </div>
      </form>

      <div className={styles.results} aria-live="polite" aria-busy={loading}>
        {loading && (
          <p className={styles.loading}>과거 문장을 고르고 두 편의 글을 쓰는 중… {elapsed}초</p>
        )}

        {request.state.status === "error" && <ErrorNotice error={request.state.error} />}

        {result && (
          <div data-stale={stale || undefined} className={styles.result}>
            <p className={styles.inputLine}>
              {result.input.kind === "journal"
                ? `${result.input.date ?? "날짜 없음"}의 아침 글`
                : "입력한 글"}
              {" · "}
              {formatCount(result.input.sentences)}문장
              {" · 과거 문장 "}
              {formatCount(result.candidates)}개와 비교
            </p>
            <ConnectionCard
              kind="related"
              todaySentence={result.related.input_sentence}
              past={result.related.chunk}
              generated={result.related.generated}
            />
            <ConnectionCard
              kind="surprise"
              todaySentence={result.surprise.input_sentence}
              past={result.surprise.chunk}
              bridge={result.surprise.bridge}
              scoreToInput={result.surprise.score_to_input}
              generated={result.surprise.generated}
            />
          </div>
        )}
      </div>
    </div>
  );
}
