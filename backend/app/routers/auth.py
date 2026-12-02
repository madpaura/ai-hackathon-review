from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import ROLES, create_token, get_current_user, hash_password, require_admin, verify_password
from ..db import get_db
from ..models import AuditEvent, User
from ..services import guard

router = APIRouter(prefix="/api", tags=["auth"])


def user_out(u: User) -> dict:
    return {"id": u.id, "username": u.username, "full_name": u.full_name, "role": u.role,
            "employee_id": u.employee_id, "team": u.team, "active": u.active}


@router.post("/auth/login")
def login(request: Request, form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    keys = guard.login_check(request, form.username)  # 429 while locked out
    u = db.scalar(select(User).where(User.username == form.username))
    if not u or not u.active or not verify_password(form.password, u.password_hash):
        if guard.login_failed(keys):
            db.add(AuditEvent(actor_name=form.username[:100], action="auth.lockout", target=form.username[:100],
                              details={"ip": guard.client_ip(request), "minutes": guard.BLOCK_SECONDS // 60}))
            db.commit()
        raise HTTPException(401, "Incorrect username or password")
    guard.login_ok(keys)
    return {"access_token": create_token(u), "token_type": "bearer", "user": user_out(u)}


@router.get("/auth/me")
def me(user: User = Depends(get_current_user)):
    return user_out(user)


class UserIn(BaseModel):
    username: str
    password: str | None = None
    full_name: str = ""
    role: str = "reviewer"
    employee_id: str = ""
    team: str = ""
    active: bool = True


@router.get("/users")
def list_users(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return [user_out(u) for u in db.scalars(select(User).order_by(User.username))]


@router.post("/users")
def create_user(body: UserIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    if body.role not in ROLES:
        raise HTTPException(400, f"role must be one of {ROLES}")
    if not body.password or len(body.password) < 6:
        raise HTTPException(400, "Password must be at least 6 characters")
    if db.scalar(select(User).where(User.username == body.username)):
        raise HTTPException(409, "Username exists")
    u = User(username=body.username, full_name=body.full_name, role=body.role, employee_id=body.employee_id,
             team=body.team, password_hash=hash_password(body.password), active=body.active)
    db.add(u)
    db.add(AuditEvent(actor_name=admin.username, action="user.create", target=body.username, details={"role": body.role}))
    db.commit()
    return user_out(u)


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    if body.role not in ROLES:
        raise HTTPException(400, f"role must be one of {ROLES}")
    u.full_name, u.role, u.employee_id, u.team, u.active = body.full_name, body.role, body.employee_id, body.team, body.active
    if body.password:
        if len(body.password) < 6:
            raise HTTPException(400, "Password must be at least 6 characters")
        u.password_hash = hash_password(body.password)
    db.add(AuditEvent(actor_name=admin.username, action="user.update", target=u.username,
                      details={"role": u.role, "active": u.active}))
    db.commit()
    return user_out(u)
