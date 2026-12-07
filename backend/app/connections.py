"""Mode 1 "오늘의 연결" (plan §9, revised 2026-12-07).

Input: what the user typed in the web input box (their current concern) or, when empty,
the latest morning page. Against every past journal sentence we answer in three
directions, each with evidence and a closing question:

- LINK (연결): a past sentence that is potentially connected to the concern but that the
  user would not have thought of. Found with an ABC link: a bridge sentence B that sits
  in the middle of the similarity ranking to the concern A, and a sentence C that is
  close to B but far from A. The model explains why A and C may be connected.
- CONTRADICTION (모순): a past sentence that could be read as contradicting the concern,
  something the user may be missing. Embeddings put "rest more" and "push harder" in the
  same place, so we retrieve the nearest sentences and let the model pick the one that
  points the other way.
- ASSUMPTION (가정): an implicit, possibly wrong assumption hidden in the concern, with
  evidence from a past sentence or, failing that, from general knowledge.

Evidence is required (user's decision 2026-12-07). It is either a past journal sentence
(verified: the model may only pick from the candidates it was given) or a general
theory / known finding (the UI marks that as the model's own knowledge, to be checked).
Every piece ends with one open question: the tool's purpose is to make the user think.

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
class InsightResult:
    direction: Direction
    input_kind: str  # "journal" | "text"
    input_date: dt.date | None
    input_file_path: str | None
    input_sentence_count: int
    candidates: int
    seed: int
    # The concern sentence the evidence was matched against (None for general evidence).
    input_sentence: str | None
    evidence: Evidence | None
    # The sentences offered to the model (contradiction / assumption), for inspection.
    near: list[Pick] = field(default_factory=list)
    assumption: str | None = None
    reason: str | None = None
    question: str | None = None
    # When the model's answer could not be parsed, its text as is.
    raw: str | None = None

    def shown_chunk_ids(self) -> list[int]:
        if self.evidence is None:
            return []
        ids = [p.chunk_id for p in (self.evidence.chunk, self.evidence.bridge) if p]
        return ids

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
            "input_sentence": self.input_sentence,
            "evidence": self.evidence.as_dict() if self.evidence else None,
            "near": [p.as_dict() for p in self.near],
            "assumption": self.assumption,
            "reason": self.reason,
            "question": self.question,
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


def _choose_link(
    session: Session,
    settings: Settings,
    embedder: Embedder,
    pool: list[_Candidate],
    rng: random.Random,
) -> tuple[_Candidate, _Candidate | None, float]:
    """ABC: bridge B from the middle band, C close to B but far from the input.
    Returns (C, B or None, C's similarity to B or to the input when there is no bridge)."""
    penalty = settings.connection_hub_penalty
    lo, hi = settings.connection_bridge_band
    bridges = [c for c in pool if lo <= c.percentile <= hi]
    rng.shuffle(bridges)
    far_ok = {c.chunk_id for c in pool if c.percentile <= settings.connection_far_max_percentile}
    best: tuple[float, _Candidate, _Candidate] | None = None
    for b in bridges[: settings.connection_bridge_tries]:
        sims = _similarities(session, embedder, _stored_vector(b.chunk_id))
        for c in pool:
            if c.chunk_id not in far_ok or c.entry_id == b.entry_id:
                continue
            value = sims.get(c.chunk_id, -1.0) - penalty * c.exposures
            if best is None or value > best[0]:
                best = (value, b, c)
    if best is not None:
        value, bridge, far = best
        return far, bridge, value + penalty * far.exposures

    # Too little data for a bridge: fall back to a random far sentence.
    far_pool = [c for c in pool if c.chunk_id in far_ok] or pool
    far = rng.choice(far_pool)
    return far, None, far.score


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


_JSON_SHAPES = {
    "link": '{"reason": "...", "question": "..."}',
    "contradiction": '{"index": 번호 또는 0, "theory": "...", "reason": "...", "question": "..."}',
    "assumption": (
        '{"assumption": "...", "index": 번호 또는 0, "theory": "...", "reason": "...", '
        '"question": "..."}'
    ),
}

_PICK_RULES = (
    "- index: 위 목록에서 고른 문장 번호. 어느 문장도 맞지 않으면 0.\n"
    "- theory: index가 0일 때만. 근거가 되는 보편적 이론이나 알려진 연구 결과를 한 문장으로 "
    "(이름을 지어내지 말고, 널리 알려진 것만). index가 0이 아니면 빈 문자열.\n"
    "- reason: 이유. 두 문장에서 네 문장. 근거(고른 문장이나 theory)를 직접 가리키며 쓴다. 문장은 "
    "번호가 아니라 날짜로 가리키고, 고른 문장 외의 다른 후보는 끌어오지 않는다.\n"
    "- question: 마지막에 던지는 열린 질문 하나. 예/아니오로 답할 수 없고, 이 사람만 답할 수 있는 것."
)


def build_link_messages(persona: str, concern: str, far: Pick, bridge: Pick | None) -> list[dict]:
    parts = ["[지금의 고민]", concern, ""]
    if bridge:
        parts += [f"[다리가 된 문장 · {_date_label(bridge.date)}]", bridge.text, ""]
    parts += [f"[과거의 문장 · {_date_label(far.date)}]", far.text, ""]
    if bridge:
        parts.append(
            "과거의 문장은 고민과 직접 보면 무관해 보이지만, 다리가 된 문장을 거치면 이어집니다. "
            "이 사람이 생각해 본 적 없을 법한 잠재적 연결점을 찾고, 왜 이어진다고 보는지 "
            "다리를 포함해 이유를 밝혀 주세요."
        )
    else:
        parts.append(
            "과거의 문장은 고민과 멀리 있습니다. 이 사람이 생각해 본 적 없을 법한 잠재적 연결점을 "
            "찾고, 왜 이어진다고 보는지 이유를 밝혀 주세요."
        )
    parts += [
        "",
        "JSON 객체 하나만 출력합니다: " + _JSON_SHAPES["link"],
        "- reason: 연결의 이유. 두 문장에서 네 문장. 과거의 문장을 날짜로 가리키며 쓴다.",
        "- question: 마지막에 던지는 열린 질문 하나. 예/아니오로 답할 수 없고, 이 사람만 답할 수 있는 것.",
    ]
    return [{"role": "system", "content": persona}, {"role": "user", "content": "\n".join(parts)}]


def build_contradiction_messages(persona: str, concern: str, near: list[_Candidate]) -> list[dict]:
    user = (
        "[지금의 고민]\n"
        f"{concern}\n\n"
        "[같은 사람이 다른 날 쓴, 가까운 주제의 문장들]\n"
        f"{_numbered(near)}\n\n"
        "이 고민과 잠재적으로 모순이라 해석할 수도 있는 문장을 하나 고르세요. 이 사람이 놓치고 있을 "
        "법한 부분입니다. 반대 방향을 가리키거나, 고민의 전제와 어긋나거나, 고민이 참이라면 "
        "설명되지 않는 문장이면 됩니다. 억지로 고르지는 마세요. 어느 문장도 그렇지 않으면 0을 적고 "
        "이 고민과 긴장 관계에 있는 보편적 이론이나 알려진 연구 결과를 근거로 삼으세요.\n\n"
        "JSON 객체 하나만 출력합니다: " + _JSON_SHAPES["contradiction"] + "\n" + _PICK_RULES
    )
    return [{"role": "system", "content": persona}, {"role": "user", "content": user}]


def build_assumption_messages(persona: str, concern: str, near: list[_Candidate]) -> list[dict]:
    user = (
        "[지금의 고민]\n"
        f"{concern}\n\n"
        "[같은 사람이 다른 날 쓴, 가까운 주제의 문장들]\n"
        f"{_numbered(near)}\n\n"
        "이 고민에서 겉으로 드러나지 않는, 틀릴 수도 있는 암묵적 가정을 하나 찾으세요. 고민이 "
        "성립하려면 참이어야 하는데 이 사람이 검토하지 않은 것입니다. 그 가정이 흔들리는 근거를 "
        "위 문장들에서 찾고, 없으면 0을 적고 보편적 이론이나 알려진 연구 결과를 근거로 삼으세요.\n\n"
        "JSON 객체 하나만 출력합니다: " + _JSON_SHAPES["assumption"] + "\n"
        "- assumption: 찾은 암묵적 가정을 한 문장으로.\n" + _PICK_RULES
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


def _complete_json(
    chat: ChatModel, messages: list[dict], temperature: float
) -> tuple[dict | None, str]:
    """Ask once; if the answer is not JSON, ask once more with a reminder. Returns (data, raw)."""
    raw = chat.complete(messages, temperature=temperature)
    data = parse_model_json(raw)
    if data is not None:
        return data, raw
    retry = messages + [
        {"role": "assistant", "content": raw},
        {"role": "user", "content": "JSON 객체 하나만, 다른 글 없이 다시 출력해 주세요."},
    ]
    raw2 = chat.complete(retry, temperature=min(temperature, 0.3))
    return parse_model_json(raw2), raw2


def _text(data: dict, key: str) -> str | None:
    value = data.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _index(data: dict, upper: int) -> int:
    """1-based index into the offered list, 0 when the model chose none or answered badly."""
    value = data.get("index", 0)
    try:
        i = int(value)
    except (TypeError, ValueError):
        return 0
    return i if 1 <= i <= upper else 0


# ---------------------------------------------------------------- entry point


def find_connections(
    session: Session,
    settings: Settings,
    embedder: Embedder,
    chat: ChatModel | None,
    *,
    direction: Direction = "link",
    text: str | None = None,
    date: dt.date | None = None,
    seed: int | None = None,
    exclude_chunk_ids: list[int] | None = None,
) -> InsightResult:
    """Answer one direction for the concern. Without `chat`, only the retrieval part runs:
    the link still returns its evidence, the other two return the offered sentences."""
    if direction not in DIRECTIONS:
        raise ValueError(f"unknown direction: {direction}")
    inp = _resolve_input(session, settings, embedder, text=text, date=date)
    cands = _load_candidates(
        session,
        embedder,
        inp.entry.id if inp.entry else None,
        set(exclude_chunk_ids or ()),
    )
    if not cands:
        raise NoJournalError("비교할 다른 날의 아침 글이 없습니다. 하루 이상 더 쌓여야 합니다.")

    seed = random.randrange(1 << 30) if seed is None else seed
    rng = random.Random(seed)
    pool = _scored_pool(session, settings, embedder, inp, cands)
    concern = inp.concern(settings.connection_concern_max_chars)
    persona = load_persona() if chat is not None else ""
    temperature = settings.connection_temperature

    result = InsightResult(
        direction=direction,
        input_kind=inp.kind,
        input_date=inp.entry.date if inp.entry else None,
        input_file_path=f"journal/{inp.entry.file_path}" if inp.entry else None,
        input_sentence_count=len(inp.sentences),
        candidates=len(cands),
        seed=seed,
        input_sentence=None,
        evidence=None,
    )

    if direction == "link":
        far, bridge, score = _choose_link(session, settings, embedder, pool, rng)
        result.input_sentence = inp.sentences[far.input_idx]
        result.evidence = Evidence(
            "journal",
            chunk=far.pick(score=score),
            bridge=bridge.pick() if bridge else None,
            score_to_input=far.score,
        )
        if chat is not None:
            data, raw = _complete_json(
                chat,
                build_link_messages(
                    persona, concern, result.evidence.chunk, result.evidence.bridge
                ),
                temperature,
            )
            _apply(result, data, raw)
    else:
        near = _near(pool, settings)
        result.near = [c.pick() for c in near]
        if chat is not None:
            build = (
                build_contradiction_messages
                if direction == "contradiction"
                else build_assumption_messages
            )
            data, raw = _complete_json(chat, build(persona, concern, near), temperature)
            _apply(result, data, raw)
            if data is not None:
                i = _index(data, len(near))
                if i:
                    chosen = near[i - 1]
                    result.input_sentence = inp.sentences[chosen.input_idx]
                    result.evidence = Evidence(
                        "journal", chunk=chosen.pick(), score_to_input=chosen.score
                    )
                else:
                    theory = _text(data, "theory")
                    result.evidence = Evidence("general", theory=theory) if theory else None
                if direction == "assumption":
                    result.assumption = _text(data, "assumption")

    ev = result.evidence
    session.add(
        InsightLog(
            direction=direction,
            input_kind=inp.kind,
            input_entry_id=inp.entry.id if inp.entry else None,
            evidence_kind=ev.kind if ev else None,
            evidence_chunk_id=ev.chunk.chunk_id if ev and ev.chunk else None,
            bridge_chunk_id=ev.bridge.chunk_id if ev and ev.bridge else None,
            score=ev.score_to_input if ev else None,
            seed=seed,
            generated=chat is not None,
            parsed=result.reason is not None,
        )
    )
    session.commit()
    return result


def _apply(result: InsightResult, data: dict | None, raw: str) -> None:
    if data is None:
        result.raw = raw
        return
    result.reason = _text(data, "reason")
    result.question = _text(data, "question")
    if result.reason is None and result.question is None:
        result.raw = raw


__all__ = [
    "CONNECTION_SOURCES",
    "DIRECTIONS",
    "Direction",
    "Evidence",
    "InsightResult",
    "NoJournalError",
    "Pick",
    "find_connections",
    "parse_model_json",
    "split_sentences",
]
