from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from sqlmodel import Session, select
from .models import User, Like, Comment
from .schemas import UserCreate, UserRead, UserUpdate
from .database import get_session
from .utils import decode_access_token, create_access_token, hash_password, verify_password, ACCESS_TOKEN_MAX_AGE_SECONDS
from fastapi import Request, Form
from fastapi.responses import RedirectResponse, HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from fastapi.routing import APIRouter
from fastapi import Cookie, Form
from sqlalchemy import func
from pydantic import EmailStr, ValidationError, BaseModel
from fastapi import Header, Cookie
from typing import Optional
from slowapi import Limiter
from slowapi.util import get_remote_address
from urllib.parse import urlencode
from .suite import app_for_return_to, redirect_to_accounts
import os

router = APIRouter()
limiter = Limiter(key_func=get_remote_address)

templates = Jinja2Templates(directory="app/templates")

# Get environment for cookie security
ENVIRONMENT = os.getenv("ENVIRONMENT", "development")

# Template context helper
from datetime import datetime

def get_template_context(request, **kwargs):
    """Helper to add common template variables"""
    context = {
        "request": request,
        "current_year": datetime.now().year,
        "continue_app": app_for_return_to(kwargs.get("return_to")),
    }
    context.update(kwargs)
    return context

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")


def is_session_token(payload: Optional[dict]) -> bool:
    """True for a normal sign-in token. App tokens (they carry client_id) and single-purpose tokens don't count."""
    return bool(payload) and bool(payload.get("sub")) and "client_id" not in payload and "purpose" not in payload

class EmailCheckModel(BaseModel):
    email: EmailStr

def get_current_user(
    request: Request,
    token_cookie: Optional[str] = Cookie(default=None, alias="access_token"),
    token_header: Optional[str] = Header(default=None, alias="Authorization"),
    session: Session = Depends(get_session)
):
    token = None

    # Use Bearer token from Authorization header if provided
    if token_header and token_header.startswith("Bearer "):
        token = token_header[7:]
    # Fallback to token from HttpOnly cookie
    elif token_cookie and token_cookie.startswith("Bearer "):
        token = token_cookie[7:]

    # Check if this is a browser request
    is_browser = "text/html" in request.headers.get("accept", "")

    if not token:
        if is_browser:
            # Create a custom exception that our handler will catch
            exc = HTTPException(status_code=401, detail="Missing token")
            exc.headers = {"X-Redirect": "/login?error=session_expired"}
            raise exc
        raise HTTPException(status_code=401, detail="Missing token")

    payload = decode_access_token(token)
    if payload and "client_id" in payload and not is_browser:
        # A "Sign in with kevsrobots" app token: only routes that check its scope (app/oauth.py require_scope) take it.
        raise HTTPException(status_code=403, detail="App tokens can't be used here")
    if not is_session_token(payload):
        if is_browser:
            exc = HTTPException(status_code=401, detail="Invalid or expired token")
            exc.headers = {"X-Redirect": "/login?error=session_expired"}
            raise exc
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    user = session.exec(select(User).where(User.username == payload["sub"])).first()
    if not user:
        if is_browser:
            exc = HTTPException(status_code=404, detail="User not found")
            exc.headers = {"X-Redirect": "/login?error=session_expired"}
            raise exc
        raise HTTPException(status_code=404, detail="User not found")

    return user

def get_optional_user(
    request: Request,
    token_cookie: Optional[str] = Cookie(default=None, alias="access_token"),
    token_header: Optional[str] = Header(default=None, alias="Authorization"),
    session: Session = Depends(get_session)
) -> Optional[User]:
    """
    Similar to get_current_user but returns None instead of raising an error
    when no user is authenticated. Used for endpoints that work for both
    authenticated and anonymous users (e.g., viewing profiles).
    """
    token = None

    # Use Bearer token from Authorization header if provided
    if token_header and token_header.startswith("Bearer "):
        token = token_header[7:]
    # Fallback to token from HttpOnly cookie
    elif token_cookie and token_cookie.startswith("Bearer "):
        token = token_cookie[7:]

    if not token:
        return None

    payload = decode_access_token(token)
    if not is_session_token(payload):
        return None

    user = session.exec(select(User).where(User.username == payload["sub"])).first()
    return user

