"""Mode 1 "오늘의 연결" (plan §9, revised 2026-12-07).

Input: what the user typed in the web input box (their current concern) or, when empty,
the latest morning page. Against every past journal sentence we answer in three
directions, each with several answers (default 3), each answer with evidence and a
closing question:

- LINK (연결): past sentences that are potentially connected to the concern but that the
  user would not have thought of. Found with an ABC link: a bridge sentence B that sits
  in the middle of the similarity ranking to the concern A, and a sentence C that is
  close to B but far from A. The model explains why A and C may be connected.
- CONTRADICTION (모순): past sentences that could be read as contradicting the concern,
  something the user may be missing. Embeddings put "rest more" and "push harder" in the
  same place, so we retrieve the nearest sentences and let the model pick the ones that
  point the other way.
- ASSUMPTION (가정): implicit, possibly wrong assumptions hidden in the concern, with
  evidence from a past sentence or, failing that, from general knowledge.

Evidence is required (user's decision 2026-12-07). It is either a past journal sentence
(verified: the model may only pick from the candidates it was given) or a general
theory / known finding (the UI marks that as the model's own knowledge, to be checked).
Every answer ends with one open question: the tool's purpose is to make the user think.

One chat call per direction returns all its answers as a JSON array, so asking for three
answers costs about the same wall time as one.

Scores are handled as percentile ranks within the corpus, not absolute values: the
diary's shared voice moves the whole score distribution (experiments 2026-12-02).

Journal text is only ever returned to the caller (the user's own screen); nothing from
it is logged (plan §12).
"""

import datetime as dt
import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.llm.chat import ChatModel
from app.llm.embeddings import Embedder
from app.models import Chunk, ConnectionLog, Entry, InsightLog
from app.patterns import PATTERN_RULE, Pattern, find_patterns, patterns_block

# Which sources feed this mode is fixed in server code (plan §12).
CONNECTION_SOURCES: tuple[str, ...] = ("journal",)

Direction = Literal["link", "contradiction", "assumption"]
DIRECTIONS: tuple[Direction, ...] = ("link", "contradiction", "assumption")

PERSONA_PATH = Path(__file__).parent / "prompts" / "connection_persona.md"


class NoJournalError(LookupError):
    """No usable journal sentences (nothing indexed, or the requested date is missing)."""


@dataclass
class Pick:
    chunk_id: int
    entry_id: int
    date: dt.date | None
    file_path: str
    text: str
    score: float  # cosine similarity to the input (or to the bridge, for the link's C)
    percentile: float  # rank of `score` among all candidates, 1.0 = highest

    def as_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "date": self.date.isoformat() if self.date else None,
            "file_path": self.file_path,
            "text": self.text,
            "score": round(self.score, 4),
            "percentile": round(self.percentile, 3),
        }


@dataclass
class Evidence:
    kind: Literal["journal", "general"]
    chunk: Pick | None = None  # journal evidence
    bridge: Pick | None = None  # link only: the B sentence
    score_to_input: float | None = None  # journal: similarity of `chunk` to the concern
    theory: str | None = None  # general evidence: a theory or known finding, in the model's words

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "chunk": self.chunk.as_dict() if self.chunk else None,
            "bridge": self.bridge.as_dict() if self.bridge else None,
            "score_to_input": (
                round(self.score_to_input, 4) if self.score_to_input is not None else None
            ),
            "theory": self.theory,
        }


@dataclass
class Answer:
    """One answer within a direction: evidence + reason + question."""

    # The concern sentence the evidence was matched against (None for general evidence).
    input_sentence: str | None = None
    evidence: Evidence | None = None
    assumption: str | None = None
    reason: str | None = None
    question: str | None = None
    # A recurring thought the answer leans on (counted by code, see app/patterns.py).
    pattern: Pattern | None = None
    # insight_log row of this answer; the UI sends reactions to it.
    log_id: int | None = None

    def chunk_ids(self) -> list[int]:
        if self.evidence is None:
            return []
        return [p.chunk_id for p in (self.evidence.chunk, self.evidence.bridge) if p]

    def as_dict(self) -> dict:
        return {
            "input_sentence": self.input_sentence,
            "evidence": self.evidence.as_dict() if self.evidence else None,
            "assumption": self.assumption,
            "reason": self.reason,
            "question": self.question,
            "pattern": self.pattern.as_dict() if self.pattern else None,
            "log_id": self.log_id,
        }


