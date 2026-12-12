# BikeScout - Tactical Intelligence for Cyclists
# Copyright (C) 2026 hifly81 (https://github.com/hifly81/bikescout)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

import pytest

from bikescout import auth, ride_log


def _result(distance_km: float = 25.0) -> dict:
    return {"status": "Success", "info": {"distance_km": distance_km}}


def test_create_and_authenticate_user() -> None:
    user = auth.create_user("Rider.One", "password123")

    assert user["username"] == "rider.one"
    assert user["id"] > 0
    authenticated = auth.authenticate("rider.one", "password123")
    assert authenticated is not None
    assert authenticated["id"] == user["id"]
    assert auth.authenticate("RIDER.ONE", "password123") is not None
    assert auth.authenticate("rider.one", "wrong-password") is None
    assert auth.authenticate("missing", "password123") is None


def test_password_hash_is_salted_and_not_plaintext() -> None:
    first = auth.hash_password("password123")
    second = auth.hash_password("password123")

    assert first != second
    assert "password123" not in first
    assert auth.verify_password("password123", first) is True
    assert auth.verify_password("password123", second) is True
    assert auth.verify_password("other", first) is False
    assert auth.verify_password("password123", "not-a-hash") is False


def test_duplicate_username_is_case_insensitive() -> None:
    auth.create_user("rider", "password123")

    with pytest.raises(ValueError, match="already exists"):
        auth.create_user("RIDER", "password123")


@pytest.mark.parametrize("username", ["ab", "with space", "with@symbol", "x" * 33])
def test_invalid_usernames_are_rejected(username: str) -> None:
    with pytest.raises(ValueError):
        auth.create_user(username, "password123")


@pytest.mark.parametrize("password", ["short", "1234567"])
def test_short_passwords_are_rejected(password: str) -> None:
    with pytest.raises(ValueError, match="at least"):
        auth.create_user("rider", password)


def test_first_account_purges_rides_saved_before_accounts() -> None:
    legacy_ride = ride_log.save_ride(prompt="Legacy", briefing="Before accounts", result=_result())

    user = auth.create_user("rider", "password123")

    assert ride_log.get_ride(legacy_ride) is None
    assert ride_log.list_rides(user_id=user["id"]) == []


def test_second_account_keeps_other_users_rides() -> None:
    first = auth.create_user("first", "password123")
    ride_id = ride_log.save_ride(
        user_id=first["id"],
        prompt="Keep me",
        briefing="Owned by first",
        result=_result(),
    )

    second = auth.create_user("second", "password123")

    assert ride_log.get_ride(ride_id, user_id=first["id"]) is not None
    assert ride_log.get_ride(ride_id, user_id=second["id"]) is None


def test_knowledge_settings_round_trip() -> None:
    user = auth.create_user("rider", "password123")

    stored = auth.get_user(user["id"])
    assert stored is not None
    assert stored["knowledge_enabled"] is True
    assert stored["knowledge_disabled_keys"] == []
    assert auth.set_user_knowledge_enabled(user["id"], False) is True
    stored = auth.get_user(user["id"])
    assert stored is not None
    assert stored["knowledge_enabled"] is False
    assert auth.set_user_knowledge_key_enabled(user["id"], "complexity", False) is True
    stored = auth.get_user(user["id"])
    assert stored is not None
    assert stored["knowledge_disabled_keys"] == ["complexity"]
    assert auth.set_user_knowledge_key_enabled(user["id"], "complexity", True) is True
    stored = auth.get_user(user["id"])
    assert stored is not None
    assert stored["knowledge_disabled_keys"] == []
    assert auth.set_user_knowledge_key_enabled(user["id"], "", False) is False
    assert auth.set_user_knowledge_key_enabled(user["id"], "complexity", False) is True
    assert auth.reset_user_knowledge(user["id"]) is True
    stored = auth.get_user(user["id"])
    assert stored is not None
    assert stored["knowledge_reset_at"] is not None
    assert stored["knowledge_disabled_keys"] == []