def get_current_admin(current_user: User = Depends(get_current_user)):
    """Dependency to check if current user is an admin (type=1)"""
    if current_user.type != 1:
        raise HTTPException(status_code=403, detail="Admin access required")
    return current_user

@router.get("/protected")
def protected_route(current_user: User = Depends(get_current_user)):
    return {"message": f"Welcome, {current_user.username}!"}

@router.post("/api/register", response_model=UserRead, deprecated=True)
def register_api(user: UserCreate, session: Session = Depends(get_session)):
    """
    DEPRECATED: Use /accounts/register instead.
    This endpoint is maintained for backwards compatibility but lacks full audit logging.
    """
    db_user = session.exec(select(User).where(User.username == user.username)).first()
    if db_user:
        raise HTTPException(status_code=400, detail="Username already taken")

    # Check if email already exists
    existing_email = session.exec(select(User).where(User.email == user.email)).first()
    if existing_email:
        raise HTTPException(status_code=400, detail="Email already registered")

    new_user = User(
        username=user.username,
        firstname=user.firstname,
        lastname=user.lastname,
        date_of_birth=user.date_of_birth,
        email=user.email,
        hashed_password=hash_password(user.password),
        status="active",
        type=0
    )
    session.add(new_user)
    session.commit()
    session.refresh(new_user)
    return new_user

@router.post("/api/login")
@limiter.limit("5/minute")
def login_api(request: Request, form_data: OAuth2PasswordRequestForm = Depends(), session: Session = Depends(get_session)):
    # Try to find user by username first, then by email
    user = session.exec(select(User).where(User.username == form_data.username)).first()
    if not user:
        # Try finding by email if username lookup failed
        user = session.exec(select(User).where(User.email == form_data.username)).first()

    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    # Update last_login timestamp for engagement tracking (issue #30)
    from datetime import datetime
    user.last_login = datetime.utcnow()
    session.add(user)
    session.commit()

    token = create_access_token({"sub": user.username})

    # Respond with token in JSON AND set in cookie
    response = JSONResponse(content={"access_token": token, "token_type": "bearer"})
    clear_host_only_login_cookies(response)
    response.set_cookie(
        key="access_token",
        value=f"Bearer {token}",
        httponly=True,
        secure=ENVIRONMENT == "production",  # Only send over HTTPS in production
        max_age=ACCESS_TOKEN_MAX_AGE_SECONDS,
        samesite="lax",
        domain=".kevsrobots.com" if ENVIRONMENT == "production" else None
    )

    # Set username cookie (accessible to JavaScript for display purposes only)
    response.set_cookie(
        key="username",
        value=user.username,
        httponly=False,  # JavaScript can read this
        secure=ENVIRONMENT == "production",
        max_age=ACCESS_TOKEN_MAX_AGE_SECONDS,
        samesite="lax",
        domain=".kevsrobots.com" if ENVIRONMENT == "production" else None
    )
    return response

# ============================================
# JSON API Endpoints for Jekyll Integration
# ============================================

@router.get("/api/me")
def get_current_user_api(current_user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """Get current user information including profile picture, location, and bio"""
    return {
        "id": current_user.id,
        "username": current_user.username,
        "firstname": current_user.firstname,
        "lastname": current_user.lastname,
        "email": current_user.email,
        "status": current_user.status,
        "type": current_user.type,
        "profile_picture": current_user.profile_picture,
        "location": current_user.location,
        "bio": current_user.bio,
        "created_at": current_user.created_at.isoformat() if current_user.created_at else None,
        "last_login": current_user.last_login.isoformat() if current_user.last_login else None
    }

class EmailUpdate(BaseModel):
    email: str

class PasswordChange(BaseModel):
    current_password: str
    new_password: str

class PasswordReset(BaseModel):
    username: str
    reset_code: str
    new_password: str

@router.patch("/api/me/email")
def update_email_api(
    email_data: EmailUpdate,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session)
):
    """Update current user's email address"""
    # Check if email is already taken by another user
    existing = session.exec(select(User).where(User.email == email_data.email, User.id != current_user.id)).first()
    if existing:
        raise HTTPException(status_code=400, detail="Email already in use")

    current_user.email = email_data.email
    session.add(current_user)
    session.commit()
    session.refresh(current_user)

    return {"message": "Email updated successfully", "email": current_user.email}