@dataclass
class InsightResult:
    direction: Direction
    input_kind: str  # "journal" | "text"
    input_date: dt.date | None
    input_file_path: str | None
    input_sentence_count: int
    candidates: int
    seed: int
    answers: list[Answer] = field(default_factory=list)
    # The sentences offered to the model (contradiction / assumption), for inspection.
    near: list[Pick] = field(default_factory=list)
    # Recurring thoughts offered to the model as a tool (all directions).
    patterns: list[Pattern] = field(default_factory=list)
    # When the model's answer could not be parsed, its text as is.
    raw: str | None = None

    def shown_chunk_ids(self) -> list[int]:
        seen: list[int] = []
        for a in self.answers:
            for cid in a.chunk_ids():
                if cid not in seen:
                    seen.append(cid)
        return seen

    def as_dict(self) -> dict:
        return {
            "direction": self.direction,
            "input": {
                "kind": self.input_kind,
                "date": self.input_date.isoformat() if self.input_date else None,
                "file_path": self.input_file_path,
                "sentences": self.input_sentence_count,
            },
            "candidates": self.candidates,
            "seed": self.seed,
            "answers": [a.as_dict() for a in self.answers],
            "near": [p.as_dict() for p in self.near],
            "patterns": [p.as_dict() for p in self.patterns],
            "raw": self.raw,
            "shown_chunk_ids": self.shown_chunk_ids(),
        }


# ---------------------------------------------------------------- input


@dataclass
class _Input:
    kind: str
    entry: Entry | None
    sentences: list[str]
    # Either stored chunk ids (journal entry) or fresh vectors (typed text); one per sentence.
    chunk_ids: list[int] | None = None
    vectors: list[list[float]] | None = None

    def concern(self, max_chars: int) -> str:
        """The concern as one text, cut at a sentence boundary."""
        out: list[str] = []
        total = 0
        for s in self.sentences:
            if out and total + len(s) + 1 > max_chars:
                break
            out.append(s)
            total += len(s) + 1
        return " ".join(out)


_SENTENCE_END = re.compile(r"(?<=[.!?。…])\s+|\n+")


def split_sentences(text: str, min_chars: int) -> list[str]:
    parts = [p.strip() for p in _SENTENCE_END.split(text)]
    return [p for p in parts if len(p) >= min_chars]


def _journal_entries(session: Session, embedder: Embedder):
    return (
        select(Entry)
        .join(Chunk, Chunk.entry_id == Entry.id)
        .where(
            Entry.source_type.in_(CONNECTION_SOURCES),
            Chunk.excluded.is_(False),
            Chunk.embed_model == embedder.model_name,
        )
        .distinct()
    )


def _resolve_input(
    session: Session,
    settings: Settings,
    embedder: Embedder,
    *,
    text: str | None,
    date: dt.date | None,
) -> _Input:
    if text and text.strip():
        sentences = split_sentences(text, settings.journal_min_sentence_chars) or [text.strip()]
        sentences = _sample(sentences, settings.connection_max_input_sentences)
        return _Input("text", None, sentences, vectors=embedder.embed(sentences))

    stmt = _journal_entries(session, embedder)
    if date is not None:
        entry = session.scalars(stmt.where(Entry.date == date)).first()
        if entry is None:
            raise NoJournalError(f"{date.isoformat()}의 아침 글이 인덱싱되어 있지 않습니다.")
    else:
        entry = session.scalars(
            stmt.order_by(Entry.date.desc().nulls_last(), Entry.id.desc())
        ).first()
        if entry is None:
            raise NoJournalError("인덱싱된 아침 글이 없습니다. journal 소스를 먼저 가져오세요.")

    chunks = [c for c in entry.chunks if not c.excluded and c.embed_model == embedder.model_name]
    chunks = _sample(chunks, settings.connection_max_input_sentences)
    return _Input("journal", entry, [c.text for c in chunks], chunk_ids=[c.id for c in chunks])


def _sample(items: list, limit: int) -> list:
    """Evenly spaced subset so a very long entry doesn't cost one query per sentence."""
    if len(items) <= limit:
        return items
    step = len(items) / limit
    return [items[int(i * step)] for i in range(limit)]


# ---------------------------------------------------------------- candidates


