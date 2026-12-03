"""Mode 1 "오늘의 연결" on a tiny synthetic journal with the offline hash embedder."""

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app.api import create_app, get_chat, get_embedder
from app.config import get_settings
from app.connections import NoJournalError, find_connections, split_sentences
from app.db import session_dep
from app.ingest.chunking import chunk_by_sentence
from app.ingest.pipeline import ingest_source
from app.models import Chunk, ConnectionLog
from tests.conftest import write_note

DAYS = {
    "2026-11-10": (
        "아침에 일어나서 커피를 내렸다. 창밖에 비가 오고 있었다. "
        "비 오는 날에는 그림을 그리고 싶어진다. 파란색 물감을 꺼냈다. 응."
    ),
    "2026-11-11": (
        "오늘은 달리기를 했다. 숨이 차서 멈췄다가 다시 뛰었다. "
        "호흡을 세는 동안 머리가 조용해졌다. 파란 하늘이 넓었다."
    ),
    "2026-11-12": (
        "면접 준비를 하다가 불안해졌다. 내가 아는 것을 말로 꺼내는 일이 어렵다. "
        "숨을 천천히 쉬어 보았다. 조용해지면 다시 할 수 있다."
    ),
    "2026-11-13": (
        "할머니의 김치 냄새가 생각났다. 기억은 냄새에 붙어 있다. "
        "그림을 그릴 때도 냄새가 떠오른다. 파란색은 할머니 집 대문 색이었다."
    ),
}


class RecordingChat:
    model_name = "fake"

    def __init__(self):
        self.calls: list[list[dict]] = []

    def complete(self, messages, temperature=0.2):
        self.calls.append(messages)
        return f"생성문 {len(self.calls)}"


@pytest.fixture
def journal(session, settings, embedder, notes_dir):
    for date, body in DAYS.items():
        write_note(notes_dir / "journal", f"{date}.md", body, date=date)
    report = ingest_source(session, settings, "journal", embedder)
    assert report.added == len(DAYS)
    return report


def test_split_sentences_drops_short_fragments():
    sents = split_sentences("첫 문장은 충분히 길다. 응. 두 번째 문장도 길다!\n세 번째 줄.", 6)
    assert sents == ["첫 문장은 충분히 길다.", "두 번째 문장도 길다!", "세 번째 줄."]


def test_chunk_by_sentence_has_no_heading_prefix():
    drafts = chunk_by_sentence(
        "# 11월 10일\n\n아침에 일어났다. 커피를 내렸다.", title="x", min_chars=5
    )
    assert [d.text for d in drafts] == ["아침에 일어났다.", "커피를 내렸다."]
    assert all(d.heading_path == "" and d.embedding_text() == d.text for d in drafts)


def test_journal_ingest_is_one_chunk_per_sentence(journal, session):
    # "응." and "파란 하늘이 넓었다." are below journal_min_sentence_chars (12) and are dropped.
    assert journal.chunks_embedded == 15
    assert all(c.heading_path == "" for c in session.query(Chunk).all())


def test_latest_entry_is_the_input_and_other_days_are_candidates(
    journal, session, settings, embedder
):
    r = find_connections(session, settings, embedder, None, seed=1)
    assert r.input_kind == "journal" and r.input_date == dt.date(2026, 11, 13)
    assert r.input_sentence_count == 4
    assert r.candidates == 11  # 15 sentences minus the input day's 4
    assert r.related.date != r.input_date and r.surprise.date != r.input_date
    assert r.related.chunk_id != r.surprise.chunk_id
    assert 0 <= r.related.percentile <= 1
    if r.bridge:
        assert r.bridge.date != r.surprise.date
    assert r.related_generated is None  # no chat given
    log = session.query(ConnectionLog).one()
    assert log.related_chunk_id == r.related.chunk_id and log.generated is False


def test_related_is_the_nearest_sentence(journal, session, settings, embedder):
    # Lexical hash embedder: the sentence sharing "그림", "파란색", "냄새" words should win.
    r = find_connections(session, settings, embedder, None, date=dt.date(2026, 11, 10), seed=1)
    assert r.related.date == dt.date(2026, 11, 13)


def test_text_input_and_generation(journal, session, settings, embedder):
    chat = RecordingChat()
    r = find_connections(
        session, settings, embedder, chat, text="그림을 그리고 싶은 비 오는 아침이다.", seed=3
    )
    assert r.input_kind == "text" and r.input_date is None
    assert r.related_generated == "생성문 1" and r.surprise_generated == "생성문 2"
    related_msgs, surprise_msgs = chat.calls
    assert related_msgs[0]["role"] == "system" and "심리상담가" in related_msgs[0]["content"]
    assert r.related.text in related_msgs[1]["content"]
    assert r.surprise.text in surprise_msgs[1]["content"]
    if r.bridge:
        assert r.bridge.text in surprise_msgs[1]["content"]


def test_exclude_and_seed_reroll(journal, session, settings, embedder):
    first = find_connections(session, settings, embedder, None, seed=5)
    second = find_connections(
        session, settings, embedder, None, seed=6, exclude_chunk_ids=first.shown_chunk_ids()
    )
    assert not set(second.shown_chunk_ids()) & set(first.shown_chunk_ids())


def test_hub_penalty_counts_exposures(journal, session, settings, embedder):
    settings.connection_hub_penalty = 1.0  # one exposure outweighs any similarity
    first = find_connections(session, settings, embedder, None, seed=1)
    second = find_connections(session, settings, embedder, None, seed=1)
    assert second.related.chunk_id != first.related.chunk_id


def test_missing_date_raises(journal, session, settings, embedder):
    with pytest.raises(NoJournalError):
        find_connections(session, settings, embedder, None, date=dt.date(2020, 1, 1))


def test_api_connections_contract(journal, session, settings, embedder):
    app = create_app()
    app.dependency_overrides[session_dep] = lambda: session
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_embedder] = lambda: embedder
    app.dependency_overrides[get_chat] = lambda: RecordingChat()
    client = TestClient(app)

    body = client.post("/api/connections", json={"seed": 1}).json()
    assert body["input"] == {
        "kind": "journal",
        "date": "2026-11-13",
        "file_path": "journal/2026-11-13.md",
        "sentences": 4,
    }
    for key in ("chunk_id", "date", "file_path", "text", "score", "percentile"):
        assert key in body["related"]["chunk"] and key in body["surprise"]["chunk"]
    assert body["related"]["generated"] == "생성문 1"
    assert body["surprise"]["generated"] == "생성문 2"
    assert body["surprise"]["bridge"] is None or "text" in body["surprise"]["bridge"]
    assert set(body["shown_chunk_ids"]) >= {body["related"]["chunk"]["chunk_id"]}

    facts = client.post("/api/connections", json={"seed": 1, "generate": False}).json()
    assert facts["related"]["generated"] is None

    resp = client.post("/api/connections", json={"date": "2020-01-01"})
    assert resp.status_code == 404
