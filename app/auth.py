import hashlib
import os
import secrets
from datetime import timedelta
from threading import Lock
from time import monotonic
from typing import Annotated
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import Connection, text

from app.db import connect
from app.policy import ALLERGENS, allergen, diet, now_ist

router = APIRouter(prefix="/api")
passwords = PasswordHasher()
bearer = HTTPBearer(auto_error=False)
_guard = Lock()
_login_hits: dict[str, list[float]] = {}
_eval_hits: list[float] = []


def fail(code: str, msg: str, status: int = 400) -> HTTPException:
    return HTTPException(
        status,
        detail={
            "code": code,
            "message": msg,
            "suggested_next": "Check your input or sign in again.",
        },
    )


Budget = Annotated[int, Field(ge=0, le=92233720368547758)]


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    diet: str
    allergens: list[Annotated[str, Field(max_length=80)]] = Field(max_length=64)
    city: str = Field(min_length=1, max_length=80)
    budget: Budget
    address: str | None = Field(default=None, max_length=500)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)

    @field_validator("diet")
    @classmethod
    def normalized_diet(cls, value: str) -> str:
        return diet(value)

    @field_validator("allergens")
    @classmethod
    def normalized_allergens(cls, value: list[str]) -> list[str]:
        return sorted(set(map(allergen, value)))

    @model_validator(mode="after")
    def paired(self) -> "Profile":
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Coordinates must be provided together")
        return self


class EvalProfile(Profile):
    budget: Budget = 500


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)
    password: str = Field(min_length=8, max_length=256)


class SignupProfile(Profile):
    address: str = Field(min_length=1, max_length=500, pattern=r"\S")

    @field_validator("address")
    @classmethod
    def trim_address(cls, value: str) -> str:
        return value.strip()


class Signup(Credentials):
    profile: SignupProfile


def save(c: Connection, uid: UUID, p: Profile) -> None:
    location = c.execute(
        text(
            "SELECT city,avg(latitude),avg(longitude) FROM restaurants WHERE lower(city)=lower(:city) GROUP BY city"
        ),
        {"city": p.city.strip()},
    ).first()
    if not location:
        raise fail("UNKNOWN_CITY", "Choose a supported city.")
    city, lat, lng = location
    values = p.model_dump()
    if p.latitude is None:
        values.update(latitude=lat, longitude=lng)
    values.update(city=city, uid=uid, paise=p.budget * 100)
    c.execute(
        text("""INSERT INTO profiles(user_id,diet,allergens,city,address,latitude,longitude,budget_paise)
    VALUES(:uid,:diet,:allergens,:city,:address,:latitude,:longitude,:paise)
    ON CONFLICT(user_id) DO UPDATE SET diet=:diet,allergens=:allergens,city=:city,address=:address,
    latitude=:latitude,longitude=:longitude,budget_paise=:paise,updated_at=now()"""),
        values,
    )


def digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def issue(c: Connection, uid: UUID) -> dict[str, str]:
    token = secrets.token_urlsafe(32)
    now = now_ist()
    c.execute(
        text(
            "INSERT INTO access_tokens(user_id,token_hash,created_at,expires_at) VALUES(:uid,:hash,:now,:expires)"
        ),
        {
            "uid": uid,
            "hash": digest(token),
            "now": now,
            "expires": now + timedelta(days=7),
        },
    )
    return {"token": token}


def authenticate(token: str) -> UUID:
    with connect() as c:
        uid = c.scalar(
            text(
                "SELECT user_id FROM access_tokens WHERE token_hash=:hash AND revoked_at IS NULL AND expires_at>:now"
            ),
            {"hash": digest(token), "now": now_ist()},
        )
    if not uid:
        raise fail("UNAUTHORIZED", "Invalid or expired bearer token.", 401)
    return uid