@router.post("/api/me/password")
def change_password_api(
    password_data: PasswordChange,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session)
):
    """Change current user's password"""
    from .utils import verify_password, hash_password

    # Verify current password
    if not verify_password(password_data.current_password, current_user.hashed_password):
        raise HTTPException(status_code=400, detail="Current password is incorrect")

    # Update password
    current_user.hashed_password = hash_password(password_data.new_password)
    session.add(current_user)
    session.commit()

    return {"message": "Password changed successfully"}

@router.delete("/api/me")
def delete_account_api(current_user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """Delete current user's account"""
    from .github_link import disconnect  # imported here: it imports this module

    disconnect(session, current_user)
    session.delete(current_user)
    session.commit()

    # Return response with cookies cleared
    response = JSONResponse(content={"message": "Account deleted successfully"})
    response.delete_cookie("access_token", domain=".kevsrobots.com" if ENVIRONMENT == "production" else None)
    response.delete_cookie("username", domain=".kevsrobots.com" if ENVIRONMENT == "production" else None)
    return response

@router.get("/api/me/activity")
def get_user_activity_api(current_user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """Get current user's activity statistics"""
    # Count comments
    comments_count = session.exec(select(func.count()).where(Comment.user_id == current_user.id)).one()

    # Count likes
    likes_count = session.exec(select(func.count()).where(Like.user_id == current_user.id)).one()

    return {
        "comments_count": comments_count,
        "likes_count": likes_count
    }

def apply_reset_code(session: Session, username: str, reset_code: str, new_password: str) -> Optional[str]:
    """Set a new password with an admin-issued reset code. Returns the reason it failed, or None."""
    from .utils import hash_password

    user = session.exec(select(User).where(User.username == username)).first()
    if not user:
        return "Invalid username or reset code"
    if not user.password_reset_code:
        return "No reset code has been generated for this account"
    if user.password_reset_code.upper() != reset_code.strip().upper():
        return "Invalid reset code"
    if user.code_expires_at < datetime.utcnow():
        return "Reset code has expired"
    if len(new_password) < 8:
        return "Password must be at least 8 characters long"

    user.hashed_password = hash_password(new_password)
    user.password_reset_code = None
    user.code_expires_at = None
    session.add(user)
    session.commit()
    return None


@router.post("/api/reset-password")
def reset_password_api(reset_data: PasswordReset, session: Session = Depends(get_session)):
    """Reset password using a reset code"""
    problem = apply_reset_code(session, reset_data.username, reset_data.reset_code, reset_data.new_password)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    return {"message": "Password reset successfully"}


@router.get("/reset-password")
def reset_password_page(request: Request, username: str = None):
    """The reset-code form that "Forgot password?" on the sign-in page opens."""
    moved = redirect_to_accounts(request)
    if moved:
        return moved
    return templates.TemplateResponse("reset_password.html", get_template_context(request, username=username))


@router.post("/reset-password")
def reset_password_form(
    request: Request,
    username: str = Form(...),
    reset_code: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    session: Session = Depends(get_session),
):
    if new_password != confirm_password:
        problem = "Passwords do not match"
    else:
        problem = apply_reset_code(session, username, reset_code, new_password)
    if problem:
        context = get_template_context(request, error=problem, username=username)
        return templates.TemplateResponse("reset_password.html", context)
    return RedirectResponse(f"/login?{urlencode({'reset': 'done'})}", status_code=303)

# Admin API Endpoints

@router.get("/api/admin/users")
def get_all_users_api(
    admin: User = Depends(get_current_admin),
    session: Session = Depends(get_session)
):
    """Get all users (admin only)"""
    users = session.exec(select(User).order_by(User.created_at.desc())).all()

    return [{
        "id": user.id,
        "username": user.username,
        "firstname": user.firstname,
        "lastname": user.lastname,
        "email": user.email,
        "status": user.status,
        "type": user.type,
        "force_password_reset": user.force_password_reset,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "last_login": user.last_login.isoformat() if user.last_login else None
    } for user in users]

@router.post("/api/admin/users/{user_id}/reset-code")
def generate_reset_code_api(
    user_id: int,
    admin: User = Depends(get_current_admin),
    session: Session = Depends(get_session)
):
    """Generate password reset code for a user (admin only)"""
    import secrets
    import string
    from datetime import timedelta, datetime

    user = session.exec(select(User).where(User.id == user_id)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Generate 8-character alphanumeric code
    alphabet = string.ascii_uppercase + string.digits
    reset_code = ''.join(secrets.choice(alphabet) for _ in range(8))

    # Set expiration to 24 hours from now
    expires_at = datetime.utcnow() + timedelta(hours=24)

    user.password_reset_code = reset_code
    user.code_expires_at = expires_at
    session.add(user)
    session.commit()

    return {
        "message": "Reset code generated successfully",
        "reset_code": reset_code,
        "username": user.username,
        "expires_at": expires_at.isoformat()
    }

@router.post("/api/admin/users/{user_id}/force-reset")
def force_password_reset_api(
    user_id: int,
    admin: User = Depends(get_current_admin),
    session: Session = Depends(get_session)
):
    """Force user to reset password on next login (admin only)"""
    user = session.exec(select(User).where(User.id == user_id)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    user.force_password_reset = True
    session.add(user)
    session.commit()

    return {
        "message": f"Password reset flag set for {user.username}",
        "username": user.username
    }

@router.get("/logout")
def logout(redirect: bool = True, return_to: Optional[str] = None):
    """
    Logout the user by deleting the JWT cookie and username cookie.
    - If `?redirect=false`, returns JSON
    - Otherwise, redirects to login page (keeping a safe return_to, so "Not you?" on the consent page comes back)
    """
    if redirect:
        safe_return_to = sanitize_return_to(return_to)
        query = f"?{urlencode({'return_to': safe_return_to})}" if safe_return_to else ""
        response = RedirectResponse(url=f"/login{query}", status_code=303)
    else:
        response = JSONResponse(content={"message": "Logged out successfully"})

    # Clear both cookies
    response.delete_cookie("access_token", domain=".kevsrobots.com" if ENVIRONMENT == "production" else None)
    response.delete_cookie("username", domain=".kevsrobots.com" if ENVIRONMENT == "production" else None)
    return response

@router.get("/register")
def register_page(request: Request, return_to: str = None):
    moved = redirect_to_accounts(request)
    if moved:
        return moved
    # Sanitize return_to to prevent redirect loops
    safe_return_to = sanitize_return_to(return_to)
    context = get_template_context(request, return_to=safe_return_to)
    return templates.TemplateResponse("register.html", context)


@router.post("/register")
def register_user(
    request: Request,
    username: str = Form(...),
    firstname: str = Form(...),
    lastname: str = Form(...),
    email: str = Form(...),
    date_of_birth: Optional[str] = Form(None),
    password: str = Form(...),
    return_to: str = Form(None),
    session: Session = Depends(get_session)
):
    from .models import User
    from .utils import hash_password
    from datetime import datetime

    # Sanitize return_to
    safe_return_to = sanitize_return_to(return_to)

    existing = session.exec(select(User).where(User.username == username)).first()
    if existing:
        context = get_template_context(request, error="Username taken", return_to=safe_return_to)
        return templates.TemplateResponse("register.html", context)

    existing_email = session.exec(select(User).where(User.email == email)).first()
    if existing_email:
        context = get_template_context(request, error="Email already registered", return_to=safe_return_to)
        return templates.TemplateResponse("register.html", context)

    # Parse date of birth if provided
    dob = None
    if date_of_birth:
        try:
            dob = datetime.strptime(date_of_birth, "%Y-%m-%d")
        except ValueError:
            context = get_template_context(request, error="Invalid date format", return_to=safe_return_to)
            return templates.TemplateResponse("register.html", context)

    user = User(
        username=username,
        firstname=firstname,
        lastname=lastname,
        date_of_birth=dob,
        email=email,
        hashed_password=hash_password(password),
        status="active",
        type=0
    )
    session.add(user)
    session.commit()

    # After successful registration, redirect to login with return_to preserved
    login_url = "/login"
    if safe_return_to:
        from urllib.parse import urlencode
        login_url = f"/login?{urlencode({'return_to': safe_return_to})}"

    return RedirectResponse(login_url, status_code=303)

def clear_host_only_login_cookies(response, production: Optional[bool] = None) -> None:
    """Expires login cookies set on this host alone (no Domain). In production the real ones live on
    .kevsrobots.com; a leftover host-only access_token is sent first and keeps you bounced back to /login."""
    if production is None:
        production = ENVIRONMENT == "production"
    if production:
        for name in ("access_token", "username"):
            response.delete_cookie(name, path="/", secure=True, httponly=name == "access_token", samesite="lax")


def is_kevsrobots_url(url: str) -> bool:
    """True for an https address on kevsrobots.com or one of its subdomains, with no login or port in it."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return (
        parts.scheme == "https"
        and not parts.username
        and port is None
        and "\\" not in url
        and (host == "kevsrobots.com" or host.endswith(".kevsrobots.com"))
    )


def sanitize_return_to(return_to: Optional[str]) -> Optional[str]:
    """
    Sanitize return_to parameter to prevent redirect loops and open redirects.
    Only allow relative URLs (no protocol, no external domains).
    Prevent redirect loops by rejecting return_to that points to /login or /register.
    """
    if not return_to:
        return None

    # Strip whitespace
    return_to = return_to.strip()

    # Reject if empty after stripping
    if not return_to:
        return None

    # Absolute URLs only for kevsrobots.com sites (e.g. https://bettercad.kevsrobots.com/#/library), so apps on
    # sibling subdomains can send people here to sign in and get them back.
    if return_to.startswith(('http://', 'https://', '//', 'ftp://', 'file://')):
        if not is_kevsrobots_url(return_to) or len(return_to) > 500:
            return None
        from urllib.parse import urlsplit
        path = urlsplit(return_to).path
        # Same loop guard as for relative paths: never back to a login or register page.
        return None if path.startswith(('/login', '/register')) else return_to

    # Ensure it starts with /
    if not return_to.startswith('/'):
        return_to = '/' + return_to

    # Reject if return_to points to login or register pages (prevents loops)
    if return_to.startswith('/login') or return_to.startswith('/register'):
        return None

    # Limit length to prevent excessively long URLs
    if len(return_to) > 500:
        return None

    return return_to


@router.get("/login")
def login_page(request: Request, return_to: str = None, error: str = None, reset: str = None):
    moved = redirect_to_accounts(request)
    if moved:
        return moved
    # Convert error codes to user-friendly messages
    error_message = None
    if error == "session_expired":
        error_message = "Your session has expired. Sign in again."

    # Sanitize return_to to prevent redirect loops
    safe_return_to = sanitize_return_to(return_to)

    notice = "Your password has been changed. Sign in with your new password." if reset == "done" else None
    context = get_template_context(request, return_to=safe_return_to, error=error_message, notice=notice)
    return templates.TemplateResponse("login.html", context)


@router.post("/login")
def login_user(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    return_to: str = Form(None),
    session: Session = Depends(get_session)
):
    from .models import User
    from .utils import verify_password, create_access_token

    # Try to find user by username first, then by email
    user = session.exec(select(User).where(User.username == username)).first()
    if not user:
        # Try finding by email if username lookup failed
        user = session.exec(select(User).where(User.email == username)).first()

    if not user or not verify_password(password, user.hashed_password):
        context = get_template_context(request, error="Invalid credentials", return_to=return_to)
        return templates.TemplateResponse("login.html", context)

    # Update last_login timestamp for engagement tracking
    user.last_login = datetime.utcnow()
    session.add(user)
    session.commit()

    token = create_access_token({"sub": user.username})

    # Check if user needs to reset password
    if user.force_password_reset:
        # Set temporary session cookie and redirect to password reset
        response = RedirectResponse(url="/force-password-reset", status_code=303)
        clear_host_only_login_cookies(response)
        response.set_cookie(
            key="access_token",
            value=f"Bearer {token}",
            httponly=True,
            secure=ENVIRONMENT == "production",
            samesite="lax",
            domain=".kevsrobots.com" if ENVIRONMENT == "production" else None
        )
        return response

    # Redirect to return_to URL if provided (after sanitization), otherwise go to account page
    safe_return_to = sanitize_return_to(return_to)
    redirect_url = safe_return_to if safe_return_to else "/account"
    response = RedirectResponse(url=redirect_url, status_code=303)
    clear_host_only_login_cookies(response)

    # Set secure httponly token cookie
    response.set_cookie(
        key="access_token",
        value=f"Bearer {token}",
        httponly=True,
        secure=ENVIRONMENT == "production",
        max_age=ACCESS_TOKEN_MAX_AGE_SECONDS,
        samesite="lax",
        domain=".kevsrobots.com" if ENVIRONMENT == "production" else None
    )

    # Set username cookie (accessible to JavaScript for display purposes only)
    response.set_cookie(
        key="username",
        value=user.username,
        httponly=False,  # JavaScript can read this
        secure=ENVIRONMENT == "production",
        max_age=ACCESS_TOKEN_MAX_AGE_SECONDS,
        samesite="lax",
        domain=".kevsrobots.com" if ENVIRONMENT == "production" else None
    )

    return response

# Removed - /profile/{username} endpoint is now handled by profile.py router
# which returns JSON for the Jekyll site to consume

@router.get("/account")
def account_page(request: Request, session: Session = Depends(get_session), user: User = Depends(get_current_user)):
    like_count = session.exec(select(func.count()).where(Like.user_id == user.id)).one()

    comments = session.exec(select(Comment).where(Comment.user_id == user.id)).all()

    from .github_link import describe, get_link  # imported here: these modules import this one
    from .oauth import connected_apps

    return templates.TemplateResponse("account.html", {
        "request": request,
        "user" : user,
        "like_count": like_count,
        "comments": comments,
        "connected_apps": connected_apps(session, user),
        "github": describe(get_link(session, user)),
    })

@router.post("/account/update")
def update_account(
    request: Request,
    email: str = Form(...),
    location: Optional[str] = Form(None),
    bio: Optional[str] = Form(None),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user)
):
    from sqlalchemy import func

    # ✅ Email format check
    try:
        EmailCheckModel(email=email)
    except ValidationError:
        like_count = session.exec(select(func.count()).where(Like.user_id == user.id)).one()
        comments = session.exec(select(Comment).where(Comment.user_id == user.id)).all()
        return templates.TemplateResponse("account.html", {
            "request": request,
            "user": user,
            "like_count": like_count,
            "comments": comments,
            "update_error": "Invalid email format"
        })

    # Check if email is already in use by another user
    existing_email = session.exec(select(User).where(User.email == email)).first()
    if existing_email and existing_email.id != user.id:
        like_count = session.exec(select(func.count()).where(Like.user_id == user.id)).one()
        comments = session.exec(select(Comment).where(Comment.user_id == user.id)).all()
        return templates.TemplateResponse("account.html", {
            "request": request,
            "user": user,
            "like_count": like_count,
            "comments": comments,
            "update_error": "Email already in use by another account"
        })

    # Update user fields
    user.email = email
    user.location = location.strip() if location else None
    user.bio = bio.strip() if bio else None
    user.updated_at = datetime.utcnow()
    session.add(user)
    session.commit()

    like_count = session.exec(select(func.count()).where(Like.user_id == user.id)).one()
    comments = session.exec(select(Comment).where(Comment.user_id == user.id)).all()
    return templates.TemplateResponse("account.html", {
        "request": request,
        "user": user,
        "like_count": like_count,
        "comments": comments,
        "update_success": "Profile updated successfully"
    })


@router.post("/account/change-password")
def change_password(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user)
):
    from .utils import verify_password, hash_password

    if not verify_password(current_password, user.hashed_password):
        like_count = session.exec(select(Like).where(Like.user_id == user.id)).count()
        comments = session.exec(select(Comment).where(Comment.user_id == user.id)).all()
        return templates.TemplateResponse("account.html", {
            "request": request,
            "like_count": like_count,
            "comments": comments,
            "password_error": "Incorrect current password"
        })

    user.hashed_password = hash_password(new_password)
    session.add(user)
    session.commit()

    like_count = session.exec(select(Like).where(Like.user_id == user.id)).count()
    comments = session.exec(select(Comment).where(Comment.user_id == user.id)).all()
    return templates.TemplateResponse("account.html", {
        "request": request,
        "like_count": like_count,
        "comments": comments,
        "password_success": "Password updated successfully"
    })

@router.post("/account/delete")
def delete_account(
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user)
):
    from .github_link import disconnect  # imported here: it imports this module

    disconnect(session, user)

    # delete related likes and comments first (to avoid FK constraint)

    likes = session.exec(select(Like).where(Like.user_id == user.id)).all()
    for like in likes:
        session.delete(like)

    comments = session.exec(select(Comment).where(Comment.user_id == user.id)).all()
    for comment in comments:
        session.delete(comment)

    session.delete(user)
    session.commit()

    response = RedirectResponse(url="/register", status_code=303)
    response.delete_cookie("access_token")
    return response

@router.get("/me")
def get_current_user_info(user: User = Depends(get_current_user)):
    return {"username": user.username}

# ============================================
# Admin Routes
# ============================================

@router.get("/admin")
def admin_page(
    request: Request,
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin)
):
    """Admin dashboard - list all users"""
    users = session.exec(select(User).order_by(User.created_at.desc())).all()
    context = get_template_context(request, users=users, current_admin=admin)
    return templates.TemplateResponse("admin.html", context)

@router.post("/admin/force-password-reset/{user_id}")
def force_password_reset(
    user_id: int,
    request: Request,
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin)
):
    """Force a user to reset their password on next login"""
    user = session.exec(select(User).where(User.id == user_id)).first()

    if not user:
        users = session.exec(select(User).order_by(User.created_at.desc())).all()
        context = get_template_context(request, users=users, current_admin=admin, error="User not found")
        return templates.TemplateResponse("admin.html", context)

    # Don't allow forcing password reset on yourself
    if user.id == admin.id:
        users = session.exec(select(User).order_by(User.created_at.desc())).all()
        context = get_template_context(request, users=users, current_admin=admin, error="Cannot force password reset on yourself")
        return templates.TemplateResponse("admin.html", context)

    user.force_password_reset = True
    session.add(user)
    session.commit()

    # Redirect back to admin page with success message
    users = session.exec(select(User).order_by(User.created_at.desc())).all()
    context = get_template_context(request, users=users, current_admin=admin, success=f"Password reset required for {user.username}")
    return templates.TemplateResponse("admin.html", context)

@router.get("/force-password-reset")
def force_password_reset_page(
    request: Request,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user)
):
    """Display password reset page"""
    context = get_template_context(request)
    return templates.TemplateResponse("force_password_reset.html", context)

@router.post("/force-password-reset")
def handle_force_password_reset(
    request: Request,
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user)
):
    """Handle forced password reset submission"""
    from .utils import hash_password

    # Validate passwords match
    if new_password != confirm_password:
        context = get_template_context(request, error="Passwords do not match")
        return templates.TemplateResponse("force_password_reset.html", context)

    # Validate password length
    if len(new_password) < 8:
        context = get_template_context(request, error="Password must be at least 8 characters long")
        return templates.TemplateResponse("force_password_reset.html", context)

    # Update password and clear force_password_reset flag
    user.hashed_password = hash_password(new_password)
    user.force_password_reset = False
    session.add(user)
    session.commit()

    # Redirect to account page with success message
    return RedirectResponse(url="/account", status_code=303)

@router.post("/admin/generate-reset-code/{user_id}")
def generate_reset_code(
    user_id: int,
    request: Request,
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin)
):
    """Generate a one-time password reset code for a user"""
    import secrets
    import string
    from datetime import timedelta

    user = session.exec(select(User).where(User.id == user_id)).first()

    if not user:
        users = session.exec(select(User).order_by(User.created_at.desc())).all()
        context = get_template_context(request, users=users, current_admin=admin, error="User not found")
        return templates.TemplateResponse("admin.html", context)

    # Generate a 8-character alphanumeric code
    alphabet = string.ascii_uppercase + string.digits
    reset_code = ''.join(secrets.choice(alphabet) for _ in range(8))

    # Set expiration to 24 hours from now
    from datetime import datetime
    expires_at = datetime.utcnow() + timedelta(hours=24)

    # Save code and expiration to user
    user.password_reset_code = reset_code
    user.code_expires_at = expires_at
    session.add(user)
    session.commit()

    # Return success with the code displayed
    users = session.exec(select(User).order_by(User.created_at.desc())).all()
    context = get_template_context(
        request,
        users=users,
        current_admin=admin,
        reset_code=reset_code,
        reset_code_user=user.username,
        success=f"Reset code generated for {user.username}"
    )
    return templates.TemplateResponse("admin.html", context)

@router.get("/reset-password")
def reset_password_page(request: Request):
    """Display password reset page"""
    context = get_template_context(request)
    return templates.TemplateResponse("reset_password.html", context)

@router.post("/reset-password")
def handle_reset_password(
    request: Request,
    username: str = Form(...),
    reset_code: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    session: Session = Depends(get_session)
):
    """Handle password reset with code"""
    from .utils import hash_password
    from datetime import datetime

    # Validate passwords match
    if new_password != confirm_password:
        context = get_template_context(request, error="Passwords do not match", username=username)
        return templates.TemplateResponse("reset_password.html", context)

    # Validate password length
    if len(new_password) < 8:
        context = get_template_context(request, error="Password must be at least 8 characters long", username=username)
        return templates.TemplateResponse("reset_password.html", context)

    # Find user by username
    user = session.exec(select(User).where(User.username == username)).first()

    if not user:
        context = get_template_context(request, error="Invalid username or reset code", username=username)
        return templates.TemplateResponse("reset_password.html", context)

    # Check if user has a reset code
    if not user.password_reset_code:
        context = get_template_context(request, error="No reset code has been generated for this account", username=username)
        return templates.TemplateResponse("reset_password.html", context)

    # Check if code matches (case-insensitive)
    if user.password_reset_code.upper() != reset_code.upper():
        context = get_template_context(request, error="Invalid reset code", username=username)
        return templates.TemplateResponse("reset_password.html", context)

    # Check if code has expired
    if user.code_expires_at and user.code_expires_at < datetime.utcnow():
        context = get_template_context(request, error="Reset code has expired. Please request a new one from an administrator.", username=username)
        return templates.TemplateResponse("reset_password.html", context)

    # Update password and clear reset code
    user.hashed_password = hash_password(new_password)
    user.password_reset_code = None
    user.code_expires_at = None
    session.add(user)
    session.commit()

    # Redirect to login with success message
    return RedirectResponse(url="/login?reset=success", status_code=303)
