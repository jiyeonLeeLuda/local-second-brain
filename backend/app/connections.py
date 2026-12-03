"""Mode 1 "오늘의 연결" (plan §9, revised 2026-12-03).

Input: today's morning page (or a sentence the user typed). From every past journal
sentence we pick

- a RELATED sentence: the nearest one by cosine similarity (plan §9-2 condition A), and
- a SURPRISE sentence via an ABC link: a bridge sentence B that sits in the middle of
  the similarity ranking to the input A, and a sentence C that is close to B but far
  from A. A and C look unrelated side by side; B explains why they were linked.

Then the local chat model writes a short piece for each pair in a counsellor-artist
voice (prompts/connection_persona.md). Scores are handled as percentile ranks within
the corpus, not absolute values: the diary's shared voice moves the whole score
distribution (experiments 2026-12-02).

Journal text is only ever returned to the caller (the user's own screen); nothing from
it is logged (plan §12).
"""

import datetime as dt
import random
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.llm.chat import ChatModel
from app.llm.embeddings import Embedder
from app.models import Chunk, ConnectionLog, Entry

# Which sources feed this mode is fixed in server code (plan §12).
CONNECTION_SOURCES: tuple[str, ...] = ("journal",)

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
    score: float  # cosine similarity to the input (or to the bridge, for the surprise)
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
class ConnectionResult:
    input_kind: str  # "journal" | "text"
    input_date: dt.date | None
    input_file_path: str | None
    input_sentence_count: int
    candidates: int
    seed: int
    related: Pick
    related_input_sentence: str
    related_generated: str | None
    surprise: Pick
    surprise_input_sentence: str
    surprise_score_to_input: float
    bridge: Pick | None
    surprise_generated: str | None

    def shown_chunk_ids(self) -> list[int]:
        ids = [self.related.chunk_id, self.surprise.chunk_id]
        if self.bridge:
            ids.append(self.bridge.chunk_id)
        return ids

    def as_dict(self) -> dict:
        return {
            "input": {
                "kind": self.input_kind,
                "date": self.input_date.isoformat() if self.input_date else None,
                "file_path": self.input_file_path,
                "sentences": self.input_sentence_count,
            },
            "candidates": self.candidates,
            "seed": self.seed,
            "related": {
                "chunk": self.related.as_dict(),
                "input_sentence": self.related_input_sentence,
                "generated": self.related_generated,
            },
            "surprise": {
                "chunk": self.surprise.as_dict(),
                "bridge": self.bridge.as_dict() if self.bridge else None,
                "input_sentence": self.surprise_input_sentence,
                "score_to_input": round(self.surprise_score_to_input, 4),
                "generated": self.surprise_generated,
            },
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
    """How often each chunk was already shown as related or surprise (hub penalty, §9-2)."""
    counts: dict[int, int] = {}
    for col in (ConnectionLog.related_chunk_id, ConnectionLog.surprise_chunk_id):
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


# ---------------------------------------------------------------- selection


def _choose(
    session: Session,
    settings: Settings,
    embedder: Embedder,
    inp: _Input,
    cands: dict[int, _Candidate],
    rng: random.Random,
) -> tuple[_Candidate, _Candidate, _Candidate | None, float]:
    """Return (related, surprise, bridge or None, surprise's similarity to the input)."""
    # Score every candidate against every input sentence; keep the best match.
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
    penalty = settings.connection_hub_penalty

    related = max(pool, key=lambda c: c.score - penalty * c.exposures)

    # ABC: bridge B from the middle band, C close to B but far from the input.
    lo, hi = settings.connection_bridge_band
    bridges = [c for c in pool if lo <= c.percentile <= hi and c is not related]
    rng.shuffle(bridges)
    far_ok = {c.chunk_id for c in pool if c.percentile <= settings.connection_far_max_percentile}
    best: tuple[float, _Candidate, _Candidate] | None = None
    for b in bridges[: settings.connection_bridge_tries]:
        sims = _similarities(session, embedder, _stored_vector(b.chunk_id))
        for c in pool:
            if c.chunk_id not in far_ok or c.entry_id == b.entry_id or c is related:
                continue
            value = sims.get(c.chunk_id, -1.0) - penalty * c.exposures
            if best is None or value > best[0]:
                best = (value, b, c)
    if best is not None:
        _, bridge, surprise = best
        surprise_to_bridge = best[0] + penalty * surprise.exposures
        return related, surprise, bridge, surprise_to_bridge

    # Too little data for a bridge: fall back to a random far sentence (condition C).
    far = [c for c in pool if c.chunk_id in far_ok and c is not related] or [
        c for c in pool if c is not related
    ]
    if not far:
        raise NoJournalError("과거 문장이 하나뿐이라 의외의 연결을 고를 수 없습니다.")
    surprise = rng.choice(far)
    return related, surprise, None, surprise.score


# ---------------------------------------------------------------- generation


def load_persona() -> str:
    return PERSONA_PATH.read_text(encoding="utf-8").strip()


def _date_label(d: dt.date | None) -> str:
    return d.isoformat() if d else "날짜 없음"


def build_related_messages(persona: str, today: str, past: Pick) -> list[dict]:
    user = (
        "[오늘의 문장]\n"
        f"{today}\n\n"
        f"[과거의 문장 · {_date_label(past.date)}]\n"
        f"{past.text}\n\n"
        "두 문장은 서로 가까운 자리에 있습니다. 같은 사람이 다른 날 쓴 글입니다. "
        "이 둘을 함께 놓고, 네가 고른 형식으로 응답해 주세요."
    )
    return [{"role": "system", "content": persona}, {"role": "user", "content": user}]


def build_surprise_messages(
    persona: str, today: str, surprise: Pick, bridge: Pick | None
) -> list[dict]:
    parts = ["[오늘의 문장]", today, ""]
    if bridge:
        parts += [f"[다리가 된 문장 · {_date_label(bridge.date)}]", bridge.text, ""]
    parts += [f"[멀리서 온 문장 · {_date_label(surprise.date)}]", surprise.text, ""]
    if bridge:
        parts.append(
            "오늘의 문장과 멀리서 온 문장은 직접 보면 서로 무관해 보입니다. "
            "다리가 된 문장을 거치면 이어집니다. 다리는 네 안에서만 쓰고, 응답에서는 "
            "오늘의 문장과 멀리서 온 문장이 어떤 다른 맥락에서 만나는지를 보여 주세요. "
            "네가 고른 형식으로 응답해 주세요."
        )
    else:
        parts.append(
            "두 문장은 서로 멀리 있습니다. 이 둘이 만날 수 있는 다른 맥락을 "
            "네가 고른 형식으로 보여 주세요."
        )
    return [{"role": "system", "content": persona}, {"role": "user", "content": "\n".join(parts)}]


# ---------------------------------------------------------------- entry point


def find_connections(
    session: Session,
    settings: Settings,
    embedder: Embedder,
    chat: ChatModel | None,
    *,
    text: str | None = None,
    date: dt.date | None = None,
    seed: int | None = None,
    exclude_chunk_ids: list[int] | None = None,
) -> ConnectionResult:
    """Pick the two connections and (if `chat` is given) generate the two responses."""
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
    related, surprise, bridge, surprise_to_bridge = _choose(
        session, settings, embedder, inp, cands, rng
    )

    related_pick = related.pick()
    surprise_pick = surprise.pick(score=surprise_to_bridge, percentile=surprise.percentile)
    bridge_pick = bridge.pick() if bridge else None
    today_related = inp.sentences[related.input_idx]
    today_surprise = inp.sentences[surprise.input_idx]

    related_generated = surprise_generated = None
    if chat is not None:
        persona = load_persona()
        temperature = settings.connection_temperature
        related_generated = chat.complete(
            build_related_messages(persona, today_related, related_pick), temperature=temperature
        )
        surprise_generated = chat.complete(
            build_surprise_messages(persona, today_surprise, surprise_pick, bridge_pick),
            temperature=temperature,
        )

    session.add(
        ConnectionLog(
            input_kind=inp.kind,
            input_entry_id=inp.entry.id if inp.entry else None,
            related_chunk_id=related.chunk_id,
            bridge_chunk_id=bridge.chunk_id if bridge else None,
            surprise_chunk_id=surprise.chunk_id,
            related_score=related.score,
            surprise_score_to_input=surprise.score,
            surprise_score_to_bridge=surprise_to_bridge,
            seed=seed,
            generated=chat is not None,
        )
    )
    session.commit()

    return ConnectionResult(
        input_kind=inp.kind,
        input_date=inp.entry.date if inp.entry else None,
        input_file_path=f"journal/{inp.entry.file_path}" if inp.entry else None,
        input_sentence_count=len(inp.sentences),
        candidates=len(cands),
        seed=seed,
        related=related_pick,
        related_input_sentence=today_related,
        related_generated=related_generated,
        surprise=surprise_pick,
        surprise_input_sentence=today_surprise,
        surprise_score_to_input=surprise.score,
        bridge=bridge_pick,
        surprise_generated=surprise_generated,
    )


__all__ = [
    "CONNECTION_SOURCES",
    "ConnectionResult",
    "NoJournalError",
    "Pick",
    "find_connections",
    "split_sentences",
]
