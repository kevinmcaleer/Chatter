"""Connect GitHub to a kevsrobots account, so one sign-in covers both.

Someone connects GitHub once, here. After that Snakie, signed in with "Sign in with kevsrobots" (app/oauth.py), asks
for a GitHub key when it needs one and never shows a second sign-in.

- The long-lived half (GitHub's refresh token) never leaves this server. Both halves are stored encrypted with
  GITHUB_LINK_KEY, which lives in the environment, not in the database.
- Snakie gets GitHub's access token, which stops working after 8 hours.
- Accounts are never matched by email or username: the person signs in to both, in one browser.

The feature is off, and says so at /github/available, until GITHUB_CLIENT_SECRET and GITHUB_LINK_KEY are set.
"""

import base64
import hashlib
import hmac
import logging
import os
import secrets
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from fastapi import APIRouter, Cookie, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import BigInteger, Column
from sqlalchemy.exc import IntegrityError
from sqlmodel import Field, Session, SQLModel, select

from .auth import get_current_user, get_optional_user, sanitize_return_to
from .database import get_session
from .models import User
from .suite import accounts_url, redirect_to_accounts
from .utils import create_access_token, decode_access_token

router = APIRouter()
log = logging.getLogger(__name__)

# The GitHub OAuth app Snakie already uses (public). GITHUB_CLIENT_ID overrides it, e.g. for a test app.
SNAKIE_GITHUB_CLIENT_ID = "Ov23liG6eIhOo4IoN8MZ"
# public_repo: fork, push a branch, open a pull request. offline_access: an 8-hour token plus a refresh token.
GITHUB_SCOPES = "public_repo offline_access"
AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"
API_URL = "https://api.github.com"
STATE_COOKIE = "github_connect"
STATE_LIFETIME = timedelta(minutes=10)
# Hand out the stored token until this close to its end. Refreshing ends the previous token on GitHub's side, so
# doing it rarely keeps a person's other computers working.
REFRESH_MARGIN = timedelta(minutes=30)
# An app saying its token was turned down can force a refresh, but not more often than this.
FORCED_REFRESH_GAP = timedelta(seconds=60)
DEFAULT_RETURN = "https://www.kevsrobots.com/account"


class GitHubLink(SQLModel, table=True):
    """One GitHub account connected to one kevsrobots account (migration 023)."""

    __tablename__ = "github_links"

    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", primary_key=True)
    github_id: int = Field(sa_column=Column(BigInteger, nullable=False, unique=True))
    login: str = Field(max_length=100)
    access_token_enc: str
    refresh_token_enc: Optional[str] = None
    access_expires_at: Optional[datetime] = None  # None: GitHub gave a token that doesn't expire
    refreshed_at: datetime = Field(default_factory=datetime.utcnow)
    show_on_profile: bool = Field(default=False)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    last_used_at: Optional[datetime] = None


class GitHubError(Exception):
    """GitHub couldn't be reached, or said something unexpected. Worth trying again."""


class GitHubRefused(Exception):
    """GitHub turned the code or token down for good."""


# --- Settings and encryption --------------------------------------------------


def client_id() -> str:
    return os.getenv("GITHUB_CLIENT_ID", "").strip() or SNAKIE_GITHUB_CLIENT_ID


def client_secret() -> str:
    return os.getenv("GITHUB_CLIENT_SECRET", "").strip()


def cipher() -> Optional[MultiFernet]:
    """GITHUB_LINK_KEY is one Fernet key, or several separated by commas: the first encrypts, all decrypt."""
    keys = [k.strip() for k in os.getenv("GITHUB_LINK_KEY", "").split(",") if k.strip()]
    try:
        return MultiFernet([Fernet(k) for k in keys]) if keys else None
    except ValueError:
        log.error("GITHUB_LINK_KEY isn't a valid Fernet key, so Connect GitHub is off")
        return None


def is_available() -> bool:
    return bool(client_secret() and cipher())


def encrypt(value: str) -> str:
    return cipher().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    return cipher().decrypt(value.encode()).decode()


# --- Talking to GitHub ----------------------------------------------------------


def request_github(method: str, url: str, **kwargs) -> httpx.Response:
    headers = {"Accept": "application/json", "User-Agent": "kevsrobots-accounts", **kwargs.pop("headers", {})}
    try:
        return httpx.request(method, url, headers=headers, timeout=10, **kwargs)
    except httpx.HTTPError as error:
        raise GitHubError(type(error).__name__) from None  # never log the request: it can carry a token


