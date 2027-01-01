"""Unit tests for the In-Memory Session Repository."""

import pytest
from datetime import datetime, timezone

from app.models.session import Session, SessionEvent, SessionState
from app.repositories.in_memory_session import InMemorySessionRepository


@pytest.mark.asyncio
async def test_repository_create_and_get():
    """Verify storing and retrieving sessions."""
    repo = InMemorySessionRepository()
    now = datetime.now(timezone.utc)
    session = Session(
        session_id="sess-001",
        user_id="user-001",
        state=SessionState.ACTIVE,
        metadata={"test": "val"},
        created_at=now,
        updated_at=now,
    )

    created = await repo.create(session)
    assert created.session_id == "sess-001"
    assert created.user_id == "user-001"

    retrieved = await repo.get_by_id("sess-001")
    assert retrieved is not None
    assert retrieved.session_id == "sess-001"
    assert retrieved.state == SessionState.ACTIVE


@pytest.mark.asyncio
async def test_repository_get_nonexistent():
    """Verify retrieving non-existent returns None."""
    repo = InMemorySessionRepository()
    retrieved = await repo.get_by_id("nonexistent")
    assert retrieved is None


@pytest.mark.asyncio
async def test_repository_update_session():
    """Verify updating a session."""
    repo = InMemorySessionRepository()
    now = datetime.now(timezone.utc)
    session = Session(
        session_id="sess-002",
        user_id="user-002",
        state=SessionState.ACTIVE,
        created_at=now,
        updated_at=now,
    )
    await repo.create(session)

    session.state = SessionState.IDLE
    updated = await repo.update(session)
    assert updated.state == SessionState.IDLE

    fetched = await repo.get_by_id("sess-002")
    assert fetched is not None
    assert fetched.state == SessionState.IDLE


@pytest.mark.asyncio
async def test_repository_events_storage():
    """Verify appending and retrieving events for a session."""
    repo = InMemorySessionRepository()
    now = datetime.now(timezone.utc)
    session = Session(
        session_id="sess-003",
        user_id="user-003",
        state=SessionState.ACTIVE,
        created_at=now,
        updated_at=now,
    )
    await repo.create(session)

    event1 = SessionEvent(
        event_id="evt-1",
        session_id="sess-003",
        event_type="session.started",
        payload={"msg": "hello"},
        timestamp=now,
    )
    event2 = SessionEvent(
        event_id="evt-2",
        session_id="sess-003",
        event_type="mock.audio.prompt",
        payload={"audio": "ready"},
        timestamp=now,
    )

    await repo.add_event("sess-003", event1)
    await repo.add_event("sess-003", event2)

    events = await repo.get_events("sess-003")
    assert len(events) == 2
    assert events[0].event_type == "session.started"
    assert events[1].event_type == "mock.audio.prompt"


@pytest.mark.asyncio
async def test_repository_clear():
    """Verify clear empties all data."""
    repo = InMemorySessionRepository()
    now = datetime.now(timezone.utc)
    session = Session(
        session_id="sess-004",
        user_id="user-004",
        state=SessionState.ACTIVE,
        created_at=now,
        updated_at=now,
    )
    await repo.create(session)
    assert len(await repo.list_all()) == 1

    await repo.clear()
    assert len(await repo.list_all()) == 0

import asyncio


@pytest.mark.asyncio
async def test_concurrent_session_creation():
    """Concurrent session creation should preserve every session."""
    repo = InMemorySessionRepository()
    now = datetime.now(timezone.utc)

    sessions = [
        Session(
            session_id=f"concurrent-{i}",
            user_id=f"user-{i}",
            state=SessionState.ACTIVE,
            created_at=now,
            updated_at=now,
        )
        for i in range(50)
    ]

    await asyncio.wait_for(
        asyncio.gather(*(repo.create(session) for session in sessions)),
        timeout=5,
    )

    stored = await repo.list_all()
    assert len(stored) == 50
    assert {s.session_id for s in stored} == {
        f"concurrent-{i}" for i in range(50)
    }


@pytest.mark.asyncio
async def test_concurrent_events_keep_session_sequence_isolated():
    """Concurrent events should retain independent session sequences."""
    repo = InMemorySessionRepository()
    now = datetime.now(timezone.utc)

    async def add_events(session_id):
        events = [
            SessionEvent(
                session_id=session_id,
                event_type="concurrent.test",
                payload={"index": i},
                timestamp=now,
            )
            for i in range(25)
        ]
        return await asyncio.gather(
            *(repo.add_event(session_id, event) for event in events)
        )

    results = await asyncio.wait_for(
        asyncio.gather(
            add_events("session-A"),
            add_events("session-B"),
        ),
        timeout=5,
    )

    for session_id, inserted in zip(
        ("session-A", "session-B"), results
    ):
        stored = await repo.get_events(session_id)
        assert len(stored) == 25
        assert all(event.session_id == session_id for event in stored)
        assert sorted(event.sequence_number for event in inserted) == list(
            range(1, 26)
        )


@pytest.mark.asyncio
async def test_concurrent_session_subscribers_do_not_receive_other_events():
    """Subscribers should receive only events from their own session."""
    repo = InMemorySessionRepository()

    _, queue_a = await repo.subscribe_and_replay("session-A")
    _, queue_b = await repo.subscribe_and_replay("session-B")

    try:
        now = datetime.now(timezone.utc)

        await asyncio.wait_for(
            asyncio.gather(
                repo.add_event(
                    "session-A",
                    SessionEvent(
                        session_id="session-A",
                        event_type="test.event",
                        payload={"owner": "A"},
                        timestamp=now,
                    ),
                ),
                repo.add_event(
                    "session-B",
                    SessionEvent(
                        session_id="session-B",
                        event_type="test.event",
                        payload={"owner": "B"},
                        timestamp=now,
                    ),
                ),
            ),
            timeout=5,
        )

        event_a = await asyncio.wait_for(queue_a.get(), timeout=1)
        event_b = await asyncio.wait_for(queue_b.get(), timeout=1)

        assert event_a.session_id == "session-A"
        assert event_a.payload["owner"] == "A"
        assert event_b.session_id == "session-B"
        assert event_b.payload["owner"] == "B"

        assert queue_a.empty()
        assert queue_b.empty()

    finally:
        await repo.unsubscribe_events("session-A", queue_a)
        await repo.unsubscribe_events("session-B", queue_b)
