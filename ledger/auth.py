"""Password, invitation and session handling for the household API."""

import hmac
import secrets
import time
from hashlib import scrypt, sha256
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
    model_validator,
)

from ledger.storage import connection

router = APIRouter(prefix="/api")
COOKIE = "family_session"
SESSION_AGE = 14 * 24 * 60 * 60
CONTEXT_HEADER = "X-Ledger-Context"
CONTEXT_CHANGED_HEADER = "X-Ledger-Context-Changed"
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
    ),
]


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: Email
    password: Annotated[str, Field(min_length=1, max_length=128)]

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value):
        return value.casefold()


class Signup(Credentials):
    password: Annotated[str, Field(min_length=8, max_length=128)]
    name: Name
    household_name: Name | None = None
    invite_code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] | None = (
        None
    )

    @model_validator(mode="after")
    def choose_household(self):
        if self.household_name and self.invite_code:
            raise ValueError("새 가구 이름이나 초대 코드 중 하나를 입력하세요.")
        return self


class PasswordProof(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: Annotated[str, Field(min_length=1, max_length=128)]


class LeaveHousehold(PasswordProof):
    confirm: StrictBool

    @field_validator("confirm")
    @classmethod
    def require_confirmation(cls, value):
        if not value:
            raise ValueError("가구에서 나가려면 확인이 필요합니다.")
        return value


class Recovery(Credentials):
    password: Annotated[str, Field(min_length=8, max_length=128)]
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


def digest(value):
    return sha256(value.encode()).hexdigest()


def derive_password(password, salt):
    return scrypt(
        password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32
    )


def encode_password(password):
    salt = secrets.token_bytes(16)
    return "$".join(("scrypt1", salt.hex(), derive_password(password, salt).hex()))


def check_password(password, stored):
    version, salt, derived = stored.split("$")
    if version != "scrypt1":
        return False
    candidate = derive_password(password, bytes.fromhex(salt))
    return hmac.compare_digest(candidate, bytes.fromhex(derived))


class LedgerSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal["shared", "personal"]


def session_profile(db, session_digest):
    row = db.execute("""
        SELECT u.id,u.name,u.email,h.id AS household_id,h.name AS household_name,
               CASE WHEN ps.digest IS NULL THEN u.role ELSE 'owner' END AS role,
               CASE WHEN ps.digest IS NULL THEN 'shared' ELSE 'personal' END AS ledger_scope,
               r.user_id IS NULL AS shared_available
        FROM sessions s JOIN users u ON u.id=s.user_id
        LEFT JOIN revoked_members r ON r.user_id=u.id
        LEFT JOIN personal_sessions ps ON ps.digest=s.digest
        LEFT JOIN personal_ledgers p ON p.user_id=u.id
        JOIN households h ON h.id=CASE WHEN ps.digest IS NULL THEN u.household_id ELSE p.household_id END
        WHERE s.digest=? AND s.expires_at>?
          AND (r.user_id IS NULL OR ps.digest IS NOT NULL)
    """, (session_digest, int(time.time()))).fetchone()
    if row is None:
        raise HTTPException(401, "로그인이 필요합니다.")
    return dict(row, shared_available=bool(row["shared_available"]))


def context_changed():
    return HTTPException(
        409, "로그인 정보나 선택한 장부가 변경되었습니다. 현재 장부를 확인해 주세요.",
        headers={CONTEXT_CHANGED_HEADER: "1"},
    )


def current_user(request: Request, db=Depends(connection)):
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "로그인이 필요합니다.")
    user = session_profile(db, digest(token))
    expected = request.headers.get(CONTEXT_HEADER)
    if expected is not None and expected != f"{user['id']}/{user['household_id']}":
        raise context_changed()
    return user


def write_user(request: Request, user=Depends(current_user), db=Depends(connection)):
    """Authorize the ledger inside the same transaction as the mutation."""
    db.execute("BEGIN IMMEDIATE")
    latest = current_user(request, db)
    if latest["household_id"] != user["household_id"]:
        raise context_changed()
    return latest


