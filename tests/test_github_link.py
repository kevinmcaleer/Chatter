"""Connect GitHub to a kevsrobots account (app/github_link.py), against a pretend GitHub."""
import os
from datetime import datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from sqlmodel import select

from app import github_link
from app.github_link import GitHubError, GitHubLink, encrypt, with_result
from app.models import User
from app.oauth import seed_clients
from app.oauth_models import OAuthClient
from app.utils import hash_password
from tests.test_oauth import (  # noqa: F401  (fixtures)
    DESKTOP, authorize_params, client_fixture, exchange, get_code, pkce, query_of, session_fixture, sign_in,
    user_fixture,
)

ALL = "profile projects:read projects:write github"


class Answer:
    def __init__(self, data, status_code=200):
        self.data, self.status_code = data, status_code

    def json(self):
        return self.data


class FakeGitHub:
    """Numbers its tokens, so a test can see which one it got. Each refresh token works once."""

    def __init__(self):
        self.count, self.live_refresh, self.revoked, self.down = 0, None, [], False
        self.account = {"id": 5_000_000_001, "login": "sam-makes"}
        self.expiring = True

    def __call__(self, method, url, **kwargs):
        if self.down:
            raise GitHubError("down")
        if url == github_link.TOKEN_URL:
            return self.token(kwargs["data"])
        if url.endswith("/user"):
            return Answer(self.account)
        assert method == "DELETE" and kwargs["auth"] == (github_link.client_id(), "shh")
        self.revoked.append((url.rsplit("/", 1)[1], kwargs["json"]["access_token"]))
        return Answer({}, 204)

    def token(self, data):
        assert data["client_secret"] == "shh"
        if data.get("grant_type") == "refresh_token" and data["refresh_token"] != self.live_refresh:
            return Answer({"error": "bad_refresh_token"})
        if data.get("code") == "bad":
            return Answer({"error": "bad_verification_code"})
        self.count += 1
        self.live_refresh = f"refresh-{self.count}"
        answer = {"access_token": f"access-{self.count}"}
        if self.expiring:
            answer.update(refresh_token=self.live_refresh, expires_in=28800)
        return Answer(answer)


@pytest.fixture(name="github")
def github_fixture(monkeypatch):
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "shh")
    monkeypatch.setenv("GITHUB_LINK_KEY", Fernet.generate_key().decode())
    fake = FakeGitHub()
    monkeypatch.setattr(github_link, "request_github", fake)
    return fake


def connect(client, return_to="/account", code="good"):
    """Go to GitHub and come back. Returns the last redirect's address."""
    start = client.get("/github/connect", params={"return_to": return_to})
    query = query_of(start)
    assert start.headers["location"].startswith("https://github.com/login/oauth/authorize?")
    return client.get("/github/callback", params={"code": code, "state": query["state"]}).headers["location"]


def app_token(client, user, scope=ALL):
    code, verifier = get_code(client, user, scope=scope)
    return exchange(client, code, verifier).json()["access_token"]


def ask(client, token, **data):
    client.cookies.clear()
    return client.post("/github/token", data=data, headers={"Authorization": f"Bearer {token}"})


# --- Connecting ------------------------------------------------------------------------------------------------------

def test_connect_stores_encrypted_tokens(client, session, user, github):
    sign_in(client, user)
    start = client.get("/github/connect", params={"pick": 1})
    query = query_of(start)
    assert query["scope"] == "public_repo offline_access"
    assert query["code_challenge_method"] == "S256" and query["prompt"] == "select_account"
    assert query["redirect_uri"].endswith("/github/callback")
    assert "httponly" in start.headers["set-cookie"].lower()

    assert connect(client) == "/account?github=connected"
    link = session.get(GitHubLink, user.id)
    assert link.login == "sam-makes" and link.show_on_profile is False
    assert "access-1" not in link.access_token_enc and "refresh-1" not in link.refresh_token_enc
    assert github_link.decrypt(link.refresh_token_enc) == "refresh-1"
    me = client.get("/api/me/github").json()
    assert me["connected"] and me["login"] == "sam-makes" and "access" not in str(me)


def test_connect_signs_in_first(client, github):
    location = client.get("/github/connect", params={"return_to": "/account"}).headers["location"]
    assert location == "/login?return_to=%2Fgithub%2Fconnect%3Freturn_to%3D%252Faccount"


def test_connect_never_leaves_kevsrobots(client, user, github):
    sign_in(client, user)
    assert connect(client, "https://evil.example/x").startswith("https://www.kevsrobots.com/account?")


def test_with_result_replaces_the_last_one():
    assert with_result("https://a.example/x?b=1&github=failed#c", "connected") == \
        "https://a.example/x?b=1&github=connected#c"


