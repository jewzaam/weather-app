"""Tests for sync failure handling, OAuth state store, URL encoding, cookie name."""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlparse

from weather_events.api.routes import auth as auth_routes
from weather_events.auth.dependencies import get_session_data
from weather_events.auth.google import GoogleOAuth
from weather_events.auth.session import create_session_token
from weather_events.calendar.sync import CalendarSyncService
from weather_events.config import Settings


def _calendar_sync(token="old-token"):
    return SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        calendar_id="primary",
        calendar_name="Cal",
        last_sync_token=token,
        last_sync_at=None,
        sync_error=None,
        event_filter_rules=None,
    )


def _service(cal):
    db = MagicMock()
    db.commit = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = cal
    db.execute = AsyncMock(return_value=result)
    return CalendarSyncService(db)


async def test_sync_keeps_token_when_an_event_fails():
    cal = _calendar_sync()
    service = _service(cal)
    client = MagicMock()
    client.list_events.return_value = ([MagicMock(id="e1")], "new-token")
    service.get_calendar_client = AsyncMock(return_value=client)
    service._process_event = AsyncMock(side_effect=RuntimeError("boom"))

    result = await service.sync_calendar(cal.id)

    assert not result.success
    assert cal.last_sync_token == "old-token"
    assert cal.sync_error


async def test_sync_advances_token_on_success():
    cal = _calendar_sync()
    service = _service(cal)
    client = MagicMock()
    client.list_events.return_value = ([MagicMock(id="e1")], "new-token")
    service.get_calendar_client = AsyncMock(return_value=client)
    service._process_event = AsyncMock()

    result = await service.sync_calendar(cal.id)

    assert result.success
    assert cal.last_sync_token == "new-token"
    assert cal.sync_error is None


async def test_sync_without_oauth_token_records_error():
    cal = _calendar_sync()
    service = _service(cal)
    service.get_calendar_client = AsyncMock(return_value=None)

    result = await service.sync_calendar(cal.id)

    assert not result.success
    assert cal.sync_error


def test_oauth_state_store_is_bounded_and_prunes_expired(monkeypatch):
    auth_routes._oauth_states.clear()
    monkeypatch.setattr(auth_routes, "MAX_PENDING_STATES", 5)
    old = datetime.now(timezone.utc) - timedelta(seconds=601)
    auth_routes._oauth_states["stale"] = old
    for _ in range(20):
        auth_routes._generate_state()
    assert "stale" not in auth_routes._oauth_states
    assert len(auth_routes._oauth_states) <= 5
    state = auth_routes._generate_state()
    assert auth_routes._verify_state(state)
    assert not auth_routes._verify_state(state)
    auth_routes._oauth_states.clear()


def test_authorization_url_is_encoded():
    oauth = GoogleOAuth(
        client_id="id",
        client_secret="secret",
        redirect_uri="http://localhost:8000/cb?x=1&y=2",
        scopes=["openid", "email"],
    )
    url = oauth.get_authorization_url(state="a&b=c")
    query = parse_qs(urlparse(url).query)
    assert query["state"] == ["a&b=c"]
    assert query["redirect_uri"] == ["http://localhost:8000/cb?x=1&y=2"]
    assert query["scope"] == ["openid email"]
    assert " " not in url


async def test_session_cookie_name_follows_settings(monkeypatch):
    monkeypatch.setenv("SESSION_COOKIE_NAME", "custom_session")
    from weather_events.config import get_settings

    get_settings.cache_clear()
    try:
        user_id = uuid.uuid4()
        token = create_session_token(user_id)
        request = MagicMock()
        request.cookies = {"custom_session": token}
        session = await get_session_data(request)
        assert session is not None and session.user_id == user_id
        request.cookies = {"weather_session": token}
        assert await get_session_data(request) is None
    finally:
        get_settings.cache_clear()


def test_settings_validation_error_hides_secret():
    try:
        Settings(secret_key="short-secret-value", database_url="postgresql://x")
    except Exception as exc:
        assert "short-secret-value" not in str(exc)
    else:
        raise AssertionError("expected validation error")