def require_shared(user):
    if user["ledger_scope"] != "shared":
        raise HTTPException(403, "가구 구성원 관리는 공동 장부에서 이용하세요.")


def start_session(db, request, response, user_id, *, personal=False):
    now = int(time.time())
    old = request.cookies.get(COOKIE)
    if old:
        db.execute("DELETE FROM sessions WHERE digest=?", (digest(old),))
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
    db.execute(
        "INSERT INTO sessions(digest,user_id,expires_at) VALUES(?,?,?)",
        (digest(token), user_id, now + SESSION_AGE),
    )
    if personal:
        db.execute("INSERT INTO personal_sessions(digest) VALUES(?)", (digest(token),))
    response.set_cookie(
        COOKIE,
        token,
        httponly=True,
        secure=request.app.state.secure_cookie,
        samesite="lax",
        max_age=SESSION_AGE,
        path="/",
    )
    return session_profile(db, digest(token))


def limit_auth_requests(db, request, action, maximum, seconds):
    source = digest(request.client.host if request.client else "unknown")
    now = int(time.time())
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM auth_attempts WHERE recorded_at<=?", (now - 3600,))
        count = db.execute(
            "SELECT COUNT(*) FROM auth_attempts WHERE source=? AND action=? AND recorded_at>?",
            (source, action, now - seconds),
        ).fetchone()[0]
        if count >= maximum:
            raise HTTPException(
                429, "잠시 후 다시 시도해 주세요.", headers={"Retry-After": str(seconds)}
            )
        db.execute("INSERT INTO auth_attempts VALUES(?,?,?)", (source, action, now))


@router.post("/auth/register", status_code=201)
def register(payload: Signup, request: Request, response: Response, db=Depends(connection)):
    limit_auth_requests(db, request, "register", 30, 3600)
    hashed = encode_password(payload.password)
    user_id = uuid4().hex
    invite_digest = digest(payload.invite_code) if payload.invite_code else None
    with db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT * FROM users WHERE email=?", (payload.email,)).fetchone()
        if invite_digest:
            invite = db.execute(
                """SELECT household_id FROM invites
                WHERE digest=? AND accepted_by IS NULL AND expires_at>?
                  AND household_id NOT IN (SELECT household_id FROM personal_ledgers)""",
                (invite_digest, int(time.time())),
            ).fetchone()
            if invite is None:
                raise HTTPException(410, "초대가 만료되었거나 이미 사용되었습니다.")
            household_id, role = invite["household_id"], "member"
        else:
            if existing:
                raise HTTPException(409, "이 이메일로 등록할 수 없습니다.")
            household_id, role = uuid4().hex, "owner"
            db.execute(
                "INSERT INTO households(id,name) VALUES(?,?)",
                (household_id, payload.household_name or f"{payload.name}의 가구"),
            )
        if existing:
            grant = db.execute(
                """SELECT 1 FROM invite_rejoin_grants AS g
                JOIN revoked_members AS r ON r.user_id=g.user_id
                WHERE g.user_id=? AND g.invite_digest=?""",
                (existing["id"], invite_digest),
            ).fetchone()
            if (
                not grant
                or existing["household_id"] != household_id
                or not check_password(payload.password, existing["password_hash"])
            ):
                raise HTTPException(409, "이 이메일로 등록할 수 없습니다.")
            user_id = existing["id"]
            # Credentials issued during revocation cannot regain shared access.
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            db.execute("DELETE FROM recovery_codes WHERE user_id=?", (user_id,))
            db.execute("DELETE FROM revoked_members WHERE user_id=?", (user_id,))
        else:
            db.execute(
                "INSERT INTO users(id,household_id,email,name,role,password_hash) VALUES(?,?,?,?,?,?)",
                (user_id, household_id, payload.email, payload.name, role, hashed),
            )
        if invite_digest:
            db.execute(
                "UPDATE invites SET accepted_by=? WHERE digest=?",
                (user_id, invite_digest),
            )
            db.execute("DELETE FROM invite_rejoin_grants WHERE invite_digest=?", (invite_digest,))
        return start_session(db, request, response, user_id)