def token_request(fields: dict) -> dict:
    response = request_github("POST", TOKEN_URL, data={
        "client_id": client_id(), "client_secret": client_secret(), **fields,
    })
    if response.status_code >= 500 or response.status_code == 429:
        raise GitHubError(f"token endpoint answered {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        raise GitHubError("token endpoint didn't answer in JSON") from None
    if data.get("access_token"):
        return data
    if data.get("error") in ("bad_refresh_token", "bad_verification_code"):
        raise GitHubRefused(data["error"])
    # incorrect_client_credentials and friends are our mistake: don't drop anyone's connection over them.
    log.error("GitHub token request failed: %s", data.get("error"))
    raise GitHubError(str(data.get("error")))


def github_account(access_token: str) -> dict:
    response = request_github("GET", f"{API_URL}/user", headers={"Authorization": f"Bearer {access_token}"})
    if response.status_code != 200:
        raise GitHubError(f"/user answered {response.status_code}")
    return response.json()


def revoke_at_github(access_token: str, everywhere: bool = False) -> None:
    """End one token, or with everywhere the person's whole approval of the app. Best effort."""
    kind = "grant" if everywhere else "token"
    try:
        request_github("DELETE", f"{API_URL}/applications/{client_id()}/{kind}",
                       auth=(client_id(), client_secret()), json={"access_token": access_token})
    except GitHubError:
        log.warning("Couldn't reach GitHub to end a connection")


# --- The stored connection --------------------------------------------------------


def get_link(session: Session, user: User) -> Optional[GitHubLink]:
    return session.get(GitHubLink, user.id)


def store_tokens(link: GitHubLink, data: dict) -> None:
    now = datetime.utcnow()
    link.access_token_enc = encrypt(data["access_token"])
    link.refresh_token_enc = encrypt(data["refresh_token"]) if data.get("refresh_token") else None
    link.access_expires_at = now + timedelta(seconds=int(data["expires_in"])) if data.get("expires_in") else None
    link.refreshed_at = now


def needs_refresh(link: GitHubLink, rejected: bool) -> bool:
    now = datetime.utcnow()
    if link.access_expires_at and link.access_expires_at - REFRESH_MARGIN <= now:
        return True
    return rejected and link.refreshed_at + FORCED_REFRESH_GAP <= now


def fresh_access_token(session: Session, user: User, rejected: bool = False) -> Optional[str]:
    """A working GitHub token for this person, or None when they aren't connected (any more).

    A refresh token works once, and several Chatter instances share the database, so the row is locked while one
    of them refreshes it."""
    link = session.exec(
        select(GitHubLink).where(GitHubLink.user_id == user.id).with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if not link:
        return None
    try:
        if needs_refresh(link, rejected):
            if not link.refresh_token_enc:
                raise GitHubRefused("no refresh token")
            store_tokens(link, token_request({
                "grant_type": "refresh_token", "refresh_token": decrypt(link.refresh_token_enc),
            }))
        token = decrypt(link.access_token_enc)
    except (GitHubRefused, InvalidToken):
        # Removed on GitHub, unused for six months, or encrypted with a key we no longer have: connect again.
        session.delete(link)
        session.commit()
        return None
    except GitHubError:
        session.rollback()  # lets the lock go
        raise
    link.last_used_at = datetime.utcnow()
    session.add(link)
    session.commit()
    return token


def disconnect(session: Session, user: User) -> None:
    """Forget the connection and end Snakie's access to that GitHub account everywhere."""
    link = get_link(session, user)
    if not link:
        return
    token = None
    try:
        # GitHub needs a live token to end the approval
        token = fresh_access_token(session, user) if is_available() else None
    except GitHubError:
        log.warning("Couldn't refresh a GitHub token before disconnecting")
    link = get_link(session, user)
    if link:
        session.delete(link)
        session.commit()
    if token:
        revoke_at_github(token, everywhere=True)


def describe(link: Optional[GitHubLink]) -> dict:
    """What the account page shows."""
    if not link:
        return {"available": is_available(), "connected": False}
    return {
        "available": is_available(),
        "connected": True,
        "login": link.login,
        "avatar": f"https://avatars.githubusercontent.com/u/{link.github_id}?s=96",
        "connected_at": link.created_at.isoformat() + "Z",
        "last_used_at": link.last_used_at.isoformat() + "Z" if link.last_used_at else None,
        "show_on_profile": link.show_on_profile,
    }


# --- Connecting, in the browser -----------------------------------------------------


def callback_url(request: Request) -> str:
    base = accounts_url() or str(request.base_url).rstrip("/")
    return f"{base}/github/callback"


def with_result(url: str, result: str) -> str:
    """Add github=<result> to the address someone goes back to, replacing an earlier one."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "github"]
    query.append(("github", result))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def go_back(return_to: Optional[str], result: str) -> RedirectResponse:
    response = RedirectResponse(with_result(sanitize_return_to(return_to) or DEFAULT_RETURN, result), status_code=303)
    response.delete_cookie(STATE_COOKIE, path="/github")
    return response


@router.get("/github/connect")
def connect(
    request: Request,
    return_to: Optional[str] = None,
    pick: bool = False,
    user: Optional[User] = Depends(get_optional_user),
):
    """Send someone to GitHub to approve the connection. pick=1 asks GitHub to offer another account."""
    moved = redirect_to_accounts(request)
    if moved:
        return moved
    if not is_available():
        return go_back(return_to, "unavailable")
    if not user:
        here = f"{request.url.path}?{request.url.query}" if request.url.query else request.url.path
        return RedirectResponse("/login?" + urlencode({"return_to": here}), status_code=303)

    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = {
        "client_id": client_id(),
        "redirect_uri": callback_url(request),
        "scope": GITHUB_SCOPES,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if pick:
        query["prompt"] = "select_account"
    response = RedirectResponse(f"{AUTHORIZE_URL}?{urlencode(query)}", status_code=303)
    # Ties the answer to this browser and this account, so nobody can finish a connection someone else started.
    pending = create_access_token({
        "purpose": "github_connect", "uid": user.id, "state": state, "verifier": verifier,
        "return_to": sanitize_return_to(return_to),
    }, expires_delta=STATE_LIFETIME)
    response.set_cookie(STATE_COOKIE, pending, max_age=int(STATE_LIFETIME.total_seconds()), path="/github",
                        httponly=True, samesite="lax", secure=os.getenv("ENVIRONMENT") == "production")
    return response


@router.get("/github/callback")
def callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    pending_cookie: Optional[str] = Cookie(default=None, alias=STATE_COOKIE),
    session: Session = Depends(get_session),
    user: Optional[User] = Depends(get_optional_user),
):
    pending = decode_access_token(pending_cookie) if pending_cookie else None
    if (not pending or pending.get("purpose") != "github_connect" or not user or pending.get("uid") != user.id
            or not state or not hmac.compare_digest(state.encode(), pending["state"].encode())):
        return go_back(None, "expired")
    return_to = pending.get("return_to")
    if error or not code:
        return go_back(return_to, "cancelled" if error == "access_denied" else "failed")
    try:
        data = token_request({"code": code, "redirect_uri": callback_url(request),
                              "code_verifier": pending["verifier"]})
        account = github_account(data["access_token"])
    except (GitHubError, GitHubRefused):
        return go_back(return_to, "failed")
    return go_back(return_to, save_link(session, user, account, data))


def save_link(session: Session, user: User, account: dict, data: dict) -> str:
    """Store a new connection. "taken" when that GitHub account belongs to another kevsrobots account."""
    owner = session.exec(select(GitHubLink).where(GitHubLink.github_id == account["id"])).first()
    if owner and owner.user_id != user.id:
        revoke_at_github(data["access_token"])
        return "taken"
    link = get_link(session, user)
    if not link:
        link = GitHubLink(user_id=user.id, github_id=account["id"], login=account["login"], access_token_enc="")
    elif link.github_id != account["id"]:
        # A different GitHub account: it starts private again.
        link.github_id, link.show_on_profile, link.created_at = account["id"], False, datetime.utcnow()
    link.login = account["login"]
    store_tokens(link, data)
    session.add(link)
    try:
        session.commit()
    except IntegrityError:  # someone else connected it in the same moment
        session.rollback()
        revoke_at_github(data["access_token"])
        return "taken"
    return "connected"


# --- For the account and profile pages ------------------------------------------------


class GitHubSettings(BaseModel):
    show_on_profile: bool


@router.get("/github/available")
def available():
    """Is Connect GitHub switched on here? Public: Snakie asks before offering it."""
    return {"available": is_available()}


@router.get("/api/me/github")
def my_github(session: Session = Depends(get_session), user: User = Depends(get_current_user)):
    return describe(get_link(session, user))


@router.patch("/api/me/github")
def update_my_github(body: GitHubSettings, session: Session = Depends(get_session),
                     user: User = Depends(get_current_user)):
    link = get_link(session, user)
    if not link:
        raise HTTPException(status_code=404, detail="Connect GitHub first")
    link.show_on_profile = body.show_on_profile
    session.add(link)
    session.commit()
    return describe(link)


@router.delete("/api/me/github")
def disconnect_my_github(session: Session = Depends(get_session), user: User = Depends(get_current_user)):
    disconnect(session, user)
    return describe(None)


@router.post("/account/github/disconnect")
def disconnect_form(session: Session = Depends(get_session), user: User = Depends(get_current_user)):
    disconnect(session, user)
    return RedirectResponse("/account#github", status_code=303)


@router.get("/github/profile/{username}")
def public_github(username: str, session: Session = Depends(get_session)):
    """The GitHub account on a public profile. null unless its owner chose to show it."""
    owner = session.exec(select(User).where(User.username == username)).first()
    link = get_link(session, owner) if owner and owner.status == "active" else None
    if not link or not link.show_on_profile:
        return {"login": None, "url": None}
    return {"login": link.login, "url": f"https://github.com/{link.login}"}


# --- For Snakie --------------------------------------------------------------------------


def token_response(session: Session, user: User, rejected: bool) -> JSONResponse:
    if not is_available():
        raise HTTPException(status_code=503, detail="Connect GitHub isn't switched on")
    try:
        token = fresh_access_token(session, user, rejected)
    except GitHubError:
        raise HTTPException(status_code=503, detail="Couldn't reach GitHub. Try again in a moment.")
    if not token:
        raise HTTPException(status_code=404, detail="GitHub isn't connected to this kevsrobots account")
    link = get_link(session, user)
    left = (link.access_expires_at - datetime.utcnow()).total_seconds() if link.access_expires_at else None
    return JSONResponse(
        {"access_token": token, "expires_in": int(left) if left is not None else None, "login": link.login},
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )
