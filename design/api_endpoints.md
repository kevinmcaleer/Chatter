# Account Management API Documentation

## Base URL
All endpoints are prefixed with `/accounts`

## Authentication
Most endpoints require authentication via Bearer token in either:
- `Authorization` header: `Bearer <token>`
- `access_token` cookie (HttpOnly)

Admin endpoints require the user to have `type = 1` (admin privileges).

---

## Public Endpoints

### Register New Account
**POST** `/accounts/register`

Create a new user account.

**Request Body:**
```json
{
  "username": "string (required)",
  "firstname": "string (required)",
  "lastname": "string (required)",
  "date_of_birth": "datetime (optional)",
  "email": "email (required)",
  "password": "string (required)"
}
```

**Response:** `201 Created`
```json
{
  "id": 1,
  "username": "johndoe",
  "firstname": "John",
  "lastname": "Doe",
  "date_of_birth": "1990-01-01T00:00:00",
  "email": "john@example.com",
  "status": "active",
  "type": 0,
  "created_at": "2025-10-20T14:00:00",
  "updated_at": "2025-10-20T14:00:00"
}
```

**Errors:**
- `400 Bad Request` - Username or email already registered

**Logging:** Creates account log with action "created"

---

### GET /reset-password
HTML form for resetting a password with an admin-issued reset code. Optional query `username` pre-fills the field. Redirects to `ACCOUNTS_URL` when set and the request is on another host.

### POST /reset-password
Form fields `username`, `reset_code`, `new_password`, `confirm_password`. On success: 303 to `/login?reset=done`. On failure the form is shown again with the reason (same checks as `POST /api/reset-password`).

## User Endpoints (Authentication Required)

### Get Current Account
**GET** `/accounts/me`

Retrieve the authenticated user's account information.

**Response:** `200 OK`
```json
{
  "id": 1,
  "username": "johndoe",
  "firstname": "John",
  "lastname": "Doe",
  "date_of_birth": "1990-01-01T00:00:00",
  "email": "john@example.com",
  "status": "active",
  "type": 0,
  "created_at": "2025-10-20T14:00:00",
  "updated_at": "2025-10-20T14:00:00"
}
```

---

### Update Account
**PATCH** `/accounts/me`

Update the authenticated user's account information. Only provided fields will be updated.

**Request Body:**
```json
{
  "firstname": "string (optional)",
  "lastname": "string (optional)",
  "date_of_birth": "datetime (optional)",
  "email": "email (optional)"
}
```

**Response:** `200 OK`
Returns updated user object.

**Errors:**
- `400 Bad Request` - Email already in use

**Logging:** Creates account log with action "updated" for each changed field

---

### Reset Password
**POST** `/accounts/reset-password`

Reset the authenticated user's password.

**Request Body:**
```json
{
  "old_password": "string (required)",
  "new_password": "string (required)"
}
```

**Response:** `200 OK`
```json
{
  "message": "Password reset successfully"
}
```

**Errors:**
- `400 Bad Request` - Incorrect old password

**Logging:** Creates account log with action "updated", field "password" (values redacted)

---

### Delete Account
**DELETE** `/accounts/me`

Delete the authenticated user's account.

**Response:** `200 OK`
```json
{
  "message": "Account deleted successfully"
}
```

**Logging:** Creates account log with action "deleted" before deletion

---

## Admin Endpoints (Admin Authentication Required)

All admin endpoints require `type = 1` (admin privileges).

### Update Account Status
**PATCH** `/accounts/admin/{user_id}/status`

Enable or disable a user account.

**Path Parameters:**
- `user_id` (integer) - ID of user to modify

**Request Body:**
```json
{
  "status": "active | inactive"
}
```

**Response:** `200 OK`
```json
{
  "message": "User account activated successfully"
}
```
or
```json
{
  "message": "User account deactivated successfully"
}
```

**Errors:**
- `400 Bad Request` - Invalid status value
- `403 Forbidden` - Not an admin user
- `404 Not Found` - User not found

