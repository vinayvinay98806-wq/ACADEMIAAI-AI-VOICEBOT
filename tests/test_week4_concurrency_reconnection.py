"""Week 4 tests for concurrency, isolation, race conditions, and reconnection (D22-D24)."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.core.rate_limit import get_rate_limiter
from app.main import create_app
from app.models.session import CreateSessionRequest, Session, SessionEvent, SessionState
from app.repositories.in_memory_session import InMemorySessionRepository, get_session_repository
from app.services.session_service import SessionService


@pytest.fixture(autouse=True)
def _reset_limiter():
    """Keep tests isolated from the global singleton rate limiter bucket."""
    get_rate_limiter().clear()
    yield
    get_rate_limiter().clear()


def _parse_sse(text: str):
    """Parse raw SSE response text into list of event dictionaries."""
    events = []
    current = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            if current:
                events.append(current)
                current = {}
            continue
        if line.startswith(":"):
            continue
        if ":" in line:
            field, value = line.split(":", 1)
            value = value.lstrip()
            if field == "data":
                try:
                    current["data"] = json.loads(value)
                except ValueError:
                    current["data"] = value
            else:
                current[field] = value
    if current:
        events.append(current)
    return events


@pytest.mark.asyncio
async def test_concurrent_session_creation_via_service():
    """Concurrent session creations through SessionService produce unique IDs and isolated start events."""
    repo = InMemorySessionRepository()
    service = SessionService(repository=repo)

    results = await asyncio.wait_for(
        asyncio.gather(
            *(
                service.create_session(CreateSessionRequest(user_id=f"student-{i}"))
                for i in range(40)
            )
        ),
        timeout=5.0,
    )

    session_ids = [s.session_id for s, _ in results]
    assert len(set(session_ids)) == 40

    for session, start_evt in results:
        assert start_evt.session_id == session.session_id
        assert start_evt.sequence_number == 1
        events = await repo.get_events(session.session_id)
        assert len(events) == 1
        assert events[0].event_id == start_evt.event_id


def test_concurrent_http_session_creation(client: TestClient):
    """Concurrent HTTP POST /api/v1/sessions calls create isolated sessions without losing any."""

    def create_one(idx: int):
        return client.post(
            "/api/v1/sessions",
            json={"user_id": f"http-user-{idx}", "metadata": {"idx": idx}},
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(create_one, range(20)))

    assert all(r.status_code == 201 for r in responses)
    ids = {r.json()["data"]["session"]["session_id"] for r in responses}
    assert len(ids) == 20

    listed = client.get("/api/v1/sessions")
    assert listed.status_code == 200
    assert listed.json()["total"] == 20


@pytest.mark.asyncio
async def test_mismatched_event_session_id_rejected():
    """Repository rejects events whose session_id differs from the target session."""
    repo = InMemorySessionRepository()
    bad_event = SessionEvent(
        session_id="session-B",
        event_type="spoof.event",
        payload={"owner": "B"},
    )
    with pytest.raises(ValueError, match="does not match target session"):
        await repo.add_event("session-A", bad_event)

    assert await repo.get_events("session-A") == []
    assert await repo.get_events("session-B") == []


@pytest.mark.asyncio
async def test_concurrent_pause_is_idempotent_and_emits_single_event():
    """Concurrent pause calls on the same session serialize cleanly and emit exactly one pause event."""
    repo = InMemorySessionRepository()
    service = SessionService(repository=repo)
    session, _ = await service.create_session(CreateSessionRequest(user_id="race-user"))

    results = await asyncio.wait_for(
        asyncio.gather(
            *(service.pause_session(session.session_id, reason=f"call-{i}") for i in range(10))
        ),
        timeout=5.0,
    )

    emitted_pause_events = [evt for _, evt in results if evt is not None]
    assert len(emitted_pause_events) == 1
    assert all(s.state == SessionState.PAUSED for s, _ in results)

    all_events = await repo.get_events(session.session_id)
    assert [e.event_type for e in all_events] == ["session.started", "session.paused"]
    assert [e.sequence_number for e in all_events] == [1, 2]


@pytest.mark.asyncio
async def test_subscribe_replay_publish_unsubscribe_race_free():
    """Interleaving subscribe_and_replay, add_event, and unsubscribe produces zero drops and clean cleanup."""
    repo = InMemorySessionRepository()
    session_id = "race-sess-01"
    await repo.create(Session(session_id=session_id, state=SessionState.ACTIVE))

    # Seed initial events
    for i in range(1, 11):
        await repo.add_event(
            session_id,
            SessionEvent(session_id=session_id, event_type="seed.event", payload={"n": i}),
        )

    received_by_sub = []

    async def subscriber_task(sub_idx: int):
        historical, queue = await repo.subscribe_and_replay(session_id)
        seen = {e.sequence_number for e in historical}
        try:
            deadline = asyncio.get_running_loop().time() + 2.0
            while len(seen) < 35 and asyncio.get_running_loop().time() < deadline:
                try:
                    evt = await asyncio.wait_for(queue.get(), timeout=0.2)
                    seen.add(evt.sequence_number)
                except asyncio.TimeoutError:
                    continue
            received_by_sub.append((sub_idx, seen))
        finally:
            await repo.unsubscribe_events(session_id, queue)

    async def publisher_task():
        for i in range(11, 36):
            await repo.add_event(
                session_id,
                SessionEvent(session_id=session_id, event_type="live.event", payload={"n": i}),
            )
            await asyncio.sleep(0)

    await asyncio.wait_for(
        asyncio.gather(
            subscriber_task(0),
            subscriber_task(1),
            publisher_task(),
            subscriber_task(2),
        ),
        timeout=5.0,
    )

    expected = set(range(1, 36))
    for sub_idx, seen in received_by_sub:
        assert seen == expected, f"Subscriber {sub_idx} missed events: {expected - seen}"

    assert len(repo._subscribers[session_id]) == 0
    assert len(repo._overflowed_queues[session_id]) == 0


@pytest.mark.asyncio
async def test_unsubscribe_unknown_session_cleans_queues():
    """Subscribing and unsubscribing for a non-existent session removes queue references cleanly."""
    repo = InMemorySessionRepository()
    ghost_id = "ghost-session-999"

    _, q = await repo.subscribe_and_replay(ghost_id)
    assert len(repo._subscribers[ghost_id]) == 1

    await repo.unsubscribe_events(ghost_id, q)
    assert len(repo._subscribers[ghost_id]) == 0
    assert len(repo._overflowed_queues[ghost_id]) == 0


@pytest.mark.asyncio
async def test_clear_during_active_subscribers_is_safe():
    """Calling clear() while subscribers are attached and then unsubscribing does not raise."""
    repo = InMemorySessionRepository()
    _, q = await repo.subscribe_and_replay("ephemeral-sess")
    await repo.clear()
    await repo.unsubscribe_events("ephemeral-sess", q)
    assert repo._subscribers == {}
    assert repo._overflowed_queues == {}


@pytest.mark.asyncio
async def test_reconnect_with_invalid_and_whitespace_cursors():
    """Whitespace, unknown, and negative replay cursors safely replay full history."""
    repo = InMemorySessionRepository()
    session_id = "cursor-edge-sess"
    for i in range(1, 5):
        await repo.add_event(
            session_id,
            SessionEvent(session_id=session_id, event_type=f"evt.{i}", payload={"n": i}),
        )

    for cursor in ("   ", "", "does-not-exist", "evt-invalid-$$$"):
        history, q = await repo.subscribe_and_replay(session_id, since_event_id=cursor)
        assert [e.sequence_number for e in history] == [1, 2, 3, 4]
        await repo.unsubscribe_events(session_id, q)

    history_neg, q_neg = await repo.subscribe_and_replay(session_id, since_seq=-5)
    assert [e.sequence_number for e in history_neg] == [1, 2, 3, 4]
    await repo.unsubscribe_events(session_id, q_neg)

    history_future, q_future = await repo.subscribe_and_replay(session_id, since_seq=999)
    assert history_future == []
    await repo.unsubscribe_events(session_id, q_future)


@pytest.mark.asyncio
async def test_reconnect_after_queue_overflow_recovers_all_missed_events():
    """After a subscriber queue overflows, reconnecting with Last-Event-ID recovers every missed event."""
    repo = InMemorySessionRepository()
    session_id = "overflow-recover-sess"

    emitted = []
    for i in range(1, 4):
        emitted.append(
            await repo.add_event(
                session_id,
                SessionEvent(session_id=session_id, event_type="pre.event", payload={"n": i}),
            )
        )

    # Initial subscriber receives initial 3 events, then stalls while 110 more arrive
    initial_history, stalled_q = await repo.subscribe_and_replay(session_id)
    last_delivered_id = initial_history[-1].event_id
    assert len(initial_history) == 3

    for i in range(4, 114):
        await repo.add_event(
            session_id,
            SessionEvent(session_id=session_id, event_type="burst.event", payload={"n": i}),
        )

    assert await repo.has_overflowed(session_id, stalled_q) is True
    await repo.unsubscribe_events(session_id, stalled_q)
    assert await repo.has_overflowed(session_id, stalled_q) is False

    # Reconnect using last_delivered_id -> must recover events 4..113 in strict monotonic order
    replay_history, fresh_q = await repo.subscribe_and_replay(
        session_id, since_event_id=last_delivered_id
    )
    try:
        assert len(replay_history) == 110
        assert [e.sequence_number for e in replay_history] == list(range(4, 114))
        assert await repo.has_overflowed(session_id, fresh_q) is False
    finally:
        await repo.unsubscribe_events(session_id, fresh_q)


def test_sse_whitespace_last_event_id_falls_back_to_since_id(client: TestClient):
    """Whitespace-only Last-Event-ID header falls back cleanly to since_id query parameter."""
    create_res = client.post("/api/v1/sessions")
    sess_id = create_res.json()["data"]["session"]["session_id"]
    start_evt_id = create_res.json()["data"]["event"]["event_id"]

    client.post(f"/api/v1/sessions/{sess_id}/pause")
    client.post(f"/api/v1/sessions/{sess_id}/resume")

    res = client.get(
        f"/api/v1/sessions/{sess_id}/events/stream",
        params={"since_id": start_evt_id, "follow": "false"},
        headers={"Last-Event-ID": "   "},
    )
    assert res.status_code == 200
    events = _parse_sse(res.text)
    assert [e["event"] for e in events] == ["session.paused", "session.resumed"]
    assert [e["data"]["sequence_number"] for e in events] == [2, 3]


def test_sse_stream_cleans_up_subscriber_after_replay(client: TestClient):
    """SSE endpoint with follow=false unsubscribes its queue cleanly upon completion."""
    repo = get_session_repository()
    create_res = client.post("/api/v1/sessions")
    sess_id = create_res.json()["data"]["session"]["session_id"]

    res = client.get(f"/api/v1/sessions/{sess_id}/events/stream?follow=false")
    assert res.status_code == 200
    assert len(repo._subscribers.get(sess_id, [])) == 0
