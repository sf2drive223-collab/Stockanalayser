"""Authentication for the two Tradingapp accounts."""

from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import secrets
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field


Role = Literal["admin", "viewer"]
accounts: dict[str, Role] = {"pradeep003": "admin", "guest005": "viewer"}
session_duration = timedelta(hours=8)
bearer = HTTPBearer(auto_error=False)
router = APIRouter(prefix="/auth")
login_attempts: OrderedDict[str, tuple[float, int]] = OrderedDict()


class LoginInput(BaseModel):
    username: str = Field(min_length=1, max_length=64)


class Account(BaseModel):
    username: str
    role: Role


def fingerprint(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def unauthorized() -> HTTPException:
    return HTTPException(status_code=401, detail="Sign in to continue.", headers={"WWW-Authenticate": "Bearer"})


def limit_login(request: Request) -> None:
    address = request.client.host if request.client else "unknown"
    now = monotonic()
    while login_attempts and next(iter(login_attempts.values()))[0] <= now:
        login_attempts.popitem(last=False)
    expires, attempts = login_attempts.get(address, (now + 60, 0))
    if attempts >= 8 or (address not in login_attempts and len(login_attempts) >= 1024):
        raise HTTPException(status_code=429, detail="Too many sign-in attempts. Try again in a minute.")
    login_attempts[address] = (expires, attempts + 1)


async def current_account(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Account:
    if credentials is None or len(credentials.credentials) != 43:
        raise unauthorized()
    token_hash = fingerprint(credentials.credentials)
    session = await request.app.state.sessions.find_one({
        "_id": token_hash, "expiresAt": {"$gt": datetime.now(timezone.utc)},
    })
    if session is None:
        raise unauthorized()
    username = session["username"]
    role = accounts.get(username)
    if role is None:
        raise unauthorized()
    request.state.session_id = token_hash
    return Account(username=username, role=role)


async def require_admin(account: Annotated[Account, Depends(current_account)]) -> None:
    if account.role != "admin":
        raise HTTPException(status_code=403, detail="This account has read-only access.")


@router.post("/login")
async def login(data: LoginInput, request: Request, response: Response):
    limit_login(request)
    username = data.username.strip()
    role = accounts.get(username)
    if role is None:
        raise HTTPException(status_code=401, detail="Unknown username.")
    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + session_duration
    await request.app.state.sessions.insert_one({
        "_id": fingerprint(token), "username": username, "expiresAt": expires_at,
    })
    response.headers["Cache-Control"] = "no-store"
    return {"token": token, "expiresAt": expires_at, "account": Account(username=username, role=role)}


@router.post("/logout", dependencies=[Depends(current_account)], status_code=204)
async def logout(request: Request):
    await request.app.state.sessions.delete_one({"_id": request.state.session_id})
    return Response(status_code=204)
