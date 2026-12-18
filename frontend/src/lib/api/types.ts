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
export type InsightDirection = "link" | "contradiction" | "assumption";

export interface ConnectionRequest {
  /** 연결 / 모순 / 가정 중 하나. 화면은 셋을 각각 요청한다. */
  direction: InsightDirection;
  /** 지금의 고민. 꼭 적어야 한다 (빈 입력은 서버가 422로 거절, 2026-12-18) */
  text: string;
  seed?: number;
  /** 이미 보여준 문장. 다시 고르기에서 제외 */
  exclude_chunk_ids?: number[];
  /** 방향당 답 개수 (1~5). 비우면 서버 기본값 3 */
  count?: number;
  /** false면 문장만 고르고 LLM 생성은 건너뛴다 */
  generate?: boolean;
}

export interface ConnectionPick {
  chunk_id: number;
  date: string | null;
  file_path: string;
  text: string;
  /** 코사인 유사도. 연결의 과거 문장은 다리와, 나머지는 고민과의 값 */
  score: number;
  /** 후보 안에서의 순위. 1 = 가장 가까움 */
  percentile: number;
}

export interface ConnectionEvidence {
  /** journal = 내 과거 문장, general = 모델의 일반 지식(이론·연구). 확인 필요 */
  kind: "journal" | "general";
  chunk: ConnectionPick | null;
  /** 연결에서만: 고민과 과거 문장을 이어 준 다리 문장 */
  bridge: ConnectionPick | null;
  /** 과거 문장과 고민의 유사도 */
  score_to_input: number | null;
  theory: string | null;
}

/** 되풀이되는 생각: 고민과 가까운 과거 문장 중 여러 날에 걸쳐 나온 묶음 (코드가 센 사실) */
export interface ConnectionPattern {
  label: string;
  dates: string[];
  days: number;
  /** 처음과 마지막으로 나온 날 사이에 쓴 아침 글 수 */
  written_days: number;
  longest_gap_days: number;
  /** 마지막으로 나온 뒤 가장 최근 아침 글까지의 날 수 */
  since_last_days: number;
  sentences: { chunk_id: number; date: string | null; text: string; score: number }[];
}

export interface ConnectionAnswer {
  /** 근거와 맞닿은 고민 문장. 일반 지식 근거면 null */
  input_sentence: string | null;
  evidence: ConnectionEvidence | null;
  assumption: string | null;
  reason: string | null;
  question: string | null;
  /** 이 답이 기댄 되풀이되는 생각 */
  pattern: ConnectionPattern | null;
  /** 이 답의 기록 id. 반응은 여기로 보낸다 */
  log_id: number | null;
}

/** 답 하나에 대한 한 번의 탭 반응 (plan §10). 고르지 않으면 중립. 서버의 REACTIONS 와 같은 키 */
export type InsightReaction = "good" | "bad";

export interface ConnectionResponse {
  direction: InsightDirection;
  input: {
    kind: "journal" | "text";
    date: string | null;
    file_path: string | null;
    sentences: number;
  };
  candidates: number;
  seed: number;
  /** 방향당 여러 답. 기본 3개 */
  answers: ConnectionAnswer[];
  /** 모순·가정에서 모델에 보여 준 가까운 문장들 */
  near: ConnectionPick[];
  /** 모델에 도구로 준 되풀이되는 생각 */
  patterns: ConnectionPattern[];
  /** 모델 답을 JSON으로 읽지 못했을 때의 원문 */
  raw: string | null;
  shown_chunk_ids: number[];
}
