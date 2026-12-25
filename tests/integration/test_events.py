"""Integration tests for event and category management (Phase 3).

Run against real PostgreSQL (see tests/conftest.py).
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from httpx import AsyncClient
from sqlalchemy.orm import Session

from app.models.user import User, UserRole
from app.services import user_service
from app.utils.security import create_access_token

API = "/api/v1"

FUTURE_START = (datetime.now(UTC) + timedelta(days=30)).isoformat()
FUTURE_END = (datetime.now(UTC) + timedelta(days=30, hours=5)).isoformat()


def make_user(db: Session, role: UserRole, email: str | None = None) -> User:
    return user_service.create_user(
        db,
        email=email or f"{role.value}-{uuid4().hex[:8]}@example.com",
        password="password123",
        full_name=f"{role.value.title()} User",
        role=role,
    )


def bearer(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.role.value)}"}


def event_payload(**overrides) -> dict:
    payload = {
        "title": "Neon Nights Festival",
        "description": "A two-day music festival",
        "venue": "Riverfront Park",
        "city": "Berlin",
        "starts_at": FUTURE_START,
        "ends_at": FUTURE_END,
        "ticket_capacity": 500,
    }
    payload.update(overrides)
    return payload


async def create_event(client: AsyncClient, headers: dict, **overrides):
    return await client.post(f"{API}/events", json=event_payload(**overrides), headers=headers)


# ---------- creation & authorization ----------


async def test_create_event_by_organizer(client: AsyncClient, db: Session):
    org = make_user(db, UserRole.ORGANIZER)
    resp = await create_event(client, bearer(org), title="Jazz Night")
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "draft"
    assert body["ticket_capacity"] == 500
    assert body["available_tickets"] == 500
    assert body["organizer"]["id"] == str(org.id)


async def test_create_event_rejects_user_role(client: AsyncClient, db: Session):
    user = make_user(db, UserRole.USER)
    resp = await create_event(client, bearer(user))
    assert resp.status_code == 403


async def test_create_event_rejects_anonymous(client: AsyncClient):
    resp = await client.post(f"{API}/events", json=event_payload())
    assert resp.status_code == 401


async def test_create_event_by_admin(client: AsyncClient, db: Session):
    admin = make_user(db, UserRole.ADMIN)
    resp = await create_event(client, bearer(admin))
    assert resp.status_code == 201
    assert resp.json()["organizer"]["id"] == str(admin.id)


async def test_client_supplied_organizer_id_ignored(client: AsyncClient, db: Session):
    org = make_user(db, UserRole.ORGANIZER)
    other = make_user(db, UserRole.ORGANIZER)
    resp = await create_event(client, bearer(org), organizer_id=str(other.id))
    assert resp.status_code == 201
    assert resp.json()["organizer"]["id"] == str(org.id)


async def test_create_event_validates_dates(client: AsyncClient, db: Session):
    org = make_user(db, UserRole.ORGANIZER)
    resp = await create_event(
        client, bearer(org), starts_at=FUTURE_END, ends_at=FUTURE_START
    )
    assert resp.status_code == 422


async def test_create_event_rejects_naive_datetime(client: AsyncClient, db: Session):
    org = make_user(db, UserRole.ORGANIZER)
    resp = await create_event(
        client,
        bearer(org),
        starts_at="2027-01-01T18:00:00",  # no timezone
    )
    assert resp.status_code == 422


async def test_create_event_validates_capacity(client: AsyncClient, db: Session):
    org = make_user(db, UserRole.ORGANIZER)
    resp = await create_event(client, bearer(org), ticket_capacity=0)
    assert resp.status_code == 422


async def test_create_event_validates_required_fields(client: AsyncClient, db: Session):
    org = make_user(db, UserRole.ORGANIZER)
    resp = await client.post(
        f"{API}/events",
        json={"title": ""},
        headers=bearer(org),
    )
    assert resp.status_code == 422


async def test_create_event_unknown_category(client: AsyncClient, db: Session):
    org = make_user(db, UserRole.ORGANIZER)
    resp = await create_event(client, bearer(org), category_id=str(uuid4()))
    assert resp.status_code == 404


# ---------- ownership & editing ----------


async def _published_event(client: AsyncClient, db: Session, owner: User) -> dict:
    resp = await create_event(client, bearer(owner), title="Owned Event")
    event_id = resp.json()["id"]
    await client.post(f"{API}/events/{event_id}/publish", headers=bearer(owner))
    return resp.json() | {"id": event_id}


async def test_organizer_cannot_edit_others_event(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    other = make_user(db, UserRole.ORGANIZER)
    event = await _published_event(client, db, owner)
    resp = await client.patch(
        f"{API}/events/{event['id']}",
        json={"title": "Hijacked"},
        headers=bearer(other),
    )
    assert resp.status_code == 403


async def test_organizer_cannot_publish_others_event(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    other = make_user(db, UserRole.ORGANIZER)
    resp = await create_event(client, bearer(owner))
    event_id = resp.json()["id"]
    resp2 = await client.post(
        f"{API}/events/{event_id}/publish", headers=bearer(other)
    )
    assert resp2.status_code == 403


async def test_organizer_cannot_delete_others_event(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    other = make_user(db, UserRole.ORGANIZER)
    resp = await create_event(client, bearer(owner))
    event_id = resp.json()["id"]
    resp2 = await client.delete(f"{API}/events/{event_id}", headers=bearer(other))
    assert resp2.status_code == 403


async def test_admin_can_edit_any_event(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    admin = make_user(db, UserRole.ADMIN)
    event = await _published_event(client, db, owner)
    resp = await client.patch(
        f"{API}/events/{event['id']}",
        json={"title": "Admin Renamed"},
        headers=bearer(admin),
    )
    assert resp.status_code == 200
    assert resp.json()["title"] == "Admin Renamed"


async def test_user_cannot_patch_event(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db, UserRole.USER)
    resp = await create_event(client, bearer(owner))
    event_id = resp.json()["id"]
    resp2 = await client.patch(
        f"{API}/events/{event_id}", json={"title": "X"}, headers=bearer(user)
    )
    assert resp2.status_code == 403


async def test_update_event_partial(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    resp = await create_event(client, bearer(owner))
    event_id = resp.json()["id"]
    resp2 = await client.patch(
        f"{API}/events/{event_id}",
        json={"city": "Hamburg"},
        headers=bearer(owner),
    )
    assert resp2.status_code == 200
    assert resp2.json()["city"] == "Hamburg"
    assert resp2.json()["title"] == "Neon Nights Festival"


async def test_update_event_merged_date_validation(client: AsyncClient, db: Session):
    """Patching only ends_at must still satisfy ends_at > starts_at."""
    owner = make_user(db, UserRole.ORGANIZER)
    resp = await create_event(client, bearer(owner))
    event_id = resp.json()["id"]
    starts = datetime.fromisoformat(FUTURE_START)
    resp2 = await client.patch(
        f"{API}/events/{event_id}",
        json={"ends_at": (starts - timedelta(hours=1)).isoformat()},
        headers=bearer(owner),
    )
    assert resp2.status_code == 409


async def test_capacity_reduction_below_sold_rejected(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    resp = await create_event(client, bearer(owner), ticket_capacity=100)
    event_id = resp.json()["id"]
    # Simulate 80 tickets already reserved/sold.
    from app.models.event import Event

    event = db.get(Event, UUID(event_id))
    event.available_tickets = 20
    db.commit()

    ok = await client.patch(
        f"{API}/events/{event_id}",
        json={"ticket_capacity": 85},  # sold=80, 85>=80 OK
        headers=bearer(owner),
    )
    assert ok.status_code == 200
    assert ok.json()["available_tickets"] == 5

    bad = await client.patch(
        f"{API}/events/{event_id}",
        json={"ticket_capacity": 50},  # 50 < 80 sold
        headers=bearer(owner),
    )
    assert bad.status_code == 409


# ---------- publish / unpublish ----------


async def test_publish_and_unpublish(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    resp = await create_event(client, bearer(owner))
    event_id = resp.json()["id"]

    pub = await client.post(f"{API}/events/{event_id}/publish", headers=bearer(owner))
    assert pub.status_code == 200
    assert pub.json()["status"] == "published"

    again = await client.post(f"{API}/events/{event_id}/publish", headers=bearer(owner))
    assert again.status_code == 409

    unpub = await client.post(
        f"{API}/events/{event_id}/unpublish", headers=bearer(owner)
    )
    assert unpub.status_code == 200
    assert unpub.json()["status"] == "draft"


async def test_publish_rejects_user_role(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db, UserRole.USER)
    resp = await create_event(client, bearer(owner))
    resp2 = await client.post(
        f"{API}/events/{resp.json()['id']}/publish", headers=bearer(user)
    )
    assert resp2.status_code == 403


# ---------- public visibility ----------


async def test_public_list_only_published(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    await create_event(client, bearer(owner), title="Draft One")
    event = await _published_event(client, db, owner)
    await create_event(client, bearer(owner), title="Draft Two")

    resp = await client.get(f"{API}/events")
    assert resp.status_code == 200
    titles = [e["title"] for e in resp.json()]
    assert "Draft One" not in titles
    assert "Draft Two" not in titles
    assert any(e["id"] == event["id"] for e in resp.json())


async def test_draft_hidden_from_public_detail(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    other_user = make_user(db, UserRole.USER)
    resp = await create_event(client, bearer(owner))
    event_id = resp.json()["id"]

    anon = await client.get(f"{API}/events/{event_id}")
    assert anon.status_code == 403

    other = await client.get(f"{API}/events/{event_id}", headers=bearer(other_user))
    assert other.status_code == 403

    own = await client.get(f"{API}/events/{event_id}", headers=bearer(owner))
    assert own.status_code == 200

    admin = make_user(db, UserRole.ADMIN)
    adm = await client.get(f"{API}/events/{event_id}", headers=bearer(admin))
    assert adm.status_code == 200


async def test_published_event_visible_to_anonymous(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    event = await _published_event(client, db, owner)
    resp = await client.get(f"{API}/events/{event['id']}")
    assert resp.status_code == 200
    assert resp.json()["status"] == "published"


async def test_nonexistent_event_404(client: AsyncClient):
    resp = await client.get(f"{API}/events/{uuid4()}")
    assert resp.status_code == 404


async def test_delete_event(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    resp = await create_event(client, bearer(owner))
    event_id = resp.json()["id"]
    resp2 = await client.delete(f"{API}/events/{event_id}", headers=bearer(owner))
    assert resp2.status_code == 204
    resp3 = await client.get(f"{API}/events/{event_id}", headers=bearer(owner))
    assert resp3.status_code == 404


# ---------- search, filters, pagination ----------


async def _make_published(client, db, owner, **kw):
    resp = await create_event(client, bearer(owner), **kw)
    await client.post(
        f"{API}/events/{resp.json()['id']}/publish", headers=bearer(owner)
    )
    return resp.json()


async def test_search_by_title(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    await _make_published(client, db, owner, title="Jazz Fusion Night")
    await _make_published(client, db, owner, title="Rock Concert")

    resp = await client.get(f"{API}/events", params={"q": "jazz"})
    assert resp.status_code == 200
    titles = [e["title"] for e in resp.json()]
    assert "Jazz Fusion Night" in titles
    assert "Rock Concert" not in titles


async def test_filter_by_city(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    await _make_published(client, db, owner, city="Berlin", title="Berlin Gig")
    await _make_published(client, db, owner, city="Paris", title="Paris Gig")

    resp = await client.get(f"{API}/events", params={"city": "berlin"})
    titles = [e["title"] for e in resp.json()]
    assert titles == ["Berlin Gig"] or "Berlin Gig" in titles
    assert "Paris Gig" not in titles


async def test_filter_by_date_range(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    soon = (datetime.now(UTC) + timedelta(days=10)).isoformat()
    soon_end = (datetime.now(UTC) + timedelta(days=10, hours=2)).isoformat()
    late = (datetime.now(UTC) + timedelta(days=200)).isoformat()
    late_end = (datetime.now(UTC) + timedelta(days=200, hours=2)).isoformat()
    await _make_published(
        client, db, owner, title="Soon", starts_at=soon, ends_at=soon_end
    )
    await _make_published(
        client, db, owner, title="Late", starts_at=late, ends_at=late_end
    )

    cutoff = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    resp = await client.get(f"{API}/events", params={"starts_before": cutoff})
    titles = [e["title"] for e in resp.json()]
    assert "Soon" in titles
    assert "Late" not in titles


async def test_pagination_and_ordering(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    base = datetime.now(UTC) + timedelta(days=60)
    for i in range(3):
        start = (base + timedelta(days=i)).isoformat()
        end = (base + timedelta(days=i, hours=2)).isoformat()
        await _make_published(
            client, db, owner, title=f"Event {i}", starts_at=start, ends_at=end
        )

    page1 = await client.get(f"{API}/events", params={"limit": 2, "offset": 0})
    page2 = await client.get(f"{API}/events", params={"limit": 2, "offset": 2})
    assert len(page1.json()) == 2
    assert len(page2.json()) >= 1
    ids1 = {e["id"] for e in page1.json()}
    ids2 = {e["id"] for e in page2.json()}
    assert not ids1 & ids2
    # Ordered by starts_at ascending.
    starts = [e["starts_at"] for e in page1.json()]
    assert starts == sorted(starts)


async def test_invalid_pagination_params(client: AsyncClient):
    resp = await client.get(f"{API}/events", params={"limit": 0})
    assert resp.status_code == 422
    resp = await client.get(f"{API}/events", params={"limit": 101})
    assert resp.status_code == 422


# ---------- organizer listing ----------


async def test_organizer_lists_own_events_all_statuses(client: AsyncClient, db: Session):
    org = make_user(db, UserRole.ORGANIZER)
    other = make_user(db, UserRole.ORGANIZER)
    await create_event(client, bearer(org), title="My Draft")
    await create_event(client, bearer(other), title="Their Draft")

    resp = await client.get(f"{API}/organizer/events", headers=bearer(org))
    assert resp.status_code == 200
    titles = [e["title"] for e in resp.json()]
    assert "My Draft" in titles
    assert "Their Draft" not in titles


async def test_organizer_events_status_filter(client: AsyncClient, db: Session):
    org = make_user(db, UserRole.ORGANIZER)
    await create_event(client, bearer(org), title="Draft Ev")
    await _make_published(client, db, org, title="Pub Ev")

    resp = await client.get(
        f"{API}/organizer/events", params={"status": "published"}, headers=bearer(org)
    )
    titles = [e["title"] for e in resp.json()]
    assert "Pub Ev" in titles
    assert "Draft Ev" not in titles


async def test_organizer_events_rejects_user(client: AsyncClient, db: Session):
    user = make_user(db, UserRole.USER)
    resp = await client.get(f"{API}/organizer/events", headers=bearer(user))
    assert resp.status_code == 403


async def test_admin_lists_all_events(client: AsyncClient, db: Session):
    org1 = make_user(db, UserRole.ORGANIZER)
    org2 = make_user(db, UserRole.ORGANIZER)
    admin = make_user(db, UserRole.ADMIN)
    await create_event(client, bearer(org1), title="Org1 Event")
    await create_event(client, bearer(org2), title="Org2 Event")

    resp = await client.get(f"{API}/organizer/events", headers=bearer(admin))
    titles = [e["title"] for e in resp.json()]
    assert "Org1 Event" in titles and "Org2 Event" in titles

    resp2 = await client.get(
        f"{API}/organizer/events",
        params={"organizer_id": str(org1.id)},
        headers=bearer(admin),
    )
    titles2 = [e["title"] for e in resp2.json()]
    assert "Org1 Event" in titles2 and "Org2 Event" not in titles2


# ---------- categories ----------


async def test_categories_public_list(client: AsyncClient, db: Session):
    admin = make_user(db, UserRole.ADMIN)
    resp = await client.post(
        f"{API}/categories",
        json={"name": "Rock Music", "description": "Rock shows"},
        headers=bearer(admin),
    )
    assert resp.status_code == 201
    assert resp.json()["slug"] == "rock-music"

    listing = await client.get(f"{API}/categories")
    assert listing.status_code == 200
    assert any(c["slug"] == "rock-music" for c in listing.json())


async def test_category_create_admin_only(client: AsyncClient, db: Session):
    org = make_user(db, UserRole.ORGANIZER)
    resp = await client.post(
        f"{API}/categories", json={"name": "Jazz"}, headers=bearer(org)
    )
    assert resp.status_code == 403

    anon = await client.post(f"{API}/categories", json={"name": "Jazz"})
    assert anon.status_code == 401


async def test_category_duplicate_slug_rejected(client: AsyncClient, db: Session):
    admin = make_user(db, UserRole.ADMIN)
    await client.post(
        f"{API}/categories", json={"name": "Rock"}, headers=bearer(admin)
    )
    resp = await client.post(
        f"{API}/categories", json={"name": "Rock!"}, headers=bearer(admin)
    )
    assert resp.status_code == 409


async def test_event_with_category(client: AsyncClient, db: Session):
    admin = make_user(db, UserRole.ADMIN)
    org = make_user(db, UserRole.ORGANIZER)
    cat = await client.post(
        f"{API}/categories", json={"name": "Festivals"}, headers=bearer(admin)
    )
    cat_id = cat.json()["id"]
    resp = await create_event(client, bearer(org), category_id=cat_id)
    assert resp.status_code == 201
    assert resp.json()["category"]["slug"] == "festivals"