@router.post("/auth/login")
def login(payload: Credentials, request: Request, response: Response, db=Depends(connection)):
    limit_auth_requests(db, request, "login", 60, 600)
    row = db.execute(
        "SELECT id,password_hash FROM users WHERE email=?",
        (payload.email,),
    ).fetchone()
    placeholder = "scrypt1$" + "00" * 16 + "$" + "00" * 32
    valid = check_password(payload.password, row["password_hash"] if row else placeholder)
    if not valid or row is None:
        raise HTTPException(401, "이메일 또는 비밀번호를 확인해 주세요.")
    with db:
        db.execute("BEGIN IMMEDIATE")
        access = db.execute("""
            SELECT r.user_id IS NOT NULL AS private_only
            FROM users u LEFT JOIN revoked_members r ON r.user_id=u.id
            LEFT JOIN personal_ledgers p ON p.user_id=u.id
            WHERE u.id=? AND u.password_hash=? AND (r.user_id IS NULL OR p.user_id IS NOT NULL)
        """, (row["id"], row["password_hash"])).fetchone()
        if access is None:
            raise HTTPException(401, "이메일 또는 비밀번호를 확인해 주세요.")
        return start_session(db, request, response, row["id"], personal=access["private_only"])


@router.post("/auth/recovery-code")
def issue_recovery_code(
    payload: PasswordProof, request: Request, user=Depends(current_user), db=Depends(connection)
):
    limit_auth_requests(db, request, "recovery-code", 20, 600)
    with db:
        write_user(request, user, db)
        row = db.execute("SELECT password_hash FROM users WHERE id=?", (user["id"],)).fetchone()
        if not row or not check_password(payload.password, row["password_hash"]):
            raise HTTPException(403, "현재 비밀번호를 확인해 주세요.")
        code = secrets.token_urlsafe(32)
        db.execute(
            "INSERT OR REPLACE INTO recovery_codes(user_id,digest) VALUES(?,?)",
            (user["id"], digest(code)),
        )
    return {"code": code}


@router.post("/auth/recover", status_code=204)
def recover(payload: Recovery, request: Request, db=Depends(connection)):
    limit_auth_requests(db, request, "recover", 20, 600)
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """
            SELECT u.id FROM users u JOIN recovery_codes r ON r.user_id=u.id
            WHERE u.email=? AND r.digest=?
        """,
            (payload.email, digest(payload.code)),
        ).fetchone()
        if row is None:
            raise HTTPException(400, "이메일과 복구 코드를 확인해 주세요.")
        db.execute(
            "UPDATE users SET password_hash=? WHERE id=?",
            (encode_password(payload.password), row["id"]),
        )
        db.execute("DELETE FROM recovery_codes WHERE user_id=?", (row["id"],))
        db.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
    return Response(status_code=204)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, db=Depends(connection)):
    token = request.cookies.get(COOKIE)
    if token:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if CONTEXT_HEADER in request.headers:
                current_user(request, db)
            db.execute("DELETE FROM sessions WHERE digest=?", (digest(token),))
    clear_session_cookie(request, response)


def clear_session_cookie(request, response):
    response.delete_cookie(
        COOKIE, path="/", httponly=True, secure=request.app.state.secure_cookie, samesite="lax"
    )


@router.get("/me")
def me(user=Depends(current_user)):
    return dict(user)


@router.post("/me/ledger")
def select_ledger(payload: LedgerSelection, request: Request, user=Depends(write_user), db=Depends(connection)):
    if CONTEXT_HEADER not in request.headers:
        raise HTTPException(428, "현재 장부를 확인한 뒤 전환해 주세요.")
    session_digest = digest(request.cookies[COOKIE])
    with db:
        if payload.scope == "personal":
            if not db.execute("SELECT 1 FROM personal_ledgers WHERE user_id=?", (user["id"],)).fetchone():
                private_id = uuid4().hex
                db.execute("INSERT INTO households(id,name) VALUES(?,?)", (private_id, "개인 장부"))
                db.execute("INSERT INTO personal_ledgers(user_id,household_id) VALUES(?,?)", (user["id"], private_id))
            db.execute("INSERT OR IGNORE INTO personal_sessions(digest) VALUES(?)", (session_digest,))
        else:
            if not user["shared_available"]:
                raise HTTPException(403, "공동 장부에 접근하려면 가구에 다시 초대받아 주세요.")
            db.execute("DELETE FROM personal_sessions WHERE digest=?", (session_digest,))
        return session_profile(db, session_digest)


