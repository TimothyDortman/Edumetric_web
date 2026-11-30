"""Stage 1 tests: roles, groups, courses, admin. NOT YET EXECUTED (needs PostgreSQL + deps)."""
import asyncio
import pytest

from app.core.config import settings
from app.core.security import hash_password
from app.models.user import User
from tests.conftest import TestingAsyncSessionLocal

PWD = "correct-horse-battery"


def _make_admin(email="admin@example.com"):
    async def go():
        async with TestingAsyncSessionLocal() as db:
            db.add(User(email=email, role="admin", hashed_password=hash_password(PWD)))
            await db.commit()
    asyncio.get_event_loop().run_until_complete(go())


def _login(client, email):
    r = client.post("/auth/login", json={"email": email, "password": PWD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def users(client, monkeypatch):
    monkeypatch.setattr(settings, "TEACHER_REGISTRATION_CODE", "invite-123")
    _make_admin()
    for email in ("t1@example.com", "t2@example.com"):
        assert client.post("/auth/register/teacher", json={"email": email, "password": PWD},
                           headers={"X-Teacher-Invite": "invite-123"}).status_code == 200
    return {"admin": _login(client, "admin@example.com"),
            "t1": _login(client, "t1@example.com"), "t2": _login(client, "t2@example.com")}


def test_cannot_self_register_admin_or_teacher(client):
    assert client.post("/auth/register/admin", json={"email": "x@example.com", "password": PWD}).status_code == 400
    assert client.post("/auth/register/teacher", json={"email": "y@example.com", "password": PWD}).status_code == 403


def test_student_joins_group_by_invite_and_sees_course(client, users):
    g = client.post("/groups", json={"name": "MR-132"}, headers=users["t1"]).json()
    c = client.post("/courses", json={"title": "Mechatronics", "group_id": g["id"]}, headers=users["t1"]).json()
    r = client.post("/auth/register/student", json={"email": "s@example.com", "password": PWD,
                                                    "invite_code": g["invite_code"]})
    assert r.status_code == 200
    s = _login(client, "s@example.com")
    items = client.get("/courses", headers=s).json()["items"]
    assert [i["id"] for i in items] == [c["id"]]
    assert client.get("/groups", headers=s).json()[0]["invite_code"] is None


def test_teacher_cannot_touch_foreign_group_or_course(client, users):
    g = client.post("/groups", json={"name": "A"}, headers=users["t1"]).json()
    c = client.post("/courses", json={"title": "C"}, headers=users["t1"]).json()
    assert client.patch(f"/groups/{g['id']}", json={"name": "Z"}, headers=users["t2"]).status_code == 403
    assert client.delete(f"/courses/{c['id']}", headers=users["t2"]).status_code == 403


def test_student_cannot_see_other_course_or_admin_api(client, users):
    c = client.post("/courses", json={"title": "Private"}, headers=users["t1"]).json()
    client.post("/auth/register/student", json={"email": "s2@example.com", "password": PWD})
    s = _login(client, "s2@example.com")
    assert client.get(f"/courses/{c['id']}", headers=s).status_code == 404
    assert client.get("/admin/users", headers=s).status_code == 403
    assert client.post("/groups", json={"name": "G"}, headers=s).status_code == 403


def test_blocked_user_loses_access_immediately(client, users):
    uid = client.get("/admin/users", params={"q": "t2@"}, headers=users["admin"]).json()["items"][0]["id"]
    assert client.patch(f"/admin/users/{uid}", json={"is_active": False}, headers=users["admin"]).status_code == 200
    assert client.get("/groups", headers=users["t2"]).status_code == 401


def test_admin_cannot_demote_self(client, users):
    me = client.get("/auth/me", headers=users["admin"]).json()["id"]
    assert client.patch(f"/admin/users/{me}", json={"role": "student"}, headers=users["admin"]).status_code == 400