**Logging:** Creates account log with action "activated" or "deactivated"

---

### Admin Reset Password
**POST** `/accounts/admin/{user_id}/reset-password`

Reset a user's password (admin privilege).

**Path Parameters:**
- `user_id` (integer) - ID of user to modify

**Request Body:**
```json
{
  "new_password": "string (required)"
}
```

**Response:** `200 OK`
```json
{
  "message": "Password reset successfully"
}
```

**Errors:**
- `403 Forbidden` - Not an admin user
- `404 Not Found` - User not found

**Logging:** Creates account log with action "updated", field "password" (values redacted)

---

### Admin Delete Account
**DELETE** `/accounts/admin/{user_id}`

Delete a user account (admin privilege).

**Path Parameters:**
- `user_id` (integer) - ID of user to delete

**Response:** `200 OK`
```json
{
  "message": "User account deleted successfully"
}
```

**Errors:**
- `400 Bad Request` - Cannot delete own account via admin endpoint
- `403 Forbidden` - Not an admin user
- `404 Not Found` - User not found

**Logging:** Creates account log with action "deleted" before deletion

---

## Account Logging

All account operations are logged to the `account_logs` table with the following information:
- **user_id** - User affected by the action
- **action** - Type of action (created, updated, activated, deactivated, deleted)
- **field_changed** - Specific field that was modified (for updates)
- **old_value** - Previous value (passwords are redacted)
- **new_value** - New value (passwords are redacted)
- **changed_by** - User ID who made the change
- **changed_at** - Timestamp of the change
- **ip_address** - IP address of the request
- **user_agent** - Browser/client information

---

## Common HTTP Status Codes

- `200 OK` - Request successful
- `201 Created` - Resource created successfully
- `400 Bad Request` - Invalid request data
- `401 Unauthorized` - Missing or invalid authentication
- `403 Forbidden` - Insufficient privileges
- `404 Not Found` - Resource not found
- `422 Unprocessable Entity` - Validation error

---

## Sign in with kevsrobots (OAuth 2 + PKCE, #80)

For apps outside `.kevsrobots.com` (Snakie web and desktop). No `/accounts` prefix. Full guide: `docs/SIGN_IN_WITH_KEVSROBOTS.md`.

| Method | Path | What it does |
|--------|------|--------------|
| GET | `/oauth/authorize` | Checks `client_id`, `redirect_uri`, `scope` and the S256 `code_challenge`; signs the person in if needed; shows the consent page (skipped when they already allowed those scopes); redirects to `redirect_uri?code=…&state=…` or `?error=…&state=…`. Unknown client or redirect URI: 400 error page. |
| POST | `/oauth/authorize` | Consent form: `consent` (signed request, 10 minutes) and `decision` (`allow` or `cancel`). Cookie sign-in required. |
| POST | `/oauth/token` | Form body. `grant_type=authorization_code` (`client_id`, `code`, `code_verifier`, `redirect_uri`) or `grant_type=refresh_token` (`client_id`, `refresh_token`). Returns `access_token` (1 hour JWT with `client_id`, `scope`, `gid`), `token_type`, `expires_in`, `refresh_token` (90 days, rotated on use), `scope`. Errors: 400 `invalid_request` / `invalid_grant` / `unsupported_grant_type`, 401 `invalid_client`. |
| POST | `/oauth/revoke` | Form body `token` (refresh or access), optional `client_id`. Disconnects that sign-in. Always 200. |
| GET | `/oauth/userinfo` | Scope `profile`. `username`, `name`, `picture`, `profile_url`, and `github` (the connected GitHub login, or null; needs the `github` scope). |
| POST | `/account/connected-apps/disconnect` | Account page form, `client_id`. Disconnects every sign-in of that app. |

App tokens are refused (403) by every route that uses `get_current_user`; only routes using `require_scope(...)` accept them.

---

## Connect GitHub (app/github_link.py)

One GitHub account per kevsrobots account. Off (`{"available": false}`) until `GITHUB_CLIENT_SECRET` and `GITHUB_LINK_KEY` are set. No `/accounts` prefix.