def revoke_member(db, user_id):
    db.execute(
        "INSERT INTO revoked_members(user_id,revoked_at) VALUES(?,?)", (user_id, int(time.time()))
    )
    db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


@router.post("/me/leave", status_code=204)
def leave_household(
    payload: LeaveHousehold,
    request: Request,
    response: Response,
    db=Depends(connection),
):
    require_shared(current_user(request, db))
    limit_auth_requests(db, request, "leave", 20, 600)
    with db:
        db.execute("BEGIN IMMEDIATE")
        # A password reset or a concurrent revocation may have ended this session.
        member = current_user(request, db)
        require_shared(member)
        if member["role"] == "owner":
            raise HTTPException(409, "가구 관리자는 가구에서 나갈 수 없습니다. 가족 장부에 관리자가 필요합니다.")
        row = db.execute("SELECT password_hash FROM users WHERE id=?", (member["id"],)).fetchone()
        if not check_password(payload.password, row["password_hash"]):
            raise HTTPException(403, "현재 비밀번호를 확인해 주세요.")
        revoke_member(db, member["id"])
        db.execute("DELETE FROM recovery_codes WHERE user_id=?", (member["id"],))
    clear_session_cookie(request, response)


@router.post("/invites", status_code=201)
def invite(user=Depends(write_user), db=Depends(connection)):
    require_shared(user)
    if user["role"] != "owner":
        raise HTTPException(403, "가구 관리자만 초대할 수 있습니다.")
    code = secrets.token_urlsafe(18)
    invite_digest = digest(code)
    household_id = user["household_id"]
    with db:
        now = int(time.time())
        expires_at = now + 3 * 24 * 60 * 60
        db.execute("""DELETE FROM invite_rejoin_grants WHERE invite_digest IN
                      (SELECT digest FROM invites WHERE expires_at<=?)""", (now,))
        db.execute(
            "INSERT INTO invites(digest,household_id,expires_at) VALUES(?,?,?)",
            (invite_digest, household_id, expires_at),
        )
        db.execute(
            """INSERT INTO invite_rejoin_grants(user_id,invite_digest)
            SELECT r.user_id,? FROM revoked_members AS r
            JOIN users AS u ON u.id=r.user_id WHERE u.household_id=?""",
            (invite_digest, household_id),
        )
    return {"code": code, "expires_at": expires_at}


@router.get("/members")
def members(user=Depends(current_user), db=Depends(connection)):
    if user["ledger_scope"] == "personal":
        return [{key: user[key] for key in ("id", "name", "role")}]
    rows = db.execute(
        "SELECT id,name,role FROM users WHERE household_id=? AND id NOT IN (SELECT user_id FROM revoked_members) ORDER BY name,id",
        (user["household_id"],),
    ).fetchall()
    return [dict(row) for row in rows]


@router.delete("/members/{member_id}", status_code=204)
def remove_member(member_id: str, user=Depends(write_user), db=Depends(connection)):
    require_shared(user)
    if user["role"] != "owner":
        raise HTTPException(403, "가구 관리자만 구성원의 접근을 해제할 수 있습니다.")
    with db:
        member = db.execute(
            "SELECT role FROM users WHERE id=? AND household_id=? AND id NOT IN (SELECT user_id FROM revoked_members)",
            (member_id, user["household_id"]),
        ).fetchone()
        if not member:
            raise HTTPException(404, "구성원을 찾을 수 없습니다.")
        if member["role"] == "owner":
            raise HTTPException(409, "가구 관리자 접근은 해제할 수 없습니다.")
        revoke_member(db, member_id)
    return Response(status_code=204)