@dataclass
class _Candidate:
    chunk_id: int
    entry_id: int
    date: dt.date | None
    file_path: str
    text: str
    score: float = -1.0  # best similarity to any input sentence
    input_idx: int = 0  # which input sentence gave that score
    percentile: float = 0.0
    exposures: int = 0

    def pick(self, score: float | None = None, percentile: float | None = None) -> Pick:
        return Pick(
            chunk_id=self.chunk_id,
            entry_id=self.entry_id,
            date=self.date,
            file_path=self.file_path,
            text=self.text,
            score=self.score if score is None else score,
            percentile=self.percentile if percentile is None else percentile,
        )


def _load_candidates(
    session: Session, embedder: Embedder, exclude_entry_id: int | None, exclude_chunk_ids: set[int]
) -> dict[int, _Candidate]:
    stmt = (
        select(Chunk.id, Chunk.entry_id, Entry.date, Entry.file_path, Chunk.text)
        .join(Entry, Chunk.entry_id == Entry.id)
        .where(
            Entry.source_type.in_(CONNECTION_SOURCES),
            Chunk.excluded.is_(False),
            Chunk.is_filler.is_(False),
            Chunk.embed_model == embedder.model_name,
        )
    )
    if exclude_entry_id is not None:
        stmt = stmt.where(Chunk.entry_id != exclude_entry_id)
    out = {}
    for chunk_id, entry_id, date, file_path, text in session.execute(stmt):
        if chunk_id in exclude_chunk_ids:
            continue
        out[chunk_id] = _Candidate(chunk_id, entry_id, date, f"journal/{file_path}", text)
    return out


def _similarities(session: Session, embedder: Embedder, vector_expr) -> dict[int, float]:
    """Cosine similarity of every journal chunk to `vector_expr` (a list or a scalar subquery)."""
    stmt = (
        select(Chunk.id, (1 - Chunk.embedding.cosine_distance(vector_expr)).label("sim"))
        .join(Entry, Chunk.entry_id == Entry.id)
        .where(
            Entry.source_type.in_(CONNECTION_SOURCES),
            Chunk.excluded.is_(False),
            Chunk.embed_model == embedder.model_name,
        )
    )
    return {cid: float(sim) for cid, sim in session.execute(stmt)}


def _stored_vector(chunk_id: int):
    return select(Chunk.embedding).where(Chunk.id == chunk_id).scalar_subquery()


def _exposures(session: Session) -> dict[int, int]:
    """How often each chunk was already shown as evidence (hub penalty, §9-2).
    Counts the current insight_log and the pre-2026-12-07 connection_log."""
    counts: dict[int, int] = {}
    cols = (
        InsightLog.evidence_chunk_id,
        ConnectionLog.related_chunk_id,
        ConnectionLog.surprise_chunk_id,
    )
    for col in cols:
        for cid, n in session.execute(
            select(col, func.count()).where(col.is_not(None)).group_by(col)
        ):
            counts[cid] = counts.get(cid, 0) + n
    return counts


def _rank_percentiles(cands: list[_Candidate]) -> None:
    ordered = sorted(cands, key=lambda c: c.score)
    n = len(ordered)
    for i, c in enumerate(ordered):
        c.percentile = 1.0 if n == 1 else i / (n - 1)


def _scored_pool(
    session: Session, settings: Settings, embedder: Embedder, inp: _Input, cands: dict
) -> list[_Candidate]:
    """Score every candidate against every input sentence, drop near-duplicates, rank."""
    for idx in range(len(inp.sentences)):
        expr = _stored_vector(inp.chunk_ids[idx]) if inp.chunk_ids else inp.vectors[idx]
        for cid, sim in _similarities(session, embedder, expr).items():
            c = cands.get(cid)
            if c is not None and sim > c.score:
                c.score, c.input_idx = sim, idx

    # Near-identical sentences (recurring opening lines etc.) are not connections.
    pool = [c for c in cands.values() if c.score < settings.connection_dedup_score]
    if not pool:
        raise NoJournalError("비교할 과거 문장이 없습니다. 아침 글이 더 쌓여야 합니다.")
    _rank_percentiles(pool)
    exposures = _exposures(session)
    for c in pool:
        c.exposures = exposures.get(c.chunk_id, 0)
    return pool


def _adjusted(c: _Candidate, settings: Settings) -> float:
    return c.score - settings.connection_hub_penalty * c.exposures


# ---------------------------------------------------------------- selection


@dataclass
class _Link:
    far: _Candidate
    bridge: _Candidate | None
    score: float  # far's similarity to the bridge, or to the input when there is no bridge