| Method | Path | What it does |
|--------|------|--------------|
| GET | `/github/available` | Public. `{"available": bool}`. |
| GET | `/github/connect` | Browser. Signs the person in if needed, then sends them to GitHub. `return_to` (relative or a kevsrobots.com address), `pick=1` to choose another GitHub account. |
| GET | `/github/callback` | Browser, from GitHub. Goes back to `return_to` with `github=` `connected`, `cancelled`, `taken` (that GitHub account belongs to another kevsrobots account), `failed`, `expired` or `unavailable`. |
| GET | `/api/me/github` | Sign-in required. `available`, `connected` and, when connected, `login`, `avatar`, `connected_at`, `last_used_at`, `show_on_profile`. |
| PATCH | `/api/me/github` | Sign-in required. Body `{"show_on_profile": bool}`. 404 when not connected. |
| DELETE | `/api/me/github` | Sign-in required. Forgets the connection and ends the app's approval on GitHub. |
| POST | `/account/github/disconnect` | The same, from the account page form. |
| GET | `/github/profile/{username}` | Public. `{"login", "url"}`, both null unless the owner chose to show it. |
| POST | `/github/token` | App tokens with scope `github` only (cookies get 403). Form `rejected=true` when GitHub turned the last token down. Returns `access_token` (up to 8 hours), `expires_in`, `login`. 404 when not connected, 503 when GitHub can't be reached. |

`/oauth/authorize?connect_github=1` (with the `github` scope) connects GitHub on the way through when it isn't yet. If that doesn't work the app gets `error=access_denied`, `github_taken` or `github_failed`.

## Project cards and public profiles (kevsrobots showcase)

Under `/interact`. Used by the shared project card and the profile page on kevsrobots.com. Likes for projects are keyed by `projects/view.html?id=<id>`.

| Method | Path | What it does |
|--------|------|--------------|
| POST | `/interact/like-status/batch` | Body `{"urls": [...]}`, 1 to 50 URLs (leading slash optional). Returns `{"items": {"<url as sent>": {"like_count": n, "user_has_liked": bool, "comment_count": n}}}`; comments count visible ones, replies included. Anonymous callers get `user_has_liked: false`. |
| GET | `/interact/users/{username}/liked` | `prefix` (e.g. `projects/`), `limit` (1-100, default 24), `offset`. URLs they liked, newest first. 403 unless they made their likes public or it is their own; 404 for an unknown or inactive user. |
| GET | `/interact/me/privacy` | Sign-in required. `{"likes_public": bool}`. |
| PUT | `/interact/me/privacy` | Sign-in required. Body `{"likes_public": bool}`: show or hide the Liked tab on your profile. |

## Feature usage events (kevsrobots suite)

Under `/analytics`. The suite apps (Learn, Projects, BetterCAD, Snakie) say what people did; Kev reads it back per app.

| Method | Path | What it does |
|--------|------|--------------|
| POST | `/analytics/events` | No sign-in needed. Body `{"visitor_id": "...", "session_id": "...", "events": [{"app": "snakie", "event": "code.run", "path": "/", "props": {...}}]}`, 1 to 25 events. `app` is one of `learn`, `projects`, `bettercad`, `snakie`; `event` is lowercase letters, digits and `_ . : -`, up to 64 characters; `props` is under 2000 characters of JSON. The body is read as JSON whatever its content type, so `navigator.sendBeacon` works. A signed-in cookie or bearer token (app tokens included) labels the events with the user. No IP address is stored; an address in `excluded_ips` marks the events `internal`. Returns 202 `{"stored": n}`, or 422. |
| GET | `/analytics/features` | Admins only. `days` (1-365, default 30), `include_internal` (default false). Returns `{"days", "since", "apps": [{"app", "events", "people", "signed_in", "top_events": [{"event", "count", "people"}]}], "daily": [{"date", "app", "people"}]}`. `people` counts signed-in users plus anonymous browsers. |
