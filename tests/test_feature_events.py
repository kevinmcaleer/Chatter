"""Feature usage events: recording them from the apps and Kev's per-app summary."""
import json
import os
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool

os.environ["TESTING"] = "true"

from app.database import get_session  # noqa: E402
from app.main import app  # noqa: E402
from app.models import FeatureEvent, User  # noqa: E402
from app.utils import create_access_token, hash_password  # noqa: E402


@pytest.fixture(name="session")
def session_fixture():
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine, tables=[User.__table__, FeatureEvent.__table__])
    with Session(engine) as session:
        yield session


@pytest.fixture(name="client")
def client_fixture(session: Session):
    app.dependency_overrides[get_session] = lambda: session
    yield TestClient(app)
    app.dependency_overrides.clear()


def _user(session: Session, username: str, admin: bool = False) -> User:
    user = User(
        username=username, firstname=username.title(), lastname="Maker", email=f"{username}@example.com",
        hashed_password=hash_password("TestPass123"), type=1 if admin else 0,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def _auth(username: str, **claims) -> dict:
    return {"Authorization": f"Bearer {create_access_token({'sub': username, **claims})}"}


def _send(client: TestClient, events: list, headers: dict = None, visitor: str = "v-1"):
    body = {"visitor_id": visitor, "session_id": "s-1", "events": events}
    return client.post("/analytics/events", json=body, headers=headers or {})


def test_anonymous_events_are_stored_without_an_ip(client, session):
    response = _send(client, [{"app": "bettercad", "event": "app.open", "path": "/"},
                              {"app": "bettercad", "event": "export.stl", "props": {"parts": 3}}])

    assert response.status_code == 202
    assert response.json() == {"stored": 2}
    rows = session.exec(select(FeatureEvent).order_by(FeatureEvent.id)).all()
    assert [(r.app, r.event, r.visitor_id, r.user_id) for r in rows] == [
        ("bettercad", "app.open", "v-1", None), ("bettercad", "export.stl", "v-1", None)]
    assert rows[1].props == {"parts": 3}
    assert not hasattr(rows[0], "ip_address")


def test_signed_in_events_carry_the_user(client, session):
    maker = _user(session, "maker")

    _send(client, [{"app": "projects", "event": "project.created"}], headers=_auth("maker"))

    assert session.exec(select(FeatureEvent)).one().user_id == maker.id


def test_app_tokens_label_events_too(client, session):
    maker = _user(session, "maker")

    _send(client, [{"app": "snakie", "event": "code.run"}], headers=_auth("maker", client_id="snakie", gid=1))

    assert session.exec(select(FeatureEvent)).one().user_id == maker.id


def test_single_purpose_tokens_are_ignored(client, session):
    _user(session, "maker")

    _send(client, [{"app": "snakie", "event": "code.run"}], headers=_auth("maker", purpose="reset"))

    assert session.exec(select(FeatureEvent)).one().user_id is None


def test_a_beacon_body_sent_as_text_is_read_as_json(client, session):
    body = json.dumps({"events": [{"app": "learn", "event": "lesson.complete"}]})

    response = client.post("/analytics/events", content=body, headers={"Content-Type": "text/plain"})

    assert response.status_code == 202
    assert session.exec(select(FeatureEvent)).one().event == "lesson.complete"


@pytest.mark.parametrize("events", [
    [],
    [{"app": "minecraft", "event": "app.open"}],
    [{"app": "snakie", "event": "Has Spaces"}],
    [{"app": "snakie", "event": "code.run", "props": {"code": "x" * 3000}}],
    [{"app": "snakie", "event": "code.run"}] * 26,
])
def test_bad_batches_are_refused(client, session, events):
    assert _send(client, events).status_code == 422
    assert session.exec(select(FeatureEvent)).all() == []


def test_malformed_json_is_refused(client):
    response = client.post("/analytics/events", content="{not json", headers={"Content-Type": "text/plain"})

    assert response.status_code == 422


def _event(session: Session, app_name: str, event: str, *, user: User = None, visitor: str = None,
           days_ago: float = 0, internal: bool = False):
    session.add(FeatureEvent(app=app_name, event=event, user_id=user.id if user else None, visitor_id=visitor,
                             occurred_at=datetime.utcnow() - timedelta(days=days_ago), internal=internal))
    session.commit()


@pytest.fixture(name="usage")
def usage_fixture(session: Session):
    kev = _user(session, "kev", admin=True)
    maker = _user(session, "maker")
    _event(session, "snakie", "code.run", user=maker, visitor="v-maker")
    _event(session, "snakie", "code.run", user=maker, visitor="v-maker")
    _event(session, "snakie", "code.run", visitor="v-anon")
    _event(session, "snakie", "board.connect", visitor="v-anon")
    _event(session, "bettercad", "app.open", visitor="v-anon", days_ago=1)
    _event(session, "bettercad", "app.open", visitor="v-old", days_ago=60)
    _event(session, "projects", "project.created", user=kev, internal=True)
    return kev


def test_summary_counts_events_and_people_per_app(client, usage):
    summary = client.get("/analytics/features", headers=_auth("kev")).json()

    assert summary["days"] == 30
    apps = {a["app"]: a for a in summary["apps"]}
    assert set(apps) == {"snakie", "bettercad"}
    assert (apps["snakie"]["events"], apps["snakie"]["people"], apps["snakie"]["signed_in"]) == (4, 2, 1)
    assert apps["snakie"]["top_events"][0] == {"event": "code.run", "count": 3, "people": 2}
    assert (apps["bettercad"]["events"], apps["bettercad"]["people"]) == (1, 1)
    assert {(d["app"], d["people"]) for d in summary["daily"]} == {("snakie", 2), ("bettercad", 1)}


def test_summary_can_include_internal_events_and_a_longer_window(client, usage):
    summary = client.get("/analytics/features?days=90&include_internal=true", headers=_auth("kev")).json()

    apps = {a["app"]: a for a in summary["apps"]}
    assert apps["projects"]["events"] == 1
    assert apps["bettercad"]["people"] == 2


def test_summary_is_for_admins_only(client, usage):
    assert client.get("/analytics/features").status_code == 401
    assert client.get("/analytics/features", headers=_auth("maker")).status_code == 403