def _choose_links(
    session: Session,
    settings: Settings,
    embedder: Embedder,
    pool: list[_Candidate],
    rng: random.Random,
    count: int,
) -> list[_Link]:
    """ABC: bridges B from the middle band, C close to B but far from the input.
    Up to `count` links with distinct C, preferring C from different days."""
    penalty = settings.connection_hub_penalty
    lo, hi = settings.connection_bridge_band
    bridges = [c for c in pool if lo <= c.percentile <= hi]
    rng.shuffle(bridges)
    far_ok = {c.chunk_id for c in pool if c.percentile <= settings.connection_far_max_percentile}
    triples: list[tuple[float, _Candidate, _Candidate]] = []
    for b in bridges[: settings.connection_bridge_tries]:
        sims = _similarities(session, embedder, _stored_vector(b.chunk_id))
        for c in pool:
            if c.chunk_id not in far_ok or c.entry_id == b.entry_id:
                continue
            triples.append((sims.get(c.chunk_id, -1.0) - penalty * c.exposures, b, c))
    triples.sort(key=lambda t: t[0], reverse=True)

    links: list[_Link] = []
    used_chunks: set[int] = set()
    used_entries: set[int] = set()
    for strict in (True, False):  # first pass: one C per day; second pass: any unused C
        for value, b, c in triples:
            if len(links) >= count:
                break
            if c.chunk_id in used_chunks or (strict and c.entry_id in used_entries):
                continue
            links.append(_Link(c, b, value + penalty * c.exposures))
            used_chunks.add(c.chunk_id)
            used_entries.add(c.entry_id)

    # Too little data for bridges: fill up with random far sentences.
    if len(links) < count:
        far_pool = [c for c in pool if c.chunk_id in far_ok and c.chunk_id not in used_chunks]
        far_pool = far_pool or [c for c in pool if c.chunk_id not in used_chunks]
        rng.shuffle(far_pool)
        for c in far_pool[: count - len(links)]:
            links.append(_Link(c, None, c.score))
    return links


def _near(pool: list[_Candidate], settings: Settings) -> list[_Candidate]:
    """The nearest sentences to the concern, a few per day at most, hubs pushed down."""
    out: list[_Candidate] = []
    per_entry: dict[int, int] = {}
    for c in sorted(pool, key=lambda c: _adjusted(c, settings), reverse=True):
        if per_entry.get(c.entry_id, 0) >= settings.connection_near_per_entry:
            continue
        out.append(c)
        per_entry[c.entry_id] = per_entry.get(c.entry_id, 0) + 1
        if len(out) >= settings.connection_near_k:
            break
    return out


# ---------------------------------------------------------------- generation


def load_persona() -> str:
    return PERSONA_PATH.read_text(encoding="utf-8").strip()


def _date_label(d: dt.date | None) -> str:
    return d.isoformat() if d else "날짜 없음"


def _numbered(cands: list[_Candidate]) -> str:
    return "\n".join(f"{i}. [{_date_label(c.date)}] {c.text}" for i, c in enumerate(cands, 1))


_ANSWER_RULES = (
    "- question: 이 사람에게 던지는 열린 질문 하나. 화면에서 가장 먼저, 크게 보인다. 예/아니오로 "
    "답할 수 없고, 이 사람만 답할 수 있는 것. 한 문장.\n"
    "- reason: 이 질문이 나온 배경. 질문을 읽은 사람이 왜 이런 질문을 받았는지 바로 알 수 있게, "
    "쉬운 말로 두 문장에서 세 문장. 근거는 날짜로 가리키고, 그 답의 근거가 아닌 다른 문장은 "
    "끌어오지 않는다. 근거 문장 원문은 화면 각주에 따로 나오므로 길게 옮기지 않는다.\n"
    "- 값 안에서는 큰따옴표와 작은따옴표를 쓰지 않는다 (JSON이 깨진다)."
)

_PICK_RULES = (
    "- index: 위 목록에서 고른 문장의 번호. 목록에 적힌 번호 그대로 (1부터 시작). 답마다 다른 문장을 "
    "고른다. 맞는 문장이 없으면 0.\n"
    "- date: 고른 문장 앞의 [날짜] 그대로. index가 0이면 빈 문자열.\n"
    "- quote: 고른 문장의 첫 부분을 열 글자 이상 토씨 하나 바꾸지 않고 그대로. index가 0이면 빈 문자열.\n"
    "- theory: index가 0일 때만. 근거가 되는 보편적 이론이나 알려진 연구 결과를 한 문장으로 "
    "(이름을 지어내지 말고, 널리 알려진 것만). index가 0이 아니면 빈 문자열.\n" + _ANSWER_RULES
)


