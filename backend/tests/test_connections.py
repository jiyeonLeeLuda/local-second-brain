"""Mode 1 "오늘의 연결" (three directions, several answers each) on a tiny synthetic
journal with the offline hash embedder and a scripted chat model."""

import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient

from app.api import create_app, get_chat, get_embedder
from app.config import get_settings
from app.connections import (
    REACTIONS,
    NoJournalError,
    find_connections,
    fix_reason_dates,
    parse_model_json,
    salvage_answers,
    split_sentences,
)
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


def link_answers(n: int) -> dict:
    return {
        "answers": [
            {"pair": i, "reason": f"연결 이유 {i}", "question": f"연결 질문 {i}?"}
            for i in range(1, n + 1)
        ]
    }


CONTRA_ANSWERS = {
    "answers": [
        {"index": 1, "theory": "", "reason": "모순 이유 1", "question": "모순 질문 1?"},
        {"index": 1, "theory": "", "reason": "중복", "question": "중복?"},  # same sentence: dropped
        {"index": 3, "theory": "", "reason": "모순 이유 2", "question": "모순 질문 2?"},
        {"index": 0, "theory": "손실 회피", "reason": "모순 이유 3", "question": "모순 질문 3?"},
        {"index": 2, "theory": "", "reason": "넘침", "question": "넘침?"},  # beyond count
    ]
}
ASSUME_ANSWERS = {
    "answers": [
        {
            "assumption": "가정 A",
            "index": 0,
            "theory": "인지 부조화 이론",
            "reason": "가정 이유 1",
            "question": "가정 질문 1?",
        },
        {
            "assumption": "가정 B",
            "index": 2,
            "theory": "",
            "reason": "가정 이유 2",
            "question": "가정 질문 2?",
        },
    ]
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
            return json.dumps(CONTRA_ANSWERS, ensure_ascii=False)
        if "암묵적 가정" in user:
            return "```json\n" + json.dumps(ASSUME_ANSWERS, ensure_ascii=False) + "\n```"
        pairs = user.count("[쌍 ")
        return json.dumps(link_answers(pairs), ensure_ascii=False)


@pytest.fixture
def journal(session, settings, embedder, notes_dir):
    # These tests exercise several answers per call; the app default is 1 (더 뽑기 adds more).
    assert settings.connection_answers == 1
    settings.connection_answers = 3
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


def test_salvage_keeps_complete_answers_from_broken_output():
    cut = (
        '{"answers": [{"index": 1, "reason": "a", "question": "q1?"}, '
        '{"index": 2, "reason": "b \\"quoted\\"", "question": "q2?"}, '
        '{"index": 3, "reason": "cut off mid'
    )
    assert [a["index"] for a in salvage_answers(cut)] == [1, 2]
    stray = (
        '{"answers": [{"index": 1, "question": \'bad quote\' "}, '
        '{"index": 2, "reason": "ok", "question": "q?"}]}'
    )
    assert [a["index"] for a in salvage_answers(stray)] == [2]
    assert salvage_answers("no json here") == []


def test_truncated_output_still_yields_the_complete_answers(journal, session, settings, embedder):
    cut = (
        '{"answers": [{"index": 1, "theory": "", "reason": "모순 이유 1", "question": "모순 질문 1?"}, '
        '{"index": 2, "theory": "", "reason": "잘린'
    )
    chat = ScriptedChat([cut])
    r = find_connections(session, settings, embedder, chat, direction="contradiction", seed=2)
    assert len(chat.calls) == 1  # salvaged, so no retry
    assert len(r.answers) == 1 and r.answers[0].reason == "모순 이유 1" and r.raw is None


def test_quote_and_date_override_a_miscounted_index(journal, session, settings, embedder):
    r = find_connections(session, settings, embedder, None, direction="contradiction", seed=2)
    near = r.near
    assert len(near) >= 3
    # scripted model counted from 0: index 1 but quoted the second sentence
    item = {"index": 1, "date": near[1].date.isoformat(), "quote": near[1].text[:12]}
    chat = ScriptedChat(
        [json.dumps({"answers": [dict(item, reason="r", question="q?")]}, ensure_ascii=False)]
    )
    r2 = find_connections(session, settings, embedder, chat, direction="contradiction", seed=2)
    assert r2.answers[0].evidence.chunk.chunk_id == near[1].chunk_id

    # a quote that matches nothing offered (the concern itself) is not trusted
    bad = {
        "index": 1,
        "date": near[0].date.isoformat(),
        "quote": "할머니의 김치 냄새가 생각났다",
        "reason": "r",
        "question": "q?",
    }
    r3 = find_connections(
        session,
        settings,
        embedder,
        ScriptedChat([json.dumps({"answers": [bad]}, ensure_ascii=False)]),
        direction="contradiction",
        seed=2,
    )
    assert r3.answers == []

    # index 0 with a theory is still a general answer; without one it is dropped
    general = {"index": 0, "date": "", "quote": "", "theory": "T", "reason": "r", "question": "q?"}
    r4 = find_connections(
        session,
        settings,
        embedder,
        ScriptedChat([json.dumps({"answers": [general]}, ensure_ascii=False)]),
        direction="contradiction",
        seed=2,
    )
    assert r4.answers[0].evidence.kind == "general"


def test_fix_reason_dates_only_when_one_wrong_date_is_mentioned():
    d = dt.date(2026, 11, 14)
    assert (
        fix_reason_dates("11 월 13 일 문장은 그렇다. 11월 13일에도.", d)
        == "2026-11-14 문장은 그렇다. 2026-11-14에도."
    )
    assert fix_reason_dates("2026-11-13 의 문장은", d) == "2026-11-14 의 문장은"
    assert fix_reason_dates("2026-11-14 의 문장은", d) == "2026-11-14 의 문장은"  # already right
    two = "11월 13일과 11월 10일 사이"
    assert fix_reason_dates(two, d) == two  # two dates: leave it
    assert fix_reason_dates("날짜 없음", d) == "날짜 없음"
    assert fix_reason_dates(None, d) is None


def test_link_gives_three_distinct_far_sentences(journal, session, settings, embedder):
    r = find_connections(session, settings, embedder, None, direction="link", seed=1)
    assert r.direction == "link"
    assert r.input_kind == "journal" and r.input_date == dt.date(2026, 11, 13)
    assert r.input_sentence_count == 4
    assert r.candidates == 11  # 15 sentences minus the input day's 4
    assert len(r.answers) == settings.connection_answers == 3
    chunk_ids = [a.evidence.chunk.chunk_id for a in r.answers]
    assert len(set(chunk_ids)) == 3
    for a in r.answers:
        ev = a.evidence
        assert ev.kind == "journal" and ev.chunk.date != r.input_date
        assert a.input_sentence in DAYS["2026-11-13"]
        if ev.bridge:
            assert ev.bridge.date != ev.chunk.date
            assert ev.chunk.percentile <= settings.connection_far_max_percentile
        assert a.reason is None and a.question is None  # no chat given
    assert set(r.shown_chunk_ids()) >= set(chunk_ids)
    logs = session.query(InsightLog).all()
    assert len(logs) == 3 and {log.evidence_chunk_id for log in logs} == set(chunk_ids)
    assert all(log.direction == "link" and not log.generated and not log.parsed for log in logs)


def test_link_generation_matches_answers_to_pairs(journal, session, settings, embedder):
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
    assert [a.reason for a in r.answers] == ["연결 이유 1", "연결 이유 2", "연결 이유 3"]
    assert r.answers[2].question == "연결 질문 3?" and r.raw is None
    (msgs,) = chat.calls  # one call for all three answers
    assert msgs[0]["role"] == "system" and "심리상담가" in msgs[0]["content"]
    for a in r.answers:
        assert a.evidence.chunk.text in msgs[1]["content"]
        if a.evidence.bridge:
            assert a.evidence.bridge.text in msgs[1]["content"]
    assert "그림을 그리고 싶은" in msgs[1]["content"]
    assert session.query(InsightLog).filter_by(parsed=True).count() == 3


def test_count_overrides_the_default(journal, session, settings, embedder):
    r = find_connections(session, settings, embedder, None, direction="link", count=1, seed=1)
    assert len(r.answers) == 1


def test_contradiction_picks_distinct_offered_sentences(journal, session, settings, embedder):
    chat = ScriptedChat()
    r = find_connections(session, settings, embedder, chat, direction="contradiction", seed=2)
    assert r.near and len(r.near) <= settings.connection_near_k
    per_day: dict = {}
    for p in r.near:
        per_day[p.date] = per_day.get(p.date, 0) + 1
    assert max(per_day.values()) <= settings.connection_near_per_entry
    assert r.near[0].date != r.input_date
    # scripted: index 1, duplicate 1 (dropped), index 3, theory, then one beyond count
    assert len(r.answers) == 3
    a1, a2, a3 = r.answers
    assert a1.evidence.chunk.chunk_id == r.near[0].chunk_id and a1.reason == "모순 이유 1"
    assert a2.evidence.chunk.chunk_id == r.near[2].chunk_id and a2.reason == "모순 이유 2"
    assert a3.evidence.kind == "general" and a3.evidence.theory == "손실 회피"
    assert a1.input_sentence in DAYS["2026-11-13"] and a3.input_sentence is None
    user = chat.calls[0][1]["content"]
    assert "1. [" in user and r.near[0].text in user and "최대 3개" in user
    logs = session.query(InsightLog).all()
    assert len(logs) == 3 and [log.evidence_kind for log in logs] == [
        "journal",
        "journal",
        "general",
    ]


def test_assumption_answers_carry_the_assumption(journal, session, settings, embedder):
    chat = ScriptedChat()
    r = find_connections(session, settings, embedder, chat, direction="assumption", seed=2)
    assert [a.assumption for a in r.answers] == ["가정 A", "가정 B"]
    assert r.answers[0].evidence.kind == "general"
    assert r.answers[1].evidence.kind == "journal"
    assert r.answers[1].evidence.chunk.chunk_id == r.near[1].chunk_id
    assert r.shown_chunk_ids() == [r.near[1].chunk_id]


def test_bad_index_without_theory_or_reason_is_dropped(journal, session, settings, embedder):
    bad = json.dumps({"answers": [{"index": 99, "theory": "", "reason": "", "question": "q?"}]})
    r = find_connections(
        session, settings, embedder, ScriptedChat([bad]), direction="contradiction", seed=2
    )
    assert r.answers == [] and r.raw == bad
    assert session.query(InsightLog).one().parsed is False


def test_unparseable_answer_is_retried_then_kept_raw(journal, session, settings, embedder):
    chat = ScriptedChat(["그냥 산문입니다.", "여전히 산문입니다."])
    r = find_connections(session, settings, embedder, chat, direction="link", seed=1)
    assert len(chat.calls) == 2
    assert chat.calls[1][-1]["content"].startswith("JSON 객체 하나만")
    assert r.raw == "여전히 산문입니다."
    assert len(r.answers) == 3 and all(a.reason is None for a in r.answers)  # evidence stays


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
    shown = {a.evidence.chunk.chunk_id for a in first.answers if a.evidence.chunk}
    assert shown and second.near[0].chunk_id not in shown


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

    # The concern is required (2026-12-18); an empty box no longer means the latest entry.
    concern = "비 오는 날에는 그림을 그리고 싶다. 그런데 요즘은 숨이 차서 자꾸 멈춘다."

    def post(**kw):
        return client.post("/api/connections", json={"text": concern, **kw})

    body = post(seed=1, direction="link").json()
    assert body["direction"] == "link"
    assert body["input"] == {"kind": "text", "date": None, "file_path": None, "sentences": 2}
    assert len(body["answers"]) == 3
    first = body["answers"][0]
    ev = first["evidence"]
    assert ev["kind"] == "journal"
    for key in ("chunk_id", "date", "file_path", "text", "score", "percentile"):
        assert key in ev["chunk"]
    assert ev["bridge"] is None or "text" in ev["bridge"]
    assert first["reason"] == "연결 이유 1" and first["question"] == "연결 질문 1?"
    assert set(body["shown_chunk_ids"]) >= {ev["chunk"]["chunk_id"]}

    body = post(seed=1, direction="assumption").json()
    assert body["answers"][0]["assumption"] == "가정 A"
    assert body["answers"][0]["evidence"]["kind"] == "general" and body["near"]

    body = post(seed=1, direction="link", count=2).json()
    assert len(body["answers"]) == 2

    facts = post(seed=1, direction="contradiction", generate=False).json()
    assert facts["answers"] == [] and facts["near"]

    assert post(direction="nope").status_code == 422
    assert post(count=9).status_code == 422
    assert client.post("/api/connections", json={"direction": "link"}).status_code == 422
    assert client.post("/api/connections", json={"text": "  "}).status_code == 422


# ---------------------------------------------------------------- 되풀이되는 생각


def test_patterns_are_counted_over_several_days(journal, session, settings, embedder):
    r = find_connections(session, settings, embedder, None, direction="contradiction", seed=2)
    assert r.patterns, "the synthetic journal repeats 파란색 / 그림 / 숨 across days"
    for p in r.patterns:
        assert len(p.dates) >= settings.pattern_min_days
        assert p.dates == sorted(p.dates) and len(set(p.dates)) == len(p.dates)
        assert p.written_days >= len(p.dates)
        assert len({s.date for s in p.sentences}) == len(p.sentences)  # one per day
        assert p.label in "ABC"
    assert [p.label for p in r.patterns] == list("ABC"[: len(r.patterns)])
    days = [len(p.dates) for p in r.patterns]
    assert days == sorted(days, reverse=True)


def test_patterns_survive_more_rounds(journal, session, settings, embedder):
    first = find_connections(session, settings, embedder, None, direction="link", seed=5)
    shown = [s.chunk_id for p in first.patterns for s in p.sentences]
    again = find_connections(
        session, settings, embedder, None, direction="link", seed=6, exclude_chunk_ids=shown
    )
    assert [p.dates for p in again.patterns] == [p.dates for p in first.patterns]


def test_model_can_lean_on_a_pattern(journal, session, settings, embedder):
    base = find_connections(session, settings, embedder, None, direction="assumption", seed=2)
    assert base.patterns
    answer = {
        "assumption": "가정",
        "index": 0,
        "date": "",
        "quote": "",
        "pattern": "a",
        "theory": "",
        "reason": "여러 날 되풀이됐다",
        "question": "왜일까?",
    }
    chat = ScriptedChat([json.dumps({"answers": [answer]}, ensure_ascii=False)])
    r = find_connections(session, settings, embedder, chat, direction="assumption", seed=2)
    user = chat.calls[0][1]["content"]
    assert "[되풀이되는 생각]" in user and "- pattern:" in user
    assert len(r.answers) == 1
    a = r.answers[0]
    assert a.pattern is not None and a.pattern.label == "A" and a.evidence is None
    body = r.as_dict()
    assert body["answers"][0]["pattern"]["days"] == len(a.pattern.dates)
    assert body["patterns"][0]["label"] == "A"


def test_unknown_pattern_label_without_other_evidence_is_dropped(
    journal, session, settings, embedder
):
    answer = {"index": 0, "pattern": "Z", "theory": "", "reason": "r", "question": "q?"}
    chat = ScriptedChat([json.dumps({"answers": [answer]})])
    r = find_connections(session, settings, embedder, chat, direction="contradiction", seed=2)
    assert r.answers == []


# ---------------------------------------------------------------- 반응 (plan §10)


def test_reactions_are_recorded_per_answer(journal, session, settings, embedder):
    app = create_app()
    app.dependency_overrides[session_dep] = lambda: session
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_embedder] = lambda: embedder
    app.dependency_overrides[get_chat] = lambda: ScriptedChat()
    client = TestClient(app)

    body = client.post(
        "/api/connections", json={"text": "비 오는 날에는 그림을 그리고 싶다.", "seed": 1}
    ).json()
    ids = [a["log_id"] for a in body["answers"]]
    assert len(ids) == 3 and all(isinstance(i, int) for i in ids)

    url = f"/api/insights/{ids[0]}/reaction"
    assert client.put(url, json={"reaction": "good"}).json() == {
        "log_id": ids[0],
        "reaction": "good",
    }
    client.put(f"/api/insights/{ids[1]}/reaction", json={"reaction": "bad"})
    client.put(url, json={"reaction": "bad"})  # changing it keeps one reaction per answer

    log = session.get(InsightLog, ids[0])
    assert log.reaction == "bad" and log.reacted_at is not None

    summary = client.get("/api/insights/reactions").json()
    assert summary["labels"] == REACTIONS
    assert summary["counts"]["link"] == {"bad": 2, "none": 1}

    assert client.put(url, json={"reaction": None}).json()["reaction"] is None
    session.refresh(log)
    assert log.reaction is None and log.reacted_at is None

    assert client.put(url, json={"reaction": "love"}).status_code == 422
    assert client.put("/api/insights/999999/reaction", json={"reaction": "good"}).status_code == 404


def test_reaction_keys_match_api_schema():
    from typing import get_args

    from app.api import ReactionRequest

    allowed = get_args(ReactionRequest.model_fields["reaction"].annotation)[0]
    assert set(get_args(allowed)) == set(REACTIONS)
