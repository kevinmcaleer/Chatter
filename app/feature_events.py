"""Feature usage across the kevsrobots suite: what people do in Learn, Projects, BetterCAD and Snakie.

Apps send small batches of named events to POST /analytics/events. Kev reads them back, summed per app, from
GET /analytics/features (admins only). No IP address is stored: an address in excluded_ips only marks the event
as internal so the summary can leave Kev's own clicks out.
"""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import ValidationError
from sqlalchemy import String, cast, func, text
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from .auth import get_current_admin
from .database import get_session
from .models import FeatureEvent, User
from .schemas import (
    FeatureAppUsage,
    FeatureDailyPoint,
    FeatureEventBatch,
    FeatureEventCount,
    FeatureUsageSummary,
)
from .utils import decode_access_token

router = APIRouter()

IS_EXCLUDED_IP_SQL = text((Path(__file__).parent / "sql" / "is_excluded_ip.sql").read_text())
TOP_EVENTS_PER_APP = 10


def bearer_token(request: Request) -> Optional[str]:
    header = request.headers.get("authorization", "")
    cookie = request.cookies.get("access_token", "")
    for value in (header, cookie):
        if value.startswith("Bearer "):
            return value[7:]
    return None


def signed_in_user_id(request: Request, session: Session) -> Optional[int]:
    """Who sent the events, if they're signed in. App tokens count too: this only labels the events."""
    token = bearer_token(request)
    payload = decode_access_token(token) if token else None
    username = (payload or {}).get("sub")
    if not username or "purpose" in payload:
        return None
    return session.exec(select(User.id).where(User.username == username)).first()


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    return forwarded.split(",")[0].strip() or (request.client.host if request.client else "")


def is_internal(ip: str, session: Session) -> bool:
    try:
        return bool(session.execute(IS_EXCLUDED_IP_SQL, {"ip": ip}).scalar())
    except SQLAlchemyError:  # no excluded_ips table (a fresh or test database)
        session.rollback()
        return False


async def read_batch(request: Request) -> FeatureEventBatch:
    """The body is JSON whatever its content type, so navigator.sendBeacon (text/plain) works without a preflight."""
    try:
        return FeatureEventBatch.model_validate_json(await request.body())
    except ValidationError as error:
        raise HTTPException(status_code=422, detail=error.errors(include_url=False, include_context=False, include_input=False))


@router.post("/events", status_code=202)
async def record_events(request: Request, session: Session = Depends(get_session)):
    """Store a batch of up to 25 feature events. No sign-in needed."""
    batch = await read_batch(request)
    user_id = signed_in_user_id(request, session)
    internal = is_internal(client_ip(request), session)
    for event in batch.events:
        session.add(FeatureEvent(
            app=event.app,
            event=event.event,
            path=event.path,
            props=event.props,
            user_id=user_id,
            visitor_id=batch.visitor_id,
            session_id=batch.session_id,
            internal=internal,
        ))
    session.commit()
    return {"stored": len(batch.events)}


def person_key():
    """One person: their account if signed in, otherwise the browser's visitor id."""
    return func.coalesce(cast(FeatureEvent.user_id, String), FeatureEvent.visitor_id)


def events_since(since: datetime, include_internal: bool):
    conditions = [FeatureEvent.occurred_at >= since]
    if not include_internal:
        conditions.append(FeatureEvent.internal == False)  # noqa: E712 (SQL comparison)
    return conditions


def app_totals(session: Session, conditions: list) -> list:
    query = (
        select(
            FeatureEvent.app,
            func.count(),
            func.count(func.distinct(person_key())),
            func.count(func.distinct(FeatureEvent.user_id)),
        )
        .where(*conditions)
        .group_by(FeatureEvent.app)
        .order_by(func.count().desc())
    )
    return session.exec(query).all()


def top_events(session: Session, conditions: list, app: str) -> list[FeatureEventCount]:
    query = (
        select(FeatureEvent.event, func.count(), func.count(func.distinct(person_key())))
        .where(*conditions, FeatureEvent.app == app)
        .group_by(FeatureEvent.event)
        .order_by(func.count().desc())
        .limit(TOP_EVENTS_PER_APP)
    )
    return [FeatureEventCount(event=event, count=count, people=people)
            for event, count, people in session.exec(query).all()]


def daily_people(session: Session, conditions: list) -> list[FeatureDailyPoint]:
    day = func.date(FeatureEvent.occurred_at)
    query = (
        select(day, FeatureEvent.app, func.count(func.distinct(person_key())))
        .where(*conditions)
        .group_by(day, FeatureEvent.app)
        .order_by(day, FeatureEvent.app)
    )
    return [FeatureDailyPoint(date=str(date), app=app, people=people)
            for date, app, people in session.exec(query).all()]


@router.get("/features", response_model=FeatureUsageSummary)
def feature_usage(
    days: int = Query(default=30, ge=1, le=365),
    include_internal: bool = False,
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin),
):
    """How much each app is used: events, people, signed-in people, top events and people per day."""
    since = datetime.utcnow() - timedelta(days=days)
    conditions = events_since(since, include_internal)
    apps = [
        FeatureAppUsage(app=app, events=events, people=people, signed_in=signed_in,
                        top_events=top_events(session, conditions, app))
        for app, events, people, signed_in in app_totals(session, conditions)
    ]
    return FeatureUsageSummary(days=days, since=since, apps=apps, daily=daily_people(session, conditions))