def build_link_messages(
    persona: str, concern: str, links: list[_Link], patterns: list[Pattern] | None = None
) -> list[dict]:
    parts = ["[지금의 고민]", concern, ""]
    block = patterns_block(patterns or [])
    if block:
        parts.append(block.rstrip("\n"))
        parts.append("")
    for i, link in enumerate(links, 1):
        parts.append(f"[쌍 {i}]")
        if link.bridge:
            parts.append(f"다리가 된 문장 · {_date_label(link.bridge.date)}: {link.bridge.text}")
        parts.append(f"과거의 문장 · {_date_label(link.far.date)}: {link.far.text}")
        parts.append("")
    parts += [
        "각 쌍의 과거의 문장은 고민과 직접 보면 무관해 보입니다. 다리가 된 문장이 있으면 그것을 "
        "거쳐 이어집니다. 쌍마다 이 사람이 생각해 본 적 없을 법한 잠재적 연결점을 찾고, 왜 "
        "이어진다고 보는지 (다리가 있으면 다리를 포함해) 이유를 밝혀 주세요. 쌍의 수만큼 답합니다.",
        "",
        'JSON 객체 하나만 출력합니다: {"answers": [{"pair": 1, "date": "YYYY-MM-DD", "pattern": "", '
        '"reason": "...", "question": "..."}, ...]}',
        "- pair: 쌍 번호, 목록에 적힌 그대로 (1부터 시작).",
        "- date: 그 쌍의 과거의 문장 앞에 적힌 날짜 그대로.",
        _ANSWER_RULES,
    ]
    if block:
        parts.append(PATTERN_RULE)
    return [{"role": "system", "content": persona}, {"role": "user", "content": "\n".join(parts)}]


def build_contradiction_messages(
    persona: str,
    concern: str,
    near: list[_Candidate],
    count: int,
    patterns: list[Pattern] | None = None,
) -> list[dict]:
    block = patterns_block(patterns or [])
    user = (
        "[지금의 고민]\n"
        f"{concern}\n\n"
        f"{block}"
        "[같은 사람이 다른 날 쓴, 가까운 주제의 문장들]\n"
        f"{_numbered(near)}\n\n"
        f"이 고민과 잠재적으로 모순이라 해석할 수도 있는 문장을 최대 {count}개 고르세요. 이 사람이 "
        "놓치고 있을 법한 부분입니다. 반대 방향을 가리키거나, 고민의 전제와 어긋나거나, 고민이 "
        "참이라면 설명되지 않는 문장이면 됩니다. 억지로 채우지는 마세요. 서로 다른 각도의 답이 좋습니다. "
        "맞는 문장이 모자라면 index 0에 보편적 이론이나 알려진 연구 결과를 근거로 한 답을 넣어도 됩니다.\n\n"
        'JSON 객체 하나만 출력합니다: {"answers": [{"index": 번호 또는 0, "date": "YYYY-MM-DD", '
        '"quote": "고른 문장 앞부분", "pattern": "", "theory": "...", "reason": "...", '
        '"question": "..."}, ...]}\n' + _PICK_RULES + (("\n" + PATTERN_RULE) if block else "")
    )
    return [{"role": "system", "content": persona}, {"role": "user", "content": user}]


def build_assumption_messages(
    persona: str,
    concern: str,
    near: list[_Candidate],
    count: int,
    patterns: list[Pattern] | None = None,
) -> list[dict]:
    block = patterns_block(patterns or [])
    user = (
        "[지금의 고민]\n"
        f"{concern}\n\n"
        f"{block}"
        "[같은 사람이 다른 날 쓴, 가까운 주제의 문장들]\n"
        f"{_numbered(near)}\n\n"
        f"이 고민에서 겉으로 드러나지 않는, 틀릴 수도 있는 암묵적 가정을 최대 {count}개 찾으세요. "
        "고민이 성립하려면 참이어야 하는데 이 사람이 검토하지 않은 것입니다. 서로 다른 가정이어야 "
        "합니다. 가정마다 그것이 흔들리는 근거를 위 문장들에서 찾고, 없으면 0을 적고 보편적 이론이나 "
        "알려진 연구 결과를 근거로 삼으세요.\n\n"
        'JSON 객체 하나만 출력합니다: {"answers": [{"assumption": "...", "index": 번호 또는 0, '
        '"date": "YYYY-MM-DD", "quote": "고른 문장 앞부분", "pattern": "", "theory": "...", '
        '"reason": "...", "question": "..."}, ...]}\n'
        "- assumption: 찾은 암묵적 가정을 한 문장으로.\n"
        + _PICK_RULES
        + (("\n" + PATTERN_RULE) if block else "")
    )
    return [{"role": "system", "content": persona}, {"role": "user", "content": user}]