def test_off_without_settings(client, user, monkeypatch):
    monkeypatch.delenv("GITHUB_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("GITHUB_LINK_KEY", "not a key")
    assert client.get("/github/available").json() == {"available": False}
    sign_in(client, user)
    assert query_of(client.get("/github/connect"))["github"] == "unavailable"
    assert "Connect GitHub" not in client.get("/account").text


@pytest.mark.parametrize("params, result", [
    ({"error": "access_denied"}, "cancelled"),
    ({"error": "other"}, "failed"),
    ({"code": "bad"}, "failed"),
])
def test_callback_that_didnt_work(client, session, user, github, params, result):
    sign_in(client, user)
    state = query_of(client.get("/github/connect", params={"return_to": "/account"}))["state"]
    location = client.get("/github/callback", params={"state": state, **params}).headers["location"]
    assert location == f"/account?github={result}"
    assert not session.exec(select(GitHubLink)).first()


def test_callback_needs_the_browser_that_started(client, session, user, github):
    """A link made by someone else can't connect a visitor's GitHub to that someone's account."""
    sign_in(client, user)
    state = query_of(client.get("/github/connect"))["state"]
    assert "github=expired" in client.get("/github/callback", params={"code": "x", "state": "é"}).headers["location"]
    state = query_of(client.get("/github/connect"))["state"]
    other = add_user(session, "other")
    sign_in(client, other)
    assert "github=expired" in client.get("/github/callback", params={"code": "x", "state": state}).headers["location"]
    client.cookies.clear()
    sign_in(client, other)
    assert "github=expired" in client.get("/github/callback", params={"code": "x", "state": state}).headers["location"]
    assert not session.exec(select(GitHubLink)).first()


def add_user(session, name):
    other = User(username=name, firstname="O", lastname="T", email=f"{name}@example.com",
                 hashed_password=hash_password("Pass1234"), status="active", type=0)
    session.add(other)
    session.commit()
    session.refresh(other)
    return other


def test_github_account_belongs_to_one_person(client, session, user, github):
    sign_in(client, user)
    connect(client)
    other = add_user(session, "other")
    client.cookies.clear()
    sign_in(client, other)
    assert connect(client) == "/account?github=taken"
    assert session.get(GitHubLink, other.id) is None
    # Only the new token ends: ending the approval would cut off the account that has it.
    assert github.revoked == [("token", "access-2")]


def test_switching_accounts_goes_private_again(client, session, user, github):
    sign_in(client, user)
    connect(client)
    client.patch("/api/me/github", json={"show_on_profile": True})
    github.account = {"id": 7, "login": "sam-work"}
    connect(client)
    me = client.get("/api/me/github").json()
    assert me["login"] == "sam-work" and me["show_on_profile"] is False


# --- Settings, profile, disconnecting -----------------------------------------------------------------------------------

def test_profile_is_opt_in(client, session, user, github):
    sign_in(client, user)
    assert client.patch("/api/me/github", json={"show_on_profile": True}).status_code == 404
    connect(client)
    nobody = {"login": None, "url": None}
    assert client.get("/github/profile/maker").json() == nobody
    client.patch("/api/me/github", json={"show_on_profile": True})
    assert client.get("/github/profile/maker").json() == {"login": "sam-makes", "url": "https://github.com/sam-makes"}
    assert client.get("/github/profile/missing").json() == nobody
    user.status = "inactive"
    session.add(user)
    session.commit()
    assert client.get("/github/profile/maker").json() == nobody


def test_disconnect_ends_the_approval(client, session, user, github):
    sign_in(client, user)
    connect(client)
    assert "sam-makes" in client.get("/account").text
    assert client.delete("/api/me/github").json() == {"available": True, "connected": False}
    assert github.revoked == [("grant", "access-1")]
    assert client.post("/account/github/disconnect").headers["location"] == "/account#github"
    assert "Connect GitHub" in client.get("/account").text


def test_disconnect_works_when_github_is_down(client, session, user, github):
    sign_in(client, user)
    connect(client)
    expire(session, user)
    github.down = True
    assert client.delete("/api/me/github").status_code == 200
    assert session.get(GitHubLink, user.id) is None


def test_deleting_the_account_ends_the_approval(client, session, user, github, monkeypatch):
    # Really deleting the user needs every table, and projects can't be created on SQLite (see test_oauth.py).
    delete, deleted = session.delete, []
    monkeypatch.setattr(session, "delete", lambda row: deleted.append(row) if isinstance(row, User) else delete(row))
    sign_in(client, user)
    connect(client)
    assert client.delete("/api/me").status_code == 200
    assert deleted == [user] and session.get(GitHubLink, user.id) is None
    assert github.revoked == [("grant", "access-1")]


# --- Tokens for apps --------------------------------------------------------------------------------------------------------

def expire(session, user):
    link = session.get(GitHubLink, user.id)
    link.access_expires_at = datetime.utcnow() + timedelta(minutes=5)
    session.add(link)
    session.commit()


def test_app_gets_a_token(client, session, user, github):
    sign_in(client, user)
    connect(client)
    token = app_token(client, user)
    answer = ask(client, token)
    assert answer.json()["access_token"] == "access-1" and answer.json()["login"] == "sam-makes"
    assert 28000 < answer.json()["expires_in"] <= 28800
    assert answer.headers["cache-control"] == "no-store"
    assert "refresh" not in answer.text
    expire(session, user)
    assert ask(client, token).json()["access_token"] == "access-2"
    assert ask(client, token).json()["access_token"] == "access-2"
    assert client.get("/oauth/userinfo", headers={"Authorization": f"Bearer {token}"}).json()["github"] == "sam-makes"


def test_only_apps_with_the_scope(client, user, github):
    sign_in(client, user)
    connect(client)
    assert client.post("/github/token").status_code == 403  # signed in by cookie
    token = app_token(client, user, "profile")
    assert ask(client, token).status_code == 403
    assert client.get("/oauth/userinfo", headers={"Authorization": f"Bearer {token}"}).json()["github"] is None


def test_rejected_token_is_refreshed_but_not_in_a_loop(client, session, user, github):
    sign_in(client, user)
    connect(client)
    token = app_token(client, user)
    assert ask(client, token, rejected="true").json()["access_token"] == "access-1"  # seconds old: same one
    link = session.get(GitHubLink, user.id)
    link.refreshed_at = datetime.utcnow() - timedelta(minutes=2)
    session.add(link)
    session.commit()
    assert ask(client, token, rejected="true").json()["access_token"] == "access-2"


def test_removed_on_github_means_not_connected(client, session, user, github):
    sign_in(client, user)
    connect(client)
    token = app_token(client, user)
    expire(session, user)
    github.live_refresh = None
    assert ask(client, token).status_code == 404
    assert session.get(GitHubLink, user.id) is None


def test_github_down_keeps_the_connection(client, session, user, github):
    sign_in(client, user)
    connect(client)
    token = app_token(client, user)
    expire(session, user)
    github.down = True
    assert ask(client, token).status_code == 503
    github.down = False
    assert ask(client, token).json()["access_token"] == "access-2"


def test_token_without_an_end(client, user, github):
    github.expiring = False
    sign_in(client, user)
    connect(client)
    assert ask(client, app_token(client, user)).json()["expires_in"] is None


def test_key_rotation_and_a_lost_key(client, session, user, github, monkeypatch):
    old = os.environ["GITHUB_LINK_KEY"]
    sign_in(client, user)
    connect(client)
    token = app_token(client, user)
    new = Fernet.generate_key().decode()
    monkeypatch.setenv("GITHUB_LINK_KEY", f"{new},{old}")
    assert ask(client, token).status_code == 200
    monkeypatch.setenv("GITHUB_LINK_KEY", new)
    assert ask(client, token).status_code == 404


def test_our_own_bad_settings_dont_drop_people(github, monkeypatch):
    monkeypatch.setattr(github, "token", lambda data: Answer({"error": "incorrect_client_credentials"}))
    with pytest.raises(GitHubError):
        github_link.token_request({"grant_type": "refresh_token", "refresh_token": "x"})
    monkeypatch.setattr(github, "token", lambda data: Answer({}, 502))
    with pytest.raises(GitHubError):
        github_link.token_request({})


# --- On the way through "Sign in with kevsrobots" ----------------------------------------------------------------------------

def test_sign_in_connects_github_on_the_way(client, session, user, github):
    _, challenge = pkce()
    # As long as Snakie makes it: the whole address has to survive the trip through GitHub.
    params = authorize_params(challenge, DESKTOP, ALL, state="s" * 43, connect_github=1)
    sign_in(client, user)
    step = client.get("/oauth/authorize", params=params).headers["location"]
    assert step.startswith("/github/connect?")
    state = query_of(client.get(step))["state"]
    back = client.get("/github/callback", params={"code": "good", "state": state}).headers["location"]
    assert back.startswith("/oauth/authorize?") and "github=connected" in back
    assert "Use your connected GitHub account (sam-makes)" in client.get(back).text


@pytest.mark.parametrize("result, error", [
    ("cancelled", "access_denied"), ("taken", "github_taken"), ("failed", "github_failed"),
])
def test_sign_in_says_when_connecting_didnt_work(client, user, github, result, error):
    _, challenge = pkce()
    sign_in(client, user)
    params = authorize_params(challenge, scope=ALL, connect_github=1, github=result)
    assert query_of(client.get("/oauth/authorize", params=params))["error"] == error


def test_plain_sign_in_doesnt_ask_for_github(client, user, github):
    _, challenge = pkce()
    sign_in(client, user)
    assert client.get("/oauth/authorize", params=authorize_params(challenge, scope=ALL)).status_code == 200


def test_existing_snakie_client_gains_the_scope(session):
    row = session.exec(select(OAuthClient).where(OAuthClient.client_id == "snakie")).first()
    row.scopes = "profile extra"
    session.add(row)
    session.commit()
    seed_clients(session)
    session.commit()
    assert row.scopes == "profile extra projects:read projects:write github"
