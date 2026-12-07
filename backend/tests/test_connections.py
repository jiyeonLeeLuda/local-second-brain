"""Mode 1 "오늘의 연결" (three directions) on a tiny synthetic journal with the offline
hash embedder and a scripted chat model."""

import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient

from app.api import create_app, get_chat, get_embedder
from app.config import get_settings
from app.connections import NoJournalError, find_connections, parse_model_json, split_sentences
from app.db import session_dep
from app.ingest.chunking import chunk_by_sentence
from app.ingest.pipeline import ingest_source
from app.models import Chunk, InsightLog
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

LINK_ANSWER = {"reason": "연결 이유", "question": "연결 질문?"}
CONTRA_ANSWER = {"index": 1, "theory": "", "reason": "모순 이유", "question": "모순 질문?"}
ASSUME_ANSWER = {
    "assumption": "숨은 가정",
    "index": 0,
    "theory": "인지 부조화 이론",
    "reason": "가정 이유",
    "question": "가정 질문?",
}


class ScriptedChat:
    """Answers by direction, recognised from the user message. `answers` can be a list of
    raw strings to script malformed output."""

    model_name = "fake"

    def __init__(self, answers: list[str] | None = None):
        self.calls: list[list[dict]] = []
        self.answers = answers

    def complete(self, messages, temperature=0.2):
        self.calls.append(messages)
        if self.answers is not None:
            return self.answers.pop(0)
        user = messages[-1]["content"]
        if "모순이라 해석" in user:
            return json.dumps(CONTRA_ANSWER, ensure_ascii=False)
        if "암묵적 가정" in user:
            return "```json\n" + json.dumps(ASSUME_ANSWER, ensure_ascii=False) + "\n```"
        return json.dumps(LINK_ANSWER, ensure_ascii=False)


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


def test_parse_model_json_tolerates_fences_and_prose():
    assert parse_model_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_model_json('물론입니다. {"reason": "x", "question": "y?"} 끝.') == {
        "reason": "x",
        "question": "y?",
    }
    assert parse_model_json("그냥 글") is None
    assert parse_model_json("[1, 2]") is None


def test_link_uses_latest_entry_and_other_days(journal, session, settings, embedder):
    r = find_connections(session, settings, embedder, None, direction="link", seed=1)
    assert r.direction == "link"
    assert r.input_kind == "journal" and r.input_date == dt.date(2026, 11, 13)
    assert r.input_sentence_count == 4
    assert r.candidates == 11  # 15 sentences minus the input day's 4
    ev = r.evidence
    assert ev is not None and ev.kind == "journal" and ev.chunk is not None
    assert ev.chunk.date != r.input_date
    assert r.input_sentence in DAYS["2026-11-13"]
    if ev.bridge:
        assert ev.bridge.date != ev.chunk.date
        assert ev.chunk.percentile <= settings.connection_far_max_percentile
    assert r.reason is None and r.question is None  # no chat given
    log = session.query(InsightLog).one()
    assert log.direction == "link" and log.evidence_chunk_id == ev.chunk.chunk_id
    assert log.generated is False and log.parsed is False


def test_link_generation_mentions_evidence(journal, session, settings, embedder):
    chat = ScriptedChat()
    r = find_connections(
        session,
        settings,
        embedder,
        chat,
        direction="link",
        text="그림을 그리고 싶은 비 오는 아침이다.",
        seed=3,
    )
    assert r.input_kind == "text" and r.input_date is None
    assert r.reason == "연결 이유" and r.question == "연결 질문?" and r.raw is None
    (msgs,) = chat.calls
    assert msgs[0]["role"] == "system" and "심리상담가" in msgs[0]["content"]
    assert r.evidence.chunk.text in msgs[1]["content"]
    if r.evidence.bridge:
        assert r.evidence.bridge.text in msgs[1]["content"]
    assert "그림을 그리고 싶은" in msgs[1]["content"]


def test_contradiction_picks_from_offered_sentences(journal, session, settings, embedder):
    chat = ScriptedChat()
    r = find_connections(session, settings, embedder, chat, direction="contradiction", seed=2)
    assert r.near and len(r.near) <= settings.connection_near_k
    # at most connection_near_per_entry sentences from one day
    per_day: dict = {}
    for p in r.near:
        per_day[p.date] = per_day.get(p.date, 0) + 1
    assert max(per_day.values()) <= settings.connection_near_per_entry
    # the nearest sentences should share words with the input day (lexical hash embedder)
    assert r.near[0].date != r.input_date
    # scripted answer chose index 1 -> the first offered sentence is the evidence
    assert r.evidence.kind == "journal" and r.evidence.chunk.chunk_id == r.near[0].chunk_id
    assert r.input_sentence in DAYS["2026-11-13"]
    assert r.reason == "모순 이유" and r.question == "모순 질문?"
    user = chat.calls[0][1]["content"]
    assert "1. [" in user and r.near[0].text in user
    log = session.query(InsightLog).one()
    assert log.direction == "contradiction" and log.evidence_kind == "journal" and log.parsed