_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$", re.MULTILINE)


def parse_model_json(text: str) -> dict | None:
    """The first {...} object in the model's answer, or None."""
    cleaned = _FENCE.sub("", text.strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(cleaned[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def salvage_answers(text: str) -> list[dict]:
    """When the whole answer is not valid JSON (cut off mid-string, a stray quote in one
    value), keep every complete `{...}` object inside the "answers" array that parses on
    its own. A 9B model breaks one answer in three more often than all of them.

    Two scans: one that respects strings (braces inside a value don't count) and one
    that ignores them (a broken quote in one object must not swallow the next). An
    object counts if either scan finds a parseable one at that position."""
    cleaned = _FENCE.sub("", text.strip())
    key = cleaned.find('"answers"')
    start = cleaned.find("[", key) if key >= 0 else -1
    if start < 0:
        return []
    found: dict[int, dict] = {}
    for track_strings in (True, False):
        depth, in_str, escape, obj_start = 0, False, False, -1
        for i in range(start + 1, len(cleaned)):
            ch = cleaned[i]
            if track_strings and in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if track_strings and ch == '"':
                in_str = True
            elif ch == "{":
                if depth == 0:
                    obj_start = i
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0 and obj_start >= 0:
                    try:
                        item = json.loads(cleaned[obj_start : i + 1])
                        if isinstance(item, dict):
                            found.setdefault(obj_start, item)
                    except ValueError:
                        pass
                    obj_start = -1
                elif depth < 0:
                    break
            elif ch == "]" and depth == 0:
                break
    return [found[k] for k in sorted(found)]


def _complete_json(
    chat: ChatModel, messages: list[dict], temperature: float
) -> tuple[list[dict] | None, str]:
    """Ask once; if the answer is not JSON (and nothing can be salvaged), ask once more
    with a reminder. Returns (the "answers" list, raw text)."""
    raw = chat.complete(messages, temperature=temperature)
    answers = _answers_of(parse_model_json(raw)) or salvage_answers(raw) or None
    if answers is not None:
        return answers, raw
    retry = messages + [
        {"role": "assistant", "content": raw},
        {"role": "user", "content": "JSON 객체 하나만, 다른 글 없이 다시 출력해 주세요."},
    ]
    raw2 = chat.complete(retry, temperature=min(temperature, 0.3))
    return _answers_of(parse_model_json(raw2)) or salvage_answers(raw2) or None, raw2


def _answers_of(data: dict | None) -> list[dict] | None:
    if data is None:
        return None
    answers = data.get("answers")
    if isinstance(answers, list):
        return [a for a in answers if isinstance(a, dict)]
    # A single-answer object is accepted too.
    return [data] if ("reason" in data or "question" in data) else None


def _text(data: dict, key: str) -> str | None:
    value = data.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _int(data: dict, key: str, upper: int) -> int:
    """1-based index into an offered list, 0 when the model chose none or answered badly."""
    try:
        i = int(data.get(key, 0))
    except (TypeError, ValueError):
        return 0
    return i if 1 <= i <= upper else 0


_WS = re.compile(r"\s+")


def _norm(text: str) -> str:
    return _WS.sub("", text).strip("\"'‘’“”.…")


def resolve_pick(item: dict, offered: list[_Candidate]) -> _Candidate | None | int:
    """Which offered sentence the model meant. Returns the candidate, 0 when it chose none
    (index 0), or None when its answer cannot be trusted.

    Small models miscount list numbers (0-based, off by one), so the quote wins over the
    date, and the date over the index. A quote that matches nothing offered (for example
    a sentence from the concern itself) makes the pick untrusted."""
    quote = _norm(_text(item, "quote") or "")
    if len(quote) >= 6:
        hits = [c for c in offered if quote in _norm(c.text) or _norm(c.text) in quote]
        if len(hits) == 1:
            return hits[0]
        if not hits:
            return None
        offered = hits  # several share the quoted opening: let date / index decide
    date = _text(item, "date") or ""
    by_date = [c for c in offered if c.date and c.date.isoformat() == date]
    if len(by_date) == 1:
        return by_date[0]
    i = _int(item, "index", len(offered))
    if by_date and i and offered[i - 1] in by_date:
        return offered[i - 1]
    if by_date:
        return by_date[0]
    if i:
        return offered[i - 1]
    if quote or date:
        return None  # it named something, but nothing we offered
    return 0


def _pattern_of(item: dict, patterns: list[Pattern]) -> Pattern | None:
    label = (_text(item, "pattern") or "").strip().upper()[:1]
    return next((p for p in patterns if p.label == label), None) if label else None


_DATE_MENTION = re.compile(
    r"(\d{4})\s*[-.년]\s*(\d{1,2})\s*[-.월]\s*(\d{1,2})(?:\s*일)?|(\d{1,2})\s*월\s*(\d{1,2})\s*일"
)


def fix_reason_dates(reason: str | None, evidence_date: dt.date | None) -> str | None:
    """Small models copy the wrong date label into the reason (off by one in their own
    list) while the quoted sentence is right. When the reason mentions exactly one
    distinct date and it is not the evidence's, write the evidence's date instead."""
    if not reason or evidence_date is None:
        return reason
    found: set[tuple[int, int]] = set()
    for m in _DATE_MENTION.finditer(reason):
        if m.group(1):
            found.add((int(m.group(2)), int(m.group(3))))
        else:
            found.add((int(m.group(4)), int(m.group(5))))
    if len(found) != 1:
        return reason
    (month, day) = next(iter(found))
    if (month, day) == (evidence_date.month, evidence_date.day):
        return reason
    return _DATE_MENTION.sub(evidence_date.isoformat(), reason)


# ---------------------------------------------------------------- entry point


def find_connections(
    session: Session,
    settings: Settings,
    embedder: Embedder,
    chat: ChatModel | None,
    *,
    direction: Direction = "link",
    count: int | None = None,
    text: str | None = None,
    date: dt.date | None = None,
    seed: int | None = None,
    exclude_chunk_ids: list[int] | None = None,
) -> InsightResult:
    """Answer one direction for the concern with up to `count` answers. Without `chat`,
    only the retrieval part runs: the link still returns its evidence, the other two
    return the offered sentences."""
    if direction not in DIRECTIONS:
        raise ValueError(f"unknown direction: {direction}")
    count = settings.connection_answers if count is None else max(1, count)
    inp = _resolve_input(session, settings, embedder, text=text, date=date)
    # Load without exclusions: recurring thoughts are counted over everything, so 더 뽑기
    # (which excludes what was shown) does not erode them. Exclusions apply to picks only.
    cands = _load_candidates(session, embedder, inp.entry.id if inp.entry else None, set())
    if not cands:
        raise NoJournalError("비교할 다른 날의 아침 글이 없습니다. 하루 이상 더 쌓여야 합니다.")

    seed = random.randrange(1 << 30) if seed is None else seed
    rng = random.Random(seed)
    pool_all = _scored_pool(session, settings, embedder, inp, cands)
    patterns = find_patterns(session, settings, pool_all)
    excluded = set(exclude_chunk_ids or ())
    pool = [c for c in pool_all if c.chunk_id not in excluded]
    if not pool:
        raise NoJournalError("보여 줄 수 있는 과거 문장을 모두 보여 드렸습니다.")
    concern = inp.concern(settings.connection_concern_max_chars)
    persona = load_persona() if chat is not None else ""
    temperature = settings.connection_temperature

    result = InsightResult(
        direction=direction,
        input_kind=inp.kind,
        input_date=inp.entry.date if inp.entry else None,
        input_file_path=f"journal/{inp.entry.file_path}" if inp.entry else None,
        input_sentence_count=len(inp.sentences),
        candidates=len([c for c in cands.values() if c.chunk_id not in excluded]),
        seed=seed,
        patterns=patterns,
    )

    if direction == "link":
        links = _choose_links(session, settings, embedder, pool, rng, count)
        for link in links:
            result.answers.append(
                Answer(
                    input_sentence=inp.sentences[link.far.input_idx],
                    evidence=Evidence(
                        "journal",
                        chunk=link.far.pick(score=link.score),
                        bridge=link.bridge.pick() if link.bridge else None,
                        score_to_input=link.far.score,
                    ),
                )
            )
        if chat is not None and links:
            data, raw = _complete_json(
                chat, build_link_messages(persona, concern, links, patterns), temperature
            )
            if data is None:
                result.raw = raw
            else:
                # Match by the far sentence's date, then the "pair" number, then position.
                for pos, item in enumerate(data):
                    date = _text(item, "date") or ""
                    by_date = [
                        k + 1
                        for k, link in enumerate(links)
                        if link.far.date and link.far.date.isoformat() == date
                    ]
                    i = by_date[0] if len(by_date) == 1 else 0
                    i = i or _int(item, "pair", len(links)) or (pos + 1 if pos < len(links) else 0)
                    if i and result.answers[i - 1].reason is None:
                        target = result.answers[i - 1]
                        target.reason = _text(item, "reason")
                        target.question = _text(item, "question")
                        target.pattern = _pattern_of(item, patterns)
    else:
        near = _near(pool, settings)
        result.near = [c.pick() for c in near]
        if chat is not None and near:
            build = (
                build_contradiction_messages
                if direction == "contradiction"
                else build_assumption_messages
            )
            data, raw = _complete_json(
                chat, build(persona, concern, near, count, patterns), temperature
            )
            if data is None:
                result.raw = raw
            else:
                used: set[int] = set()  # chunk ids already used as evidence
                for item in data:
                    if len(result.answers) >= count:
                        break
                    answer = Answer(reason=_text(item, "reason"), question=_text(item, "question"))
                    if direction == "assumption":
                        answer.assumption = _text(item, "assumption")
                    answer.pattern = _pattern_of(item, patterns)
                    chosen = resolve_pick(item, near)
                    if chosen is None:
                        continue  # points at nothing we offered: not trusted
                    if chosen == 0:
                        theory = _text(item, "theory")
                        if theory is None and answer.pattern is None:
                            continue
                        if theory is not None:
                            answer.evidence = Evidence("general", theory=theory)
                    else:
                        if chosen.chunk_id in used:
                            continue  # the same sentence twice: drop the duplicate
                        used.add(chosen.chunk_id)
                        answer.input_sentence = inp.sentences[chosen.input_idx]
                        answer.evidence = Evidence(
                            "journal", chunk=chosen.pick(), score_to_input=chosen.score
                        )
                    if answer.reason is None and answer.question is None:
                        continue
                    if answer.evidence and answer.evidence.chunk and answer.pattern is None:
                        # With a pattern the reason legitimately cites other dates.
                        answer.reason = fix_reason_dates(answer.reason, answer.evidence.chunk.date)
                    result.answers.append(answer)
                if not result.answers:
                    result.raw = raw

    _log(session, result, inp, chat is not None)
    return result


def _log(session: Session, result: InsightResult, inp: _Input, generated: bool) -> None:
    """One insight_log row per answer (ids and scores only); one empty row when none."""
    rows = result.answers or [Answer()]
    logs = []
    for a in rows:
        ev = a.evidence
        log = InsightLog(
            direction=result.direction,
            input_kind=inp.kind,
            input_entry_id=inp.entry.id if inp.entry else None,
            evidence_kind=ev.kind if ev else None,
            evidence_chunk_id=ev.chunk.chunk_id if ev and ev.chunk else None,
            bridge_chunk_id=ev.bridge.chunk_id if ev and ev.bridge else None,
            score=ev.score_to_input if ev else None,
            seed=result.seed,
            generated=generated,
            parsed=a.reason is not None,
        )
        session.add(log)
        logs.append(log)
    session.commit()
    for a, log in zip(rows, logs, strict=True):
        a.log_id = log.id


# One-tap reaction to an answer (plan §10). No reaction = neutral. Stored as the key.
# 2026-12-18: the plan's five choices were too much to think about; the user chose 좋아 / 별로.
REACTIONS: dict[str, str] = {
    "good": "좋아",
    "bad": "별로",
}


def set_reaction(session: Session, log_id: int, reaction: str | None) -> InsightLog | None:
    """Record (or clear, with None) the reaction to one answer. None if there is no such row."""
    if reaction is not None and reaction not in REACTIONS:
        raise ValueError(f"unknown reaction: {reaction}")
    log = session.get(InsightLog, log_id)
    if log is None:
        return None
    log.reaction = reaction
    log.reacted_at = dt.datetime.now(dt.UTC) if reaction else None
    session.commit()
    return log


__all__ = [
    "CONNECTION_SOURCES",
    "DIRECTIONS",
    "Answer",
    "Direction",
    "Evidence",
    "InsightResult",
    "NoJournalError",
    "Pick",
    "REACTIONS",
    "find_connections",
    "fix_reason_dates",
    "parse_model_json",
    "resolve_pick",
    "salvage_answers",
    "set_reaction",
    "split_sentences",
]
