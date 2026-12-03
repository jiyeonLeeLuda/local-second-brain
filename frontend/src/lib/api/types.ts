/** FastAPI 백엔드 응답 타입. backend/ 의 Pydantic 스키마와 1:1로 맞춘다. */

export type SourceType = "study" | "journal" | "memo" | "en-docs" | "research";

export interface HealthResponse {
  status: string;
  db: boolean;
  llm_base_url: string;
  embed_base_url: string;
}

export interface StatsResponse {
  entries: number;
  chunks: number;
  by_source: Partial<Record<SourceType, number>> & Record<string, number>;
}

export interface IngestRequest {
  source_type: SourceType;
}

export interface IngestResponse {
  scanned: number;
  added: number;
  updated: number;
  unchanged: number;
  deleted: number;
  chunks_embedded: number;
}

/** 검색으로 찾은 청크 하나. */
export interface SearchHit {
  chunk_id: number;
  text: string;
  heading_path: string;
  file_path: string;
  score: number;
}

export interface SearchResponse {
  results: SearchHit[];
}

export interface AskRequest {
  question: string;
  k?: number;
}

/** 답변에 인용된 출처. 답변 본문의 [n] 표기와 `n`이 대응한다. */
export interface AskSource extends SearchHit {
  n: number;
}

export interface AskResponse {
  answer: string;
  sources: AskSource[];
}

/** 모드 1 "오늘의 연결" (plan §9). */
export interface ConnectionRequest {
  /** 비우면 가장 최근 아침 글을 입력으로 쓴다. */
  text?: string;
  /** YYYY-MM-DD. text가 없을 때 쓸 아침 글의 날짜 */
  date?: string;
  seed?: number;
  /** 이미 보여준 문장. 다시 고르기에서 제외 */
  exclude_chunk_ids?: number[];
  /** false면 문장만 고르고 LLM 생성은 건너뛴다 */
  generate?: boolean;
}

export interface ConnectionPick {
  chunk_id: number;
  date: string | null;
  file_path: string;
  text: string;
  /** 코사인 유사도. 관련 문장은 입력과, 의외 문장은 다리와의 값 */
  score: number;
  /** 후보 안에서의 순위. 1 = 가장 가까움 */
  percentile: number;
}

export interface ConnectionResponse {
  input: {
    kind: "journal" | "text";
    date: string | null;
    file_path: string | null;
    sentences: number;
  };
  candidates: number;
  seed: number;
  related: {
    chunk: ConnectionPick;
    input_sentence: string;
    generated: string | null;
  };
  surprise: {
    chunk: ConnectionPick;
    bridge: ConnectionPick | null;
    input_sentence: string;
    score_to_input: number;
    generated: string | null;
  };
  shown_chunk_ids: number[];
}
