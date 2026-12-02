"""Shared shopping items and per-recipient notifications."""

import time
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from ledger.auth import current_user, write_user
from ledger.storage import connection

router = APIRouter(prefix="/api/shopping")

Identifier = Annotated[str, StringConstraints(min_length=1, max_length=128)]


class NewShoppingItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    list_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    client_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class ShoppingPurchase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReadShoppingNotifications(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_ids: list[Identifier]


def require_shopping_scope(user):
    if user["ledger_scope"] != "shared":
        raise HTTPException(403, "장보기는 공동 장부에서 이용하세요.")
    return user


def shopping_reader(request: Request, db=Depends(connection)):
    # Membership and the requested data must come from the same snapshot.
    db.execute("BEGIN")
    return require_shopping_scope(current_user(request, db))


def shopping_writer(user=Depends(write_user)):
    return require_shopping_scope(user)


@router.get("/items")
def shopping_items(user=Depends(shopping_reader), db=Depends(connection)):
    rows = db.execute("""
        SELECT id,name,list_name FROM shopping_items
        WHERE household_id=? AND purchased_at IS NULL ORDER BY rowid DESC
    """, (user["household_id"],))
    return {"items": [dict(row) for row in rows]}


@router.post("/items", status_code=201)
def create_shopping_item(payload: NewShoppingItem, user=Depends(shopping_writer), db=Depends(connection)):
    household = user["household_id"]
    author = user["id"]
    with db:
        existing = db.execute("""
            SELECT id,name,list_name FROM shopping_items
            WHERE household_id=? AND author_id=? AND client_id=?
        """, (household, author, payload.client_id)).fetchone()
        if existing:
            if (existing["name"], existing["list_name"]) != (payload.name, payload.list_name):
                raise HTTPException(409, "같은 요청으로 다른 장보기 항목을 추가할 수 없습니다.")
            return dict(existing)

        item_id = uuid4().hex
        db.execute("""
            INSERT INTO shopping_items(id,household_id,author_id,client_id,name,list_name) VALUES(?,?,?,?,?,?)
        """, (item_id, household, author, payload.client_id, payload.name, payload.list_name))
        db.execute("""
            INSERT INTO shopping_notifications(item_id,recipient_id,household_id)
            SELECT ?,u.id,u.household_id FROM users u
            WHERE u.household_id=? AND u.id!=?
              AND NOT EXISTS (SELECT 1 FROM revoked_members r WHERE r.user_id=u.id)
        """, (item_id, household, author))
        db.execute("""
            INSERT INTO shopping_push_deliveries(item_id,token)
            SELECT n.item_id,d.token FROM shopping_notifications n
            JOIN sessions s ON s.user_id=n.recipient_id
            JOIN shopping_push_devices d ON d.session_digest=s.digest
            WHERE n.item_id=? AND s.expires_at>?
              AND NOT EXISTS (SELECT 1 FROM personal_sessions p WHERE p.digest=s.digest)
        """, (item_id, int(time.time())))
        return {"id": item_id, "name": payload.name, "list_name": payload.list_name}


@router.post("/items/{item_id}/purchase")
def purchase_shopping_item(item_id: str, payload: ShoppingPurchase, user=Depends(shopping_writer), db=Depends(connection)):
    with db:
        update = db.execute("""
            UPDATE shopping_items SET purchased_at=COALESCE(purchased_at,?)
            WHERE household_id=? AND id=?
        """, (int(time.time()), user["household_id"], item_id))
        if not update.rowcount:
            raise HTTPException(404, "장보기 항목을 찾을 수 없습니다.")
    return {"id": item_id}


@router.get("/notifications")
def shopping_notifications(user=Depends(shopping_reader), db=Depends(connection)):
    rows = db.execute("""
        SELECT i.id AS item_id,i.name,i.list_name,a.name AS author_name
        FROM shopping_notifications n
        JOIN shopping_items i ON i.id=n.item_id AND i.household_id=n.household_id
        JOIN users a ON a.id=i.author_id AND a.household_id=i.household_id
        WHERE n.household_id=? AND n.recipient_id=? AND n.read_at IS NULL
        ORDER BY i.rowid DESC
    """, (user["household_id"], user["id"]))
    return {"notifications": [dict(row) for row in rows]}


@router.post("/notifications/read")
def read_shopping_notifications(payload: ReadShoppingNotifications, user=Depends(shopping_writer), db=Depends(connection)):
    now = int(time.time())
    with db:
        db.executemany("""
            UPDATE shopping_notifications SET read_at=?
            WHERE household_id=? AND recipient_id=? AND item_id=? AND read_at IS NULL
        """, ((now, user["household_id"], user["id"], item_id) for item_id in set(payload.item_ids)))
    return {}
