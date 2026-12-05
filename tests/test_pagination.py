from datetime import UTC, datetime, timedelta
from secrets import token_bytes

import pytest

from gatehouse.api.errors import APIError
from gatehouse.api.pagination import CursorCodec, CursorScope, Position, make_page, parse_limit
from gatehouse.ids import new_id


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, 50), ("1", 1), ("0002", 2), ("100", 100), ("101", 100), ("9" * 5000, 100)],
)
def test_limit(raw, expected):
    assert parse_limit(raw) == expected


@pytest.mark.parametrize("raw", ["-1", "0", "000", "", "1.5", " 1", "١"])
def test_invalid_limit(raw):
    with pytest.raises(APIError) as caught:
        parse_limit(raw)
    assert (caught.value.status, caught.value.code) == (400, "validation_error")


def test_keyset_page_uses_last_visible_position_and_stable_tie_breaker():
    codec = CursorCodec(token_bytes(32))
    scope = CursorScope("orders", "tenant-a", {"state": "open"})
    instant = datetime(2026, 12, 5, tzinfo=UTC)
    first_id, second_id = sorted([new_id(), new_id()])
    first = Position(instant, first_id)
    second = Position(instant, second_id)
    third = Position(instant + timedelta(seconds=1), new_id())
    result = make_page([first, second, third], 2, lambda item: item, codec, scope)
    assert result["items"] == [first, second]
    assert codec.decode(result["next_cursor"], scope) == second
    assert make_page([third], 2, lambda item: item, codec, scope) == {"items": [third], "next_cursor": None}
    assert make_page([], 2, lambda item: item, codec, scope) == {"items": [], "next_cursor": None}


def test_cursor_rejects_tampering_forgery_and_scope_changes():
    codec = CursorCodec(token_bytes(32))
    position = Position(datetime(2026, 12, 5, tzinfo=UTC), new_id())
    scope = CursorScope("orders", "tenant-a", {"state": "open", "event": "xyz"})
    token = codec.encode(position, scope)
    equivalent = CursorScope("orders", "tenant-a", {"event": "xyz", "state": "open"})
    assert codec.decode(token, equivalent) == position
    assert token != codec.encode(position, scope)
    assert position.resource_id not in token

    tampered = ("A" if token[0] != "A" else "B") + token[1:]
    for invalid in ("", "!", "abc", token + "=", tampered, "a" * 513):
        with pytest.raises(APIError) as caught:
            codec.decode(invalid, scope)
        assert (caught.value.status, caught.value.code) == (400, "validation_error")

    for changed in (
        CursorScope("orders", "tenant-b", scope.filters),
        CursorScope("orders", "tenant-a", {"state": "closed", "event": "xyz"}),
        CursorScope("attendees", "tenant-a", scope.filters),
    ):
        with pytest.raises(APIError):
            codec.decode(token, changed)

    with pytest.raises(APIError):
        CursorCodec(token_bytes(32)).decode(token, scope)