def identity(
    auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> UUID:
    if not auth:
        raise fail("UNAUTHORIZED", "Bearer token required.", 401)
    return authenticate(auth.credentials)


@router.post("/auth/logout", status_code=204)
def logout(
    uid: Annotated[UUID, Depends(identity)],
    auth: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
) -> None:
    with connect() as c, c.begin():
        c.execute(
            text("""UPDATE access_tokens SET revoked_at=now()
                WHERE user_id=:uid AND token_hash=:hash AND revoked_at IS NULL"""),
            {"uid": uid, "hash": digest(auth.credentials)},
        )


@router.post("/eval/token")
def evaluation(p: EvalProfile) -> dict[str, str]:
    limit = os.getenv("EVAL_TOKEN_RPM", "120")
    cap = (
        int(limit)
        if limit.isascii() and limit.isdigit() and len(limit) <= 9 and int(limit) > 0
        else 120
    )
    with _guard:
        now = monotonic()
        _eval_hits[:] = [t for t in _eval_hits if now - t < 60]
        if len(_eval_hits) >= cap:
            raise fail(
                "RATE_LIMIT", "Too many evaluation users. Retry in a minute.", 429
            )
        _eval_hits.append(now)
    with connect() as c, c.begin():
        uid = c.scalar(
            text("INSERT INTO users(is_eval_user) VALUES(true) RETURNING id")
        )
        save(c, uid, p)
        return issue(c, uid)


@router.post("/auth/signup")
def signup(data: Signup) -> dict[str, str]:
    hashed = passwords.hash(data.password)
    with connect() as c, c.begin():
        uid = c.scalar(
            text(
                "INSERT INTO users(email,password_hash) VALUES(:email,:hash) ON CONFLICT(email) DO NOTHING RETURNING id"
            ),
            {"email": data.email.lower(), "hash": hashed},
        )
        if not uid:
            raise fail("ACCOUNT_EXISTS", "Account already exists.", 409)
        save(c, uid, data.profile)
        return issue(c, uid)


@router.post("/auth/login")
def login(data: Credentials) -> dict[str, str]:
    email = data.email.lower()
    # Reserve a slot before verification so parallel requests cannot bypass the cap.
    with _guard:
        now = monotonic()
        for key in [k for k, v in _login_hits.items() if not v or now - v[-1] >= 900]:
            del _login_hits[key]
        hits = _login_hits.setdefault(email, [])
        hits[:] = [t for t in hits if now - t < 900]
        if len(hits) >= 10:
            raise fail(
                "RATE_LIMIT", "Too many failed logins. Retry in 15 minutes.", 429
            )
        hits.append(now)
    failed = False
    try:
        return verify_login(data)
    except HTTPException as exc:
        failed = exc.status_code == 401
        raise
    finally:
        if not failed:
            with _guard:
                if now in hits:
                    hits.remove(now)


def verify_login(data: Credentials) -> dict[str, str]:
    with connect() as c, c.begin():
        row = c.execute(
            text(
                "SELECT id,password_hash FROM users WHERE email=:email AND NOT is_eval_user"
            ),
            {"email": data.email.lower()},
        ).first()
        if row:
            try:
                passwords.verify(row.password_hash, data.password)
                return issue(c, row.id)
            except VerifyMismatchError:
                pass
        raise fail("UNAUTHORIZED", "Invalid credentials.", 401)


@router.get("/profile")
def profile(uid: Annotated[UUID, Depends(identity)]) -> dict:
    with connect() as c:
        result = dict(
            c.execute(
                text(
                    "SELECT diet,allergens,city,address,latitude,longitude,budget_paise FROM profiles WHERE user_id=:uid"
                ),
                {"uid": uid},
            )
            .mappings()
            .one()
        )
    unknown = sorted(set(result["allergens"]) - ALLERGENS)
    result["unverified_allergens"] = unknown
    result["warning"] = (
        "I cannot verify these allergens: " + ", ".join(unknown) if unknown else None
    )
    return result


@router.put("/profile")
def replace(p: Profile, uid: Annotated[UUID, Depends(identity)]) -> dict:
    with connect() as c, c.begin():
        save(c, uid, p)
        c.execute(
            text(
                "UPDATE carts SET version=version+1,updated_at=now() WHERE user_id=:uid AND status='ACTIVE'"
            ),
            {"uid": uid},
        )
    return profile(uid)