def test_assumption_falls_back_to_general_theory(journal, session, settings, embedder):
    chat = ScriptedChat()
    r = find_connections(session, settings, embedder, chat, direction="assumption", seed=2)
    assert r.assumption == "숨은 가정"
    assert r.evidence.kind == "general" and r.evidence.theory == "인지 부조화 이론"
    assert r.evidence.chunk is None and r.input_sentence is None
    assert r.shown_chunk_ids() == []
    log = session.query(InsightLog).one()
    assert log.evidence_kind == "general" and log.evidence_chunk_id is None


def test_bad_index_or_missing_theory_gives_no_evidence(journal, session, settings, embedder):
    bad = json.dumps({"index": 99, "theory": "", "reason": "r", "question": "q?"})
    r = find_connections(
        session, settings, embedder, ScriptedChat([bad]), direction="contradiction", seed=2
    )
    assert r.evidence is None and r.reason == "r"


def test_unparseable_answer_is_retried_then_kept_raw(journal, session, settings, embedder):
    chat = ScriptedChat(["그냥 산문입니다.", "여전히 산문입니다."])
    r = find_connections(session, settings, embedder, chat, direction="link", seed=1)
    assert len(chat.calls) == 2
    assert chat.calls[1][-1]["content"].startswith("JSON 객체 하나만")
    assert r.raw == "여전히 산문입니다." and r.reason is None
    assert r.evidence is not None  # the link's evidence does not depend on the model
    assert session.query(InsightLog).one().parsed is False


def test_exclude_and_seed_reroll(journal, session, settings, embedder):
    first = find_connections(session, settings, embedder, None, direction="link", seed=5)
    second = find_connections(
        session,
        settings,
        embedder,
        None,
        direction="link",
        seed=6,
        exclude_chunk_ids=first.shown_chunk_ids(),
    )
    assert first.shown_chunk_ids()
    assert not set(second.shown_chunk_ids()) & set(first.shown_chunk_ids())


def test_hub_penalty_pushes_shown_sentences_down(journal, session, settings, embedder):
    settings.connection_hub_penalty = 1.0  # one exposure outweighs any similarity
    chat = ScriptedChat()
    first = find_connections(session, settings, embedder, chat, direction="contradiction", seed=1)
    second = find_connections(session, settings, embedder, chat, direction="contradiction", seed=1)
    assert second.near[0].chunk_id != first.near[0].chunk_id


def test_missing_date_raises(journal, session, settings, embedder):
    with pytest.raises(NoJournalError):
        find_connections(session, settings, embedder, None, date=dt.date(2020, 1, 1))


def test_unknown_direction_raises(journal, session, settings, embedder):
    with pytest.raises(ValueError):
        find_connections(session, settings, embedder, None, direction="other")  # type: ignore[arg-type]


def test_api_connections_contract(journal, session, settings, embedder):
    app = create_app()
    app.dependency_overrides[session_dep] = lambda: session
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_embedder] = lambda: embedder
    app.dependency_overrides[get_chat] = lambda: ScriptedChat()
    client = TestClient(app)

    body = client.post("/api/connections", json={"seed": 1, "direction": "link"}).json()
    assert body["direction"] == "link"
    assert body["input"] == {
        "kind": "journal",
        "date": "2026-11-13",
        "file_path": "journal/2026-11-13.md",
        "sentences": 4,
    }
    ev = body["evidence"]
    assert ev["kind"] == "journal"
    for key in ("chunk_id", "date", "file_path", "text", "score", "percentile"):
        assert key in ev["chunk"]
    assert ev["bridge"] is None or "text" in ev["bridge"]
    assert body["reason"] == "연결 이유" and body["question"] == "연결 질문?"
    assert set(body["shown_chunk_ids"]) >= {ev["chunk"]["chunk_id"]}

    body = client.post("/api/connections", json={"seed": 1, "direction": "assumption"}).json()
    assert body["assumption"] == "숨은 가정" and body["evidence"]["kind"] == "general"
    assert body["evidence"]["theory"] and body["near"]

    facts = client.post(
        "/api/connections", json={"seed": 1, "direction": "contradiction", "generate": False}
    ).json()
    assert facts["evidence"] is None and facts["reason"] is None and facts["near"]

    assert client.post("/api/connections", json={"direction": "nope"}).status_code == 422
    resp = client.post("/api/connections", json={"date": "2020-01-01"})
    assert resp.status_code == 404
