"""Recurring thoughts ("되풀이되는 생각") in the journal, near the current concern.

Plan §9-2 (2026-12-08): the user wanted repetition in the morning pages to be visible
(the same thought on many days, and when it stopped and came back). Counting is facts,
so code does it; the model only interprets the table (plan §9-3).

How: take the past sentences closest to the concern, group them with a leader rule
(a sentence joins the first group whose leader it is close to), keep groups that appear
on at least two different days, and describe each group by its days, the journal days
written in between, the longest gap, and how long ago it last appeared.
"""

import datetime as dt
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Chunk, Entry

LABELS = "ABCDEFGH"


@dataclass
class PatternSentence:
    chunk_id: int
    date: dt.date | None
    text: str
    score: float  # similarity to the concern

    def as_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "date": self.date.isoformat() if self.date else None,
            "text": self.text,
            "score": round(self.score, 4),
        }


@dataclass
class Pattern:
    label: str
    dates: list[dt.date]  # distinct days it appeared on, oldest first
    sentences: list[PatternSentence]  # representatives, one per day, closest first
    written_days: int  # journal days between the first and last appearance (inclusive)
    longest_gap_days: int  # longest stretch between two appearances, in calendar days
    since_last_days: int  # calendar days from the last appearance to the latest journal day
    member_count: int

    def describe(self) -> str:
        first, last = self.dates[0].isoformat(), self.dates[-1].isoformat()
        head = (
            f"{self.label}. {len(self.dates)}일에 나옴 ({first} ~ {last}, 그 사이 아침 글 "
            f"{self.written_days}편 중 {len(self.dates)}편). 가장 긴 공백 {self.longest_gap_days}일. "
            f"마지막으로 나온 뒤 {self.since_last_days}일."
        )
        lines = [head] + [
            f"   - [{s.date.isoformat() if s.date else '날짜 없음'}] {s.text}"
            for s in self.sentences
        ]
        return "\n".join(lines)

    def as_dict(self) -> dict:
        return {
            "label": self.label,
            "dates": [d.isoformat() for d in self.dates],
            "days": len(self.dates),
            "written_days": self.written_days,
            "longest_gap_days": self.longest_gap_days,
            "since_last_days": self.since_last_days,
            "sentences": [s.as_dict() for s in self.sentences],
        }


def _pairwise(session: Session, ids: list[int]) -> dict[tuple[int, int], float]:
    """Cosine similarity of every pair among `ids`, computed in Postgres in one query."""
    if len(ids) < 2:
        return {}
    rows = session.execute(
        text(
            "SELECT a.id, b.id, 1 - (a.embedding <=> b.embedding) "
            "FROM chunks a JOIN chunks b ON a.id < b.id "
            "WHERE a.id = ANY(:ids) AND b.id = ANY(:ids)"
        ),
        {"ids": ids},
    )
    out: dict[tuple[int, int], float] = {}
    for a, b, sim in rows:
        out[(a, b)] = out[(b, a)] = float(sim)
    return out


def _journal_days(session: Session) -> list[dt.date]:
    stmt = (
        select(Entry.date)
        .join(Chunk, Chunk.entry_id == Entry.id)
        .where(Entry.source_type == "journal", Entry.date.is_not(None))
        .distinct()
    )
    return sorted(d for (d,) in session.execute(stmt))


def find_patterns(session: Session, settings: Settings, pool: list) -> list[Pattern]:
    """`pool` is the scored candidate list from connections (each has chunk_id, entry_id,
    date, text, score). Returns at most `pattern_max` patterns, most days first."""
    members = sorted(pool, key=lambda c: c.score, reverse=True)[: settings.pattern_pool_k]
    members = [c for c in members if c.date is not None]
    if len(members) < 2:
        return []
    sims = _pairwise(session, [c.chunk_id for c in members])
    values = sorted(sims.values())
    if not values:
        return []
    threshold = values[int(settings.pattern_link_percentile * (len(values) - 1))]

    groups: list[list] = []  # first element is the leader
    for c in members:  # closest to the concern first, so leaders are the most relevant
        for g in groups:
            if sims.get((g[0].chunk_id, c.chunk_id), -1.0) >= threshold:
                g.append(c)
                break
        else:
            groups.append([c])

    days_all = _journal_days(session)
    latest = days_all[-1] if days_all else None
    patterns: list[Pattern] = []
    for g in groups:
        dates = sorted({c.date for c in g})
        if len(dates) < settings.pattern_min_days:
            continue
        reps: list[PatternSentence] = []
        seen_days: set[dt.date] = set()
        for c in sorted(g, key=lambda c: c.score, reverse=True):
            if c.date in seen_days:
                continue
            seen_days.add(c.date)
            reps.append(PatternSentence(c.chunk_id, c.date, c.text, c.score))
            if len(reps) >= settings.pattern_sentences:
                break
        gaps = [(b - a).days for a, b in zip(dates, dates[1:], strict=False)]
        patterns.append(
            Pattern(
                label="",
                dates=dates,
                sentences=reps,
                written_days=sum(1 for d in days_all if dates[0] <= d <= dates[-1]),
                longest_gap_days=max(gaps) if gaps else 0,
                since_last_days=(latest - dates[-1]).days if latest else 0,
                member_count=len(g),
            )
        )
    patterns.sort(key=lambda p: (len(p.dates), p.sentences[0].score), reverse=True)
    patterns = patterns[: settings.pattern_max]
    for label, p in zip(LABELS, patterns, strict=False):
        p.label = label
    return patterns


def patterns_block(patterns: list[Pattern]) -> str:
    """The prompt section. Empty string when there is nothing recurring."""
    if not patterns:
        return ""
    return (
        "[되풀이되는 생각] (코드가 센 사실이다. 날짜와 횟수는 바꾸지 않는다)\n"
        + "\n".join(p.describe() for p in patterns)
        + "\n\n"
    )


PATTERN_RULE = (
    "- pattern: 위 되풀이되는 생각을 근거로 쓰면 그 기호(A, B, C). 쓰지 않으면 빈 문자열. 쓸 때는 "
    "며칠에 나왔고 언제 끊겼는지 같은 사실을 배경에 넣되, 그 반복이 고민과 관련 있다고 단정하지 "
    "말고 질문으로 돌린다."
)
