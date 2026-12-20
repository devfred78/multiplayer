import asyncio
import json
import struct
import uuid

import bcrypt
import pytest

try:
    import msgpack
    _MSGPACK_AVAILABLE = True
except ImportError:
    msgpack = None
    _MSGPACK_AVAILABLE = False

from multiplayer import GameState, SaveFormat, UserRole
from multiplayer.game import Game, GameGroup, User
from multiplayer.save import Save
from multiplayer.server import (
    DEFAULT_PERSISTENCE_PERIODICITY,
    PROTOCOL_VERSION,
    SERVICE_NAME,
    AccessLevel,
    ClientSession,
    GameServer,
)


class FakeWriter:
    """Minimal asyncio.StreamWriter stand-in capturing framed messages."""

    def __init__(self):
        self.buffer = bytearray()
        self.closed = False

    def write(self, data):
        self.buffer.extend(data)

    async def drain(self):
        return None

    def close(self):
        self.closed = True

    def get_extra_info(self, name):
        return ("127.0.0.1", 12345)


def _decode_messages(buffer):
    messages = []
    offset = 0
    while offset + 4 <= len(buffer):
        (length,) = struct.unpack(">I", bytes(buffer[offset : offset + 4]))
        offset += 4
        body = bytes(buffer[offset : offset + length])
        offset += length
        try:
            messages.append(json.loads(body.decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError):
            if _MSGPACK_AVAILABLE:
                messages.append(msgpack.unpackb(body, raw=False))
            else:
                raise
    return messages


def _make_session(server, level=AccessLevel.BASE):
    writer = FakeWriter()
    session = ClientSession("session-test", writer, ("127.0.0.1", 12345))
    session.access_level = level
    server._sessions[session.session_id] = session
    return session, writer


def _dispatch(server, session, msg_type, payload=None):
    message = {"type": msg_type, "version": PROTOCOL_VERSION, "payload": payload or {}}
    asyncio.run(server._dispatch(session, message))
    return _decode_messages(session.writer.buffer)[-1]


async def _dispatch_async(server, session, msg_type, payload=None):
    """Dispatches a request from an already running event loop."""
    message = {"type": msg_type, "version": PROTOCOL_VERSION, "payload": payload or {}}
    await server._dispatch(session, message)
    return _decode_messages(session.writer.buffer)[-1]


def test_server_instantiation_defaults():
    server = GameServer(name="Test Server")
    assert server.name == "Test Server"
    assert server.port == 65432
    assert server.use_tls is False
    assert server.password_required is False
    assert server.orphan_games_allowed is True
    assert server.unauthenticated_game_creation_allowed is True


def test_invalid_unencrypted_port():
    with pytest.raises(ValueError):
        GameServer(port=5000, unencrypted_port=5000)


def test_tls_without_certificate_raises():
    with pytest.raises(ValueError):
        GameServer(use_tls=True)


def test_discovery_response_structure():
    server = GameServer(name="Disco", port=50000)
    response = server.build_discovery_response()
    assert response["type"] == "DISCOVERY_RESPONSE"
    assert response["service_name"] == SERVICE_NAME
    assert response["version"] == PROTOCOL_VERSION
    assert response["service_port"] == 50000
    assert response["password_required"] is False


def test_framing_roundtrip():
    message = {"type": "GAME_LIST", "version": PROTOCOL_VERSION, "payload": {}}
    framed = GameServer._encode_message(message, binary=False)
    (length,) = struct.unpack(">I", framed[:4])
    assert length == len(framed) - 4
    assert GameServer._decode_body(framed[4:]) == message


def test_unsupported_version_rejected():
    server = GameServer()
    session, _ = _make_session(server)
    asyncio.run(
        server._dispatch(session, {"type": "GAME_LIST", "version": 1, "payload": {}})
    )
    response = _decode_messages(session.writer.buffer)[-1]
    assert response["payload"]["error_code"] == "UNSUPPORTED_VERSION"


def test_player_create_and_list():
    server = GameServer()
    session, _ = _make_session(server)
    created = _dispatch(server, session, "PLAYER_CREATE", {"name": "Guest", "is_default": True})
    assert created["type"] == "PLAYER_CREATE_RESPONSE"
    assert created["payload"]["success"] is True
    player_id = created["payload"]["player_id"]

    listed = _dispatch(server, session, "PLAYER_LIST")
    players = listed["payload"]["players"]
    assert len(players) == 1
    assert players[0]["player_id"] == player_id
    assert players[0]["is_default"] is True


def test_player_update_renames_a_player():
    server = GameServer()
    session, _ = _make_session(server)
    created = _dispatch(server, session, "PLAYER_CREATE", {"name": "Guest"})
    player_id = created["payload"]["player_id"]

    updated = _dispatch(server, session, "PLAYER_UPDATE", {"player_id": player_id, "name": "Alice"})

    assert updated["payload"]["success"] is True
    assert server._players[player_id].name == "Alice"
    missing = _dispatch(server, session, "PLAYER_UPDATE", {"player_id": player_id})
    assert missing["payload"]["error_code"] == "INVALID_NAME"


def test_player_update_resets_the_state_of_a_player_out_of_any_game():
    server = GameServer()
    session, _ = _make_session(server)
    created = _dispatch(
        server, session, "PLAYER_CREATE", {"name": "Guest", "attributes": {"score": 12}}
    )
    player_id = created["payload"]["player_id"]
    player = server._players[player_id]
    player.static_state["colour"] = "white"
    game_id = _dispatch(server, session, "GAME_CREATE", {"name": "Game"})["payload"]["game_id"]
    _dispatch(
        server, session, "GAME_JOIN",
        {"game_id": game_id, "player_id": player_id, "role": "OBSERVER"},
    )

    refused = _dispatch(
        server, session, "PLAYER_UPDATE", {"player_id": player_id, "reset_state": True}
    )

    assert refused["payload"]["error_code"] == "ALREADY_IN_GAME"
    assert player.dynamic_state == {"score": 12}

    _dispatch(server, session, "GAME_LEAVE", {"game_id": game_id, "player_id": player_id})
    reset = _dispatch(
        server, session, "PLAYER_UPDATE", {"player_id": player_id, "reset_state": True}
    )

    assert reset["payload"]["success"] is True
    assert player.static_state == {}
    assert player.dynamic_state == {}
    assert player.name == "Guest"


def test_server_auth_required_then_granted():
    server = GameServer(password="secret")
    session, _ = _make_session(server, level=AccessLevel.OPEN)
    # A BASE-level request is rejected while still at OPEN level.
    rejected = _dispatch(server, session, "PLAYER_LIST")
    assert rejected["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"

    bad = _dispatch(server, session, "SERVER_AUTH", {"password": "wrong"})
    assert bad["payload"]["success"] is False
    assert bad["payload"]["error_code"] == "INVALID_PASSWORD"

    ok = _dispatch(server, session, "SERVER_AUTH", {"password": "secret"})
    assert ok["payload"]["success"] is True
    assert ok["payload"]["access_level"] == "BASE"
    assert session.access_level == AccessLevel.BASE


def test_changing_server_password_disconnects_all_clients():
    server = GameServer(password="old-secret")
    admin_session, admin_writer = _make_session(server, level=AccessLevel.ADMIN)
    admin_session.session_id = "admin-session"
    server._sessions[admin_session.session_id] = server._sessions.pop("session-test")
    _, client_writer = _make_session(server, level=AccessLevel.BASE)

    response = _dispatch(
        server, admin_session, "SERVER_CONFIG_SET", {"server_password": "new-secret"}
    )

    assert response["payload"]["success"] is True
    assert admin_writer.closed is True
    assert client_writer.closed is True
    assert server._server_hash is not None
    assert bcrypt.checkpw(b"new-secret", server._server_hash.encode())


def test_changing_server_name_disconnects_all_clients():
    server = GameServer(name="Old name")
    admin_session, admin_writer = _make_session(server, level=AccessLevel.ADMIN)
    admin_session.session_id = "admin-name-session"
    server._sessions[admin_session.session_id] = server._sessions.pop("session-test")
    _, client_writer = _make_session(server, level=AccessLevel.BASE)

    response = _dispatch(
        server, admin_session, "SERVER_CONFIG_SET", {"name": "New name"}
    )

    assert response["payload"]["success"] is True
    assert response["payload"]["updated_fields"] == ["name"]
    assert server.name == "New name"
    assert admin_writer.closed is True
    assert client_writer.closed is True


def test_game_create_join_and_control():
    server = GameServer()
    session, _ = _make_session(server)
    _dispatch(server, session, "PLAYER_CREATE", {"name": "Alice", "is_default": True})

    created = _dispatch(server, session, "GAME_CREATE", {"name": "Chess", "turn_based": True})
    game_id = created["payload"]["game_id"]
    assert created["payload"]["success"] is True

    joined = _dispatch(server, session, "GAME_JOIN", {"game_id": game_id, "role": "PLAYER"})
    assert joined["payload"]["success"] is True

    started = _dispatch(
        server,
        session,
        "GAME_CONTROL",
        {"game_id": game_id, "player_id": "x", "action": "START"},
    )
    assert started["payload"]["success"] is True

    state = _dispatch(server, session, "GAME_STATE_GET", {"game_id": game_id})
    assert state["payload"]["state"]["status"] == "IN_PROGRESS"


@pytest.mark.parametrize(
    "first_role, second_role",
    [("PLAYER", "PLAYER"), ("PLAYER", "OBSERVER"), ("OBSERVER", "PLAYER"), ("OBSERVER", "OBSERVER")],
)
def test_player_cannot_join_a_second_game(first_role, second_role):
    server = GameServer()
    session, _ = _make_session(server)
    _dispatch(server, session, "PLAYER_CREATE", {"name": "Alice", "is_default": True})
    first = _dispatch(server, session, "GAME_CREATE", {"name": "First"})["payload"]["game_id"]
    second = _dispatch(server, session, "GAME_CREATE", {"name": "Second"})["payload"]["game_id"]

    joined = _dispatch(server, session, "GAME_JOIN", {"game_id": first, "role": first_role})
    assert joined["payload"]["success"] is True

    refused = _dispatch(server, session, "GAME_JOIN", {"game_id": second, "role": second_role})
    assert refused["payload"]["success"] is False
    assert refused["payload"]["error_code"] == "ALREADY_IN_GAME"
    assert server._game_roles[second] == {}
    assert server._games[second].players == ()
    assert server._games[second].observers == ()


def test_user_joins_several_games_with_distinct_players():
    user = _register_user(server := GameServer(), "multi_game_user")
    try:
        session = _login(server, "multi-game-session", "multi_game_user")
        games = [
            _dispatch(server, session, "GAME_CREATE", {"name": name})["payload"]["game_id"]
            for name in ("Played", "Watched")
        ]
        player_ids = []
        for game_id, role in zip(games, ("PLAYER", "OBSERVER")):
            created = _dispatch(server, session, "PLAYER_CREATE", {"name": role.title()})
            player_id = created["payload"]["player_id"]
            player_ids.append(player_id)
            joined = _dispatch(
                server,
                session,
                "GAME_JOIN",
                {"game_id": game_id, "player_id": player_id, "role": role},
            )
            assert joined["payload"]["success"] is True

        assert user.players_id == player_ids
        assert server._game_roles[games[0]] == {player_ids[0]: "PLAYER"}
        assert server._game_roles[games[1]] == {player_ids[1]: "OBSERVER"}
        assert session.joined_games == set(games)
    finally:
        User._existing_usernames.discard("multi_game_user")


def test_game_control_start_requires_min_players():
    server = GameServer()
    session, _ = _make_session(server)
    _dispatch(server, session, "PLAYER_CREATE", {"name": "Alice", "is_default": True})

    created = _dispatch(server, session, "GAME_CREATE", {"name": "Duel", "min_players": 2})
    game_id = created["payload"]["game_id"]
    assert created["payload"]["success"] is True
    assert server._games[game_id].min_players == 2

    listed = _dispatch(server, session, "GAME_LIST", {})
    summary = next(g for g in listed["payload"]["games"] if g["game_id"] == game_id)
    assert summary["min_players"] == 2

    _dispatch(server, session, "GAME_JOIN", {"game_id": game_id, "role": "PLAYER"})
    refused = _dispatch(
        server, session, "GAME_CONTROL", {"game_id": game_id, "action": "START"}
    )
    assert refused["payload"]["success"] is False
    assert refused["payload"]["error_code"] == "NOT_ENOUGH_PLAYERS"
    assert server._games[game_id].game_state == GameState.PENDING


def test_game_summary_caps_min_players_by_max_players():
    server = GameServer()
    session, _ = _make_session(server)
    created = _dispatch(
        server, session, "GAME_CREATE", {"name": "Capped", "min_players": 6, "max_players": 4}
    )
    game_id = created["payload"]["game_id"]
    listed = _dispatch(server, session, "GAME_LIST", {})
    summary = next(g for g in listed["payload"]["games"] if g["game_id"] == game_id)
    assert summary["min_players"] == 4


def test_game_create_rejects_invalid_min_players():
    server = GameServer()
    session, _ = _make_session(server)
    created = _dispatch(server, session, "GAME_CREATE", {"name": "Bad", "min_players": "two"})
    assert created["payload"]["success"] is False
    assert created["payload"]["error_code"] == "INVALID_DATA"


def test_admin_can_disable_orphan_game_creation():
    server = GameServer()
    session, _ = _make_session(server, level=AccessLevel.ADMIN)

    updated = _dispatch(
        server, session, "SERVER_CONFIG_SET", {"orphan_games_allowed": False}
    )
    assert updated["payload"]["success"] is True
    assert "orphan_games_allowed" in updated["payload"]["updated_fields"]

    rejected = _dispatch(server, session, "GAME_CREATE", {"name": "Orphan"})
    assert rejected["payload"]["success"] is False
    assert rejected["payload"]["error_code"] == "ORPHAN_GAMES_DISABLED"

    listed = _dispatch(server, session, "SERVER_CONFIG_GET")
    assert listed["payload"]["config"]["orphan_games_allowed"] is False


def test_admin_can_disable_unauthenticated_game_creation():
    server = GameServer()
    admin_session, _ = _make_session(server, level=AccessLevel.ADMIN)
    updated = _dispatch(
        server,
        admin_session,
        "SERVER_CONFIG_SET",
        {"unauthenticated_game_creation_allowed": False},
    )
    assert updated["payload"]["success"] is True

    guest_session, _ = _make_session(server, level=AccessLevel.BASE)
    guest_session.session_id = "guest-session"
    server._sessions[guest_session.session_id] = server._sessions.pop("session-test")
    rejected = _dispatch(server, guest_session, "GAME_CREATE", {"name": "Guest game"})
    assert rejected["payload"]["error_code"] == "AUTHENTICATION_REQUIRED"

    user = User("authenticated_game_creator", "secret")
    server._users[user.username] = user
    guest_session.user = user
    guest_session.access_level = AccessLevel.PLAYER
    created = _dispatch(server, guest_session, "GAME_CREATE", {"name": "User game"})
    assert created["payload"]["success"] is True


def test_admin_can_disable_unauthenticated_player_join():
    server = GameServer()
    session, _ = _make_session(server, level=AccessLevel.ADMIN)
    game = _dispatch(server, session, "GAME_CREATE", {"name": "Private players"})
    game_id = game["payload"]["game_id"]
    player = _dispatch(server, session, "PLAYER_CREATE", {"name": "Guest"})
    player_id = player["payload"]["player_id"]

    _dispatch(
        server,
        session,
        "SERVER_CONFIG_SET",
        {"unauthenticated_player_join_allowed": False},
    )
    rejected = _dispatch(
        server,
        session,
        "GAME_JOIN",
        {"game_id": game_id, "role": "PLAYER", "player_id": player_id},
    )
    assert rejected["payload"]["error_code"] == "AUTHENTICATION_REQUIRED"

    _dispatch(
        server,
        session,
        "SERVER_CONFIG_SET",
        {"unauthenticated_observer_join_allowed": False},
    )
    observed = _dispatch(
        server,
        session,
        "GAME_JOIN",
        {"game_id": game_id, "role": "OBSERVER", "player_id": player_id},
    )
    assert observed["payload"]["error_code"] == "AUTHENTICATION_REQUIRED"


def test_game_creator_can_add_game_to_group_at_base_level():
    server = GameServer()
    session, _ = _make_session(server, level=AccessLevel.BASE)
    group = GameGroup("Private group", password="group-secret")
    server._groups[group.ID] = group

    created = _dispatch(server, session, "GAME_CREATE", {"name": "Chess"})
    game_id = created["payload"]["game_id"]

    rejected = _dispatch(
        server,
        session,
        "GROUP_ADD_GAME",
        {"group_id": group.ID, "game_id": game_id, "group_password": "wrong"},
    )
    assert rejected["payload"]["error_code"] == "INVALID_GROUP_PASSWORD"

    added = _dispatch(
        server,
        session,
        "GROUP_ADD_GAME",
        {"group_id": group.ID, "game_id": game_id, "group_password": "group-secret"},
    )
    assert added["payload"]["success"] is True
    assert group.games[0] == game_id


def test_base_can_list_protected_group_games_with_password():
    server = GameServer()
    group = GameGroup("Protected group", password="group-secret")
    game = Game("Grouped game")
    group.add_game(game)
    server._groups[group.ID] = group
    server._games[game.ID] = game

    session, _ = _make_session(server, level=AccessLevel.BASE)
    denied = _dispatch(server, session, "GAME_LIST", {"group_id": group.ID})
    assert denied["payload"]["error_code"] == "INVALID_GROUP_PASSWORD"

    allowed = _dispatch(
        server,
        session,
        "GAME_LIST",
        {"group_id": group.ID, "group_password": "group-secret"},
    )
    assert allowed["payload"]["success"] is True
    assert allowed["payload"]["games"][0]["game_id"] == game.ID

    admin_session, _ = _make_session(server, level=AccessLevel.ADMIN)
    admin_session.session_id = "server-admin-session"
    server._sessions[admin_session.session_id] = server._sessions.pop("session-test")
    admin_allowed = _dispatch(server, admin_session, "GAME_LIST", {"group_id": group.ID})
    assert admin_allowed["payload"]["success"] is True


@pytest.mark.parametrize("email", ["", "login@example.com"])
def test_user_login_grants_player_level(email):
    server = GameServer()
    # Register a user directly in the server registry.
    username = "login_with_email" if email else "login_user"
    user = User(username=username, password="pwd", email=email)
    server._users[user.username] = user

    session, _ = _make_session(server)
    response = _dispatch(
        server, session, "USER_LOGIN", {"username": username, "password": "pwd"}
    )
    assert response["payload"]["success"] is True
    assert response["payload"]["access_level"] == "PLAYER"
    if email:
        assert response["payload"]["email"] == email
    else:
        assert "email" not in response["payload"]
    assert session.access_level == AccessLevel.PLAYER

    bad = _dispatch(
        server, session, "USER_LOGIN", {"username": username, "password": "bad"}
    )
    # Already authenticated takes precedence over invalid credentials.
    assert bad["payload"]["success"] is False
    assert "email" not in bad["payload"]


def test_persistence_path_defaults():
    server = GameServer(persistence_mode=SaveFormat.SQLITE)
    assert str(server.persistence_path).endswith("server_data.db")
    server_json = GameServer(persistence_mode=SaveFormat.JSON)
    assert str(server_json.persistence_path).endswith("server_data.json")


def test_start_bootstraps_default_server_admin(tmp_path):
    async def exercise():
        server = GameServer(port=0, persistence_mode=SaveFormat.JSON,
                            persistence_path=tmp_path / "server.json")
        await server.start()
        try:
            admin = server._users["admin"]
            assert admin.role.name == "SERVER_ADMIN"
            assert bcrypt.checkpw(b"admin", admin.hash.encode())
        finally:
            await server.stop()

    asyncio.run(exercise())


def test_start_keeps_persisted_server_admin(tmp_path):
    path = tmp_path / "server.json"
    async def exercise():
        first = GameServer(port=0, persistence_mode=SaveFormat.JSON, persistence_path=path)
        await first.start()
        await first.stop()

        second = GameServer(port=0, persistence_mode=SaveFormat.JSON, persistence_path=path)
        await second.start()
        try:
            assert len([u for u in second._users.values()
                        if u.role.name == "SERVER_ADMIN"]) == 1
        finally:
            await second.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("save_format", [SaveFormat.JSON, SaveFormat.SQLITE])
def test_save_persistence_drops_deleted_objects(tmp_path, save_format):
    path = tmp_path / f"server.{save_format.value}"
    async def exercise():
        first = GameServer(port=0, persistence_mode=save_format, persistence_path=path)
        await first.start()
        user = User(username="to_delete", password="secret")
        first._users[user.username] = user
        first._save_persistence()

        first._users.pop(user.username)
        await first.stop()
        User._existing_usernames.discard("to_delete")

        second = GameServer(port=0, persistence_mode=save_format, persistence_path=path)
        await second.start()
        try:
            assert "to_delete" not in second._users
        finally:
            await second.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("save_format", [SaveFormat.JSON, SaveFormat.SQLITE])
def test_restored_groups_keep_the_ids_of_the_games_of_the_server(tmp_path, save_format):
    path = tmp_path / f"server.{save_format.value}"
    async def exercise():
        first = GameServer(port=0, persistence_mode=save_format, persistence_path=path)
        await first.start()
        group = GameGroup("Persisted group")
        games = [Game("First game"), Game("Second game")]
        for game in games:
            group.add_game(game)
            first._games[game.ID] = game
        first._groups[group.ID] = group
        group_only = Game("Group only game")
        group.add_game(group_only)
        first._save_persistence()
        await first.stop()

        second = GameServer(port=0, persistence_mode=save_format, persistence_path=path)
        await second.start()
        try:
            restored = second._groups[group.ID]
            # The game unknown by the server was not saved: its ID is dropped.
            assert restored.games == (games[0].ID, games[1].ID)
            assert all(game_id in second._games for game_id in restored.games)
        finally:
            await second.stop()

    asyncio.run(exercise())


def test_persistence_periodicity_defaults_and_validation():
    server = GameServer()
    assert server.persistence_periodicity == DEFAULT_PERSISTENCE_PERIODICITY
    assert server.persistence_periodicity == 0

    custom = GameServer(persistence_periodicity=42)
    assert custom.persistence_periodicity == 42

    with pytest.raises(ValueError):
        GameServer(persistence_periodicity=-1)

    with pytest.raises(ValueError):
        GameServer(persistence_periodicity="10")  # type: ignore

    with pytest.raises(ValueError):
        GameServer(persistence_periodicity=True)  # type: ignore


def test_server_config_get_and_set_persistence_periodicity():
    server = GameServer(persistence_periodicity=100)
    admin_session, _ = _make_session(server, level=AccessLevel.ADMIN)

    config_res = _dispatch(server, admin_session, "SERVER_CONFIG_GET")
    assert config_res["payload"]["success"] is True
    assert config_res["payload"]["config"]["persistence_periodicity"] == 100

    set_res = _dispatch(
        server, admin_session, "SERVER_CONFIG_SET", {"persistence_periodicity": 30}
    )
    assert set_res["payload"]["success"] is True
    assert "persistence_periodicity" in set_res["payload"]["updated_fields"]
    assert server.persistence_periodicity == 30

    # Test invalid values for persistence_periodicity
    bad_res_neg = _dispatch(
        server, admin_session, "SERVER_CONFIG_SET", {"persistence_periodicity": -5}
    )
    assert bad_res_neg["payload"]["success"] is False
    assert bad_res_neg["payload"]["error_code"] == "INVALID_DATA"

    bad_res_str = _dispatch(
        server, admin_session, "SERVER_CONFIG_SET", {"persistence_periodicity": "30"}
    )
    assert bad_res_str["payload"]["success"] is False
    assert bad_res_str["payload"]["error_code"] == "INVALID_DATA"

    bad_res_bool = _dispatch(
        server, admin_session, "SERVER_CONFIG_SET", {"persistence_periodicity": False}
    )
    assert bad_res_bool["payload"]["success"] is False
    assert bad_res_bool["payload"]["error_code"] == "INVALID_DATA"


def test_persistence_can_be_enabled_and_disabled_at_runtime(tmp_path):
    path = tmp_path / "runtime.json"
    server = GameServer(persistence_path=path)
    admin_session, _ = _make_session(server, level=AccessLevel.ADMIN)

    config = _dispatch(server, admin_session, "SERVER_CONFIG_GET")["payload"]["config"]
    assert config["persistence_enabled"] is False

    enabled = _dispatch(
        server, admin_session, "SERVER_CONFIG_SET", {"persistence_enabled": True}
    )
    assert enabled["payload"]["success"] is True
    assert "persistence_enabled" in enabled["payload"]["updated_fields"]
    assert server.persistence_enabled is True
    server.save_persistence()
    saved = Save(path, SaveFormat.JSON).load_server_config()
    assert saved["persistence_mode"] == "json"
    assert saved["persistence_path"] == str(path)

    disabled = _dispatch(
        server, admin_session, "SERVER_CONFIG_SET", {"persistence_enabled": False}
    )
    assert disabled["payload"]["success"] is True
    assert server.persistence_enabled is False
    assert Save(path, SaveFormat.JSON).load_server_config()["persistence_mode"] is None

    invalid = _dispatch(
        server, admin_session, "SERVER_CONFIG_SET", {"persistence_enabled": "yes"}
    )
    assert invalid["payload"]["success"] is False
    assert invalid["payload"]["error_code"] == "INVALID_DATA"


def test_runtime_persistence_survives_a_restart(tmp_path):
    path = tmp_path / "restart.json"
    username = "runtime_persisted"

    async def exercise():
        server = GameServer(port=0, persistence_path=path)
        await server.start()
        try:
            admin_session, _ = _make_session(server, level=AccessLevel.ADMIN)
            await _dispatch_async(
                server,
                admin_session,
                "SERVER_CONFIG_SET",
                {"persistence_enabled": True},
            )
            created = await _dispatch_async(
                server,
                admin_session,
                "USER_CREATE",
                {"username": username, "password": "secret"},
            )
            assert created["payload"]["success"] is True
        finally:
            await server.stop()

        restarted = GameServer(port=0, persistence_path=path)
        await restarted.start()
        try:
            assert restarted.persistence_enabled is True
            saved_users = {user.username for user in Save(path, SaveFormat.JSON).load(User)}
            assert username in saved_users
        finally:
            await restarted.stop()

    asyncio.run(exercise())
    User._existing_usernames.discard(username)


def test_cyclic_persistence_loop_saves_periodically(tmp_path):
    path = tmp_path / "server_cyclic.json"

    async def exercise():
        # Start server with short periodicity (1 second)
        server = GameServer(
            port=0,
            persistence_mode=SaveFormat.JSON,
            persistence_path=path,
            persistence_periodicity=1,
        )
        await server.start()
        try:
            assert server._persistence_task is not None
            # Add user directly into in-memory dictionary without explicit save
            user = User(username="cyclic_user", password="secret")
            server._users[user.username] = user

            # Check that file doesn't have the user yet (or wait a bit for cycle)
            await asyncio.sleep(1.3)

            # Read saved file from disk while server is still running
            reader = Save(path, SaveFormat.JSON)
            saved_users = {u.username: u for u in reader.load(User)}
            assert "cyclic_user" in saved_users
        finally:
            await server.stop()
            User._existing_usernames.discard("cyclic_user")

    asyncio.run(exercise())


def test_persistence_periodicity_persists_across_restart(tmp_path):
    path = tmp_path / "server_config_persist.json"

    async def exercise():
        first = GameServer(
            port=0,
            persistence_mode=SaveFormat.JSON,
            persistence_path=path,
            persistence_periodicity=250,
        )
        await first.start()
        await first.stop()

        second = GameServer(
            port=0,
            persistence_mode=SaveFormat.JSON,
            persistence_path=path,
        )
        await second.start()
        try:
            assert second.persistence_periodicity == 250
        finally:
            await second.stop()

    asyncio.run(exercise())


def test_save_persistence_method_and_protocol(tmp_path):
    path = tmp_path / "server_immediate_save.json"

    server = GameServer(
        port=0,
        persistence_mode=SaveFormat.JSON,
        persistence_path=path,
    )
    try:
        user = User(username="admin_saved_user", password="secret")
        server._users[user.username] = user

        # Trigger save_persistence directly
        server.save_persistence()

        # Verify saved immediately on disk
        reader = Save(path, SaveFormat.JSON)
        saved_users = {u.username: u for u in reader.load(User)}
        assert "admin_saved_user" in saved_users

        # Test SERVER_PERSISTENCE_SAVE via admin session
        admin_session, _ = _make_session(server, level=AccessLevel.ADMIN)
        user2 = User(username="admin_saved_user2", password="secret")
        server._users[user2.username] = user2

        res = _dispatch(server, admin_session, "SERVER_PERSISTENCE_SAVE")
        assert res["payload"]["success"] is True
        assert "saved_at" in res["payload"]

        reader = Save(path, SaveFormat.JSON)
        saved_users = {u.username: u for u in reader.load(User)}
        assert "admin_saved_user2" in saved_users

        # Test permission denied for non-admin
        player_session, _ = _make_session(server, level=AccessLevel.PLAYER)
        res_denied = _dispatch(server, player_session, "SERVER_PERSISTENCE_SAVE")
        assert res_denied["payload"]["success"] is False
        assert res_denied["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"
    finally:
        User._existing_usernames.discard("admin_saved_user")
        User._existing_usernames.discard("admin_saved_user2")


def test_save_persistence_when_disabled():
    # Server with persistence disabled (persistence_mode=None)
    server = GameServer(persistence_mode=None)
    # Calling save_persistence should have no effect (no error, no exception)
    server.save_persistence()

    admin_session, _ = _make_session(server, level=AccessLevel.ADMIN)
    res = _dispatch(server, admin_session, "SERVER_PERSISTENCE_SAVE")
    assert res["payload"]["success"] is False
    assert res["payload"]["error_code"] == "PERSISTENCE_ERROR"


def _make_named_session(server, session_id, level=AccessLevel.BASE):
    writer = FakeWriter()
    session = ClientSession(session_id, writer, ("127.0.0.1", 12345))
    session.access_level = level
    server._sessions[session.session_id] = session
    return session


def _game_with_participant(server):
    creator = _make_named_session(server, "creator-session")
    _dispatch(server, creator, "PLAYER_CREATE", {"name": "Creator", "is_default": True})
    created = _dispatch(server, creator, "GAME_CREATE", {"name": "Visible game"})
    game_id = created["payload"]["game_id"]
    joiner = _make_named_session(server, "joiner-session")
    _dispatch(server, joiner, "PLAYER_CREATE", {"name": "Bob", "is_default": True})
    _dispatch(server, joiner, "GAME_JOIN", {"game_id": game_id, "role": "OBSERVER"})
    return creator, game_id


def test_participants_visibility_defaults_to_disabled():
    server = GameServer()
    admin = _make_named_session(server, "admin-session", AccessLevel.ADMIN)
    config = _dispatch(server, admin, "SERVER_CONFIG_GET")
    assert config["payload"]["config"]["participants_visible_to_all"] is False


def test_participants_hidden_from_other_clients_by_default():
    server = GameServer()
    _, game_id = _game_with_participant(server)
    other = _make_named_session(server, "other-session", AccessLevel.GROUP_ADMIN)

    denied = _dispatch(server, other, "GAME_PARTICIPANTS_LIST", {"game_id": game_id})
    assert denied["type"] == "GAME_PARTICIPANTS_LIST_RESPONSE"
    assert denied["payload"]["success"] is False
    assert denied["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"


def test_participants_visible_to_creator_and_admin():
    server = GameServer()
    creator, game_id = _game_with_participant(server)
    admin = _make_named_session(server, "admin-session", AccessLevel.ADMIN)

    for session in (creator, admin):
        listed = _dispatch(server, session, "GAME_PARTICIPANTS_LIST", {"game_id": game_id})
        assert listed["payload"]["success"] is True
        assert listed["payload"]["game_id"] == game_id
        assert [
            (item["name"], item["role"]) for item in listed["payload"]["participants"]
        ] == [("Bob", "OBSERVER")]


def test_participants_visible_to_creator_user_from_another_session():
    server = GameServer()
    user = User("participants_creator", "secret")
    server._users[user.username] = user
    try:
        first = _make_named_session(server, "first-session", AccessLevel.PLAYER)
        first.user = user
        created = _dispatch(server, first, "GAME_CREATE", {"name": "User game"})
        game_id = created["payload"]["game_id"]

        second = _make_named_session(server, "second-session", AccessLevel.PLAYER)
        second.user = user
        listed = _dispatch(server, second, "GAME_PARTICIPANTS_LIST", {"game_id": game_id})
        assert listed["payload"]["success"] is True
        assert listed["payload"]["participants"] == []
    finally:
        User._existing_usernames.discard("participants_creator")


def test_participants_visible_to_all_when_enabled():
    server = GameServer()
    _, game_id = _game_with_participant(server)
    admin = _make_named_session(server, "admin-session", AccessLevel.ADMIN)
    updated = _dispatch(
        server, admin, "SERVER_CONFIG_SET", {"participants_visible_to_all": True}
    )
    assert "participants_visible_to_all" in updated["payload"]["updated_fields"]
    assert server.participants_visible_to_all is True

    guest = _make_named_session(server, "guest-session")
    listed = _dispatch(server, guest, "GAME_PARTICIPANTS_LIST", {"game_id": game_id})
    assert listed["payload"]["success"] is True
    assert [item["name"] for item in listed["payload"]["participants"]] == ["Bob"]


def test_participants_visibility_rejects_invalid_value():
    server = GameServer()
    admin = _make_named_session(server, "admin-session", AccessLevel.ADMIN)
    rejected = _dispatch(
        server, admin, "SERVER_CONFIG_SET", {"participants_visible_to_all": "yes"}
    )
    assert rejected["payload"]["success"] is False
    assert rejected["payload"]["error_code"] == "INVALID_DATA"
    assert server.participants_visible_to_all is False


def test_participants_list_unknown_game():
    server = GameServer()
    session = _make_named_session(server, "any-session", AccessLevel.ADMIN)
    missing = _dispatch(server, session, "GAME_PARTICIPANTS_LIST", {"game_id": "unknown"})
    assert missing["payload"]["error_code"] == "GAME_NOT_FOUND"


def test_participants_carry_the_values_of_the_player_creation_form():
    server = GameServer()
    template_id = _create_chess_template(server)
    _register_user(server, "options_alice")
    _register_user(server, "options_bob")
    try:
        alice = _login(server, "options-alice-session", "options_alice")
        bob = _login(server, "options-bob-session", "options_bob")
        game_id = _dispatch(
            server,
            alice,
            "GAME_CREATE",
            {"name": "Chess", "factory_template_id": template_id},
        )["payload"]["game_id"]
        form = _dispatch(server, bob, "GAME_FACTORY_GET", {"game_id": game_id})
        colour_id = form["payload"]["options"][0]["option_id"]
        for session, colour in ((alice, "white"), (bob, "black")):
            joined = _dispatch(
                server,
                session,
                "GAME_FACTORY_JOIN",
                {"game_id": game_id, "values": {colour_id: colour}},
            )
            assert joined["payload"]["success"] is True

        listed = _dispatch(
            server, alice, "GAME_PARTICIPANTS_LIST", {"game_id": game_id}
        )
        assert [
            [(option["name"], option["value"]) for option in participant["options"]]
            for participant in listed["payload"]["participants"]
        ] == [
            [("Color", "white"), ("Nickname", "options_alice")],
            [("Color", "black"), ("Nickname", "options_bob")],
        ]
        first_options = listed["payload"]["participants"][0]["options"]
        assert first_options[0]["target"] == "STATIC"
        assert first_options[0]["attribute"] is None
        assert first_options[1]["target"] == "ATTRIBUTE"
        assert first_options[1]["attribute"] == "name"
        assert first_options[0]["hide"] is True
        assert first_options[1]["hide"] is False
    finally:
        User._existing_usernames.discard("options_alice")
        User._existing_usernames.discard("options_bob")


def test_participants_visibility_persists_across_restart(tmp_path):
    path = tmp_path / "server_participants_visibility.json"

    async def exercise():
        first = GameServer(port=0, persistence_mode=SaveFormat.JSON, persistence_path=path)
        await first.start()
        first.participants_visible_to_all = True
        await first.stop()

        second = GameServer(port=0, persistence_mode=SaveFormat.JSON, persistence_path=path)
        await second.start()
        try:
            assert second.participants_visible_to_all is True
        finally:
            await second.stop()

    asyncio.run(exercise())


def test_participants_visible_to_an_administrator_of_the_group_of_the_game():
    server = GameServer()
    _, game_id = _game_with_participant(server)
    group = GameGroup("Administered group")
    other_group = GameGroup("Other group")
    server._groups[group.ID] = group
    server._groups[other_group.ID] = other_group
    group.add_game(server._games[game_id])
    group_admin = User("participants_group_admin", "secret")
    other_admin = User("participants_other_group_admin", "secret")
    try:
        group_admin.groups_id.append(group.ID)
        other_admin.groups_id.append(other_group.ID)

        allowed = _make_named_session(server, "group-admin-session", AccessLevel.GROUP_ADMIN)
        allowed.user = group_admin
        listed = _dispatch(server, allowed, "GAME_PARTICIPANTS_LIST", {"game_id": game_id})
        assert listed["payload"]["success"] is True
        assert [item["name"] for item in listed["payload"]["participants"]] == ["Bob"]

        denied = _make_named_session(server, "other-admin-session", AccessLevel.GROUP_ADMIN)
        denied.user = other_admin
        refused = _dispatch(server, denied, "GAME_PARTICIPANTS_LIST", {"game_id": game_id})
        assert refused["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"
    finally:
        User._existing_usernames.discard("participants_group_admin")
        User._existing_usernames.discard("participants_other_group_admin")


def _register_user(server, username, password="secret"):
    user = User(username, password)
    server._users[user.username] = user
    return user


def _login(server, session_id, username, password="secret"):
    session = _make_named_session(server, session_id)
    response = _dispatch(
        server, session, "USER_LOGIN", {"username": username, "password": password}
    )
    assert response["payload"]["success"] is True
    return session


def _game_with_account_and_guest(server, username):
    """Creates a game joined by a user account as player and a guest as observer."""
    user = _register_user(server, username)
    account = _login(server, "account-session", username)
    _dispatch(server, account, "PLAYER_CREATE", {"name": username, "is_default": True})
    created = _dispatch(server, account, "GAME_CREATE", {"name": "Kept game", "max_players": 2})
    game_id = created["payload"]["game_id"]
    joined = _dispatch(server, account, "GAME_JOIN", {"game_id": game_id, "role": "PLAYER"})
    assert joined["payload"]["success"] is True
    guest = _make_named_session(server, "guest-session")
    _dispatch(server, guest, "PLAYER_CREATE", {"name": "Guest", "is_default": True})
    watched = _dispatch(server, guest, "GAME_JOIN", {"game_id": game_id, "role": "OBSERVER"})
    assert watched["payload"]["success"] is True
    return user, account, guest, game_id


def test_disconnection_only_removes_the_guest_players_from_their_games():
    server = GameServer()
    try:
        user, account, guest, game_id = _game_with_account_and_guest(server, "kept_player")

        for session in (account, guest):
            server._close_session(session)
            server._sessions.pop(session.session_id, None)

        game = server._games[game_id]
        assert server._game_roles[game_id] == {user.players_id[0]: "PLAYER"}
        assert game.players == (user.players_id[0],)
        assert game.observers == ()
    finally:
        User._existing_usernames.discard("kept_player")


def test_a_logged_out_account_player_stays_in_its_games_on_disconnection():
    server = GameServer()
    try:
        user, account, _, game_id = _game_with_account_and_guest(server, "logged_out_player")
        _dispatch(server, account, "USER_LOGOUT")

        server._close_session(account)

        assert server._game_roles[game_id].get(user.players_id[0]) == "PLAYER"
    finally:
        User._existing_usernames.discard("logged_out_player")


def test_login_takes_back_the_games_of_the_account():
    server = GameServer()
    try:
        user, account, _, game_id = _game_with_account_and_guest(server, "returning_player")
        server._close_session(account)
        server._sessions.pop(account.session_id, None)

        returning = _login(server, "returning-session", "returning_player")

        assert game_id in returning.joined_games
        left = _dispatch(
            server, returning, "GAME_LEAVE", {"game_id": game_id, "player_id": user.players_id[0]}
        )
        assert left["payload"]["success"] is True
        assert user.players_id[0] not in server._game_roles[game_id]
        assert game_id not in returning.joined_games
    finally:
        User._existing_usernames.discard("returning_player")


def test_deleting_an_account_removes_its_player_from_its_games():
    server = GameServer()
    try:
        user, account, _, game_id = _game_with_account_and_guest(server, "deleted_player")
        server._close_session(account)
        server._sessions.pop(account.session_id, None)
        admin = _make_named_session(server, "admin-session", AccessLevel.ADMIN)

        deleted = _dispatch(server, admin, "USER_DELETE", {"username": "deleted_player"})

        assert deleted["payload"]["success"] is True
        assert user.players_id[0] not in server._game_roles[game_id]
        assert server._games[game_id].players == ()
        assert game_id not in server._game_creator_user
    finally:
        User._existing_usernames.discard("deleted_player")


def test_the_creator_user_controls_its_game_from_another_session():
    server = GameServer()
    try:
        _, account, _, game_id = _game_with_account_and_guest(server, "controlling_creator")
        server._close_session(account)
        server._sessions.pop(account.session_id, None)

        returning = _login(server, "returning-session", "controlling_creator")
        started = _dispatch(
            server, returning, "GAME_CONTROL", {"game_id": game_id, "action": "START"}
        )

        assert started["payload"]["success"] is True
    finally:
        User._existing_usernames.discard("controlling_creator")


@pytest.mark.parametrize("save_format", [SaveFormat.JSON, SaveFormat.SQLITE])
def test_the_participants_of_the_accounts_survive_a_restart(tmp_path, save_format):
    path = tmp_path / f"server_participants.{save_format.value}"
    first = GameServer(persistence_mode=save_format, persistence_path=path)
    try:
        user, _, _, game_id = _game_with_account_and_guest(first, "restored_player")
        # Same order as ``stop``: the connections are closed, then the data saved.
        for session in list(first._sessions.values()):
            first._close_session(session)
        first._sessions.clear()
        first._save_persistence()

        second = GameServer(persistence_mode=save_format, persistence_path=path)
        second._load_persistence()

        game = second._games[game_id]
        assert second._game_roles[game_id] == {user.players_id[0]: "PLAYER"}
        assert game.players == (user.players_id[0],)
        assert user.players_id[0] in second._players
        assert game.observers == ()
        assert second._game_creator_user[game_id] == "restored_player"

        returning = _login(second, "returning-session", "restored_player")
        assert game_id in returning.joined_games
        listed = _dispatch(second, returning, "GAME_PARTICIPANTS_LIST", {"game_id": game_id})
        assert listed["payload"]["success"] is True
        assert [
            (item["player_id"], item["role"]) for item in listed["payload"]["participants"]
        ] == [(user.players_id[0], "PLAYER")]
    finally:
        User._existing_usernames.discard("restored_player")


@pytest.mark.parametrize("save_format", [SaveFormat.JSON, SaveFormat.SQLITE])
def test_only_the_players_of_the_accounts_are_persisted(tmp_path, save_format):
    path = tmp_path / f"server_guests.{save_format.value}"
    first = GameServer(persistence_mode=save_format, persistence_path=path)
    try:
        user, _, _, game_id = _game_with_account_and_guest(first, "saved_account")
        guest_ids = set(first._players) - set(user.players_id)
        assert guest_ids
        first._save_persistence()

        second = GameServer(persistence_mode=save_format, persistence_path=path)
        second._load_persistence()

        assert set(second._players) == set(user.players_id)
        assert game_id in second._games
    finally:
        User._existing_usernames.discard("saved_account")


def test_player_created_by_an_authenticated_user_is_kept_by_the_account():
    server = GameServer()
    try:
        user = _register_user(server, "creating_user")
        guest_session = _make_named_session(server, "creating-session")
        guest = _dispatch(server, guest_session, "PLAYER_CREATE", {"name": "Before login"})
        guest_id = guest["payload"]["player_id"]
        _dispatch(
            server,
            guest_session,
            "USER_LOGIN",
            {"username": "creating_user", "password": "secret"},
        )
        created = _dispatch(server, guest_session, "PLAYER_CREATE", {"name": "After login"})

        assert user.players_id == [created["payload"]["player_id"]]
        assert guest_id not in user.players_id
    finally:
        User._existing_usernames.discard("creating_user")


def test_login_attaches_the_active_players_of_the_user():
    server = GameServer()
    try:
        user = _register_user(server, "attached_user")
        first = _login(server, "first-session", "attached_user")
        first_player = _dispatch(server, first, "PLAYER_CREATE", {"name": "One"})
        second_player = _dispatch(server, first, "PLAYER_CREATE", {"name": "Two"})
        ids = [first_player["payload"]["player_id"], second_player["payload"]["player_id"]]
        server._close_session(first)
        server._sessions.pop(first.session_id, None)

        session = _make_named_session(server, "second-session")
        response = _dispatch(
            server, session, "USER_LOGIN", {"username": "attached_user", "password": "secret"}
        )

        assert response["payload"]["success"] is True
        assert "player_id" not in response["payload"]
        assert [p["player_id"] for p in response["payload"]["players"]] == ids
        assert set(session.players) == set(ids)
        # Without a default player, the first attached player becomes it.
        assert session.resolve_default_player_id() == ids[0]
        assert user.players_id == ids
    finally:
        User._existing_usernames.discard("attached_user")


def test_login_keeps_the_default_player_of_the_session():
    server = GameServer()
    try:
        user = _register_user(server, "default_keeper")
        user.players_id.append(_dispatch(
            server, _make_named_session(server, "other"), "PLAYER_CREATE", {"name": "Account"}
        )["payload"]["player_id"])
        session = _make_named_session(server, "keeper-session")
        guest = _dispatch(server, session, "PLAYER_CREATE", {"name": "Guest", "is_default": True})
        guest_id = guest["payload"]["player_id"]

        _dispatch(
            server, session, "USER_LOGIN", {"username": "default_keeper", "password": "secret"}
        )

        assert session.resolve_default_player_id() == guest_id
        listed = _dispatch(server, session, "PLAYER_LIST")
        assert {p["player_id"] for p in listed["payload"]["players"]} == {
            guest_id,
            user.players_id[0],
        }
    finally:
        User._existing_usernames.discard("default_keeper")


def test_logout_detaches_the_players_of_the_user():
    server = GameServer()
    try:
        user = _register_user(server, "detached_user")
        session = _make_named_session(server, "detached-session")
        guest = _dispatch(server, session, "PLAYER_CREATE", {"name": "Guest"})
        guest_id = guest["payload"]["player_id"]
        _dispatch(
            server, session, "USER_LOGIN", {"username": "detached_user", "password": "secret"}
        )
        owned = _dispatch(server, session, "PLAYER_CREATE", {"name": "Owned", "is_default": True})
        owned_id = owned["payload"]["player_id"]
        created = _dispatch(server, session, "GAME_CREATE", {"name": "Detached game"})
        game_id = created["payload"]["game_id"]
        _dispatch(server, session, "GAME_JOIN", {"game_id": game_id, "role": "PLAYER"})

        logged_out = _dispatch(server, session, "USER_LOGOUT")

        assert logged_out["payload"]["success"] is True
        assert set(session.players) == {guest_id}
        assert session.resolve_default_player_id() is None
        assert game_id not in session.joined_games
        assert user.players_id == [owned_id]
        assert owned_id in server._players
        assert server._game_roles[game_id] == {owned_id: "PLAYER"}
    finally:
        User._existing_usernames.discard("detached_user")


def test_user_update_ignores_the_former_player_fields():
    server = GameServer()
    try:
        _register_user(server, "renamed_user")
        admin = _make_named_session(server, "admin-session", AccessLevel.ADMIN)
        updated = _dispatch(
            server,
            admin,
            "USER_UPDATE",
            {
                "username": "renamed_user",
                "email": "new@example.com",
                "player_name": "Ignored",
                "attributes": {"avatar": "mage"},
            },
        )
        assert updated["payload"]["success"] is True
        assert server._users["renamed_user"].email == "new@example.com"
        assert server._players == {}
    finally:
        User._existing_usernames.discard("renamed_user")


def test_any_connected_client_can_list_all_accounts():
    """A client at the base access level reads every account and its groups."""
    server = GameServer()
    username = "listed_account"
    try:
        user = _register_user(server, username)
        user.role = UserRole.GROUP_ADMIN
        user.groups_id.append("group-1")
        user.email = "listed@example.org"

        guest, _ = _make_session(server, level=AccessLevel.BASE)
        listed = _dispatch(server, guest, "USER_LIST_ALL")

        assert listed["payload"]["success"] is True
        assert listed["payload"]["users"] == [
            {
                "username": username,
                "role": "GROUP_ADMIN",
                "managed_groups": ["group-1"],
            }
        ]
        group_admin, _ = _make_session(server, level=AccessLevel.GROUP_ADMIN)
        assert _dispatch(server, group_admin, "USER_LIST_ALL")["payload"] == listed["payload"]

        admin, _ = _make_session(server, level=AccessLevel.ADMIN)
        accounts = _dispatch(server, admin, "USER_LIST_ALL")["payload"]["users"]
        assert accounts == [{**listed["payload"]["users"][0], "email": user.email}]
    finally:
        User._existing_usernames.discard(username)


def test_an_unauthenticated_client_cannot_list_all_accounts():
    """A client which did not pass the server password is still refused."""
    server = GameServer(password="secret")
    session, _ = _make_session(server, level=AccessLevel.OPEN)

    refused = _dispatch(server, session, "USER_LIST_ALL")

    assert refused["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"


def test_user_create_ignores_attributes_and_creates_no_player():
    server = GameServer()
    try:
        admin = _make_named_session(server, "admin-session", AccessLevel.ADMIN)
        created = _dispatch(
            server,
            admin,
            "USER_CREATE",
            {"username": "created_user", "password": "secret", "attributes": {"avatar": "warrior"}},
        )
        assert created["payload"]["success"] is True
        assert server._users["created_user"].players_id == []
        assert server._players == {}
    finally:
        User._existing_usernames.discard("created_user")


def test_garbage_collection_removes_the_players_only_in_finished_games():
    server = GameServer()
    try:
        user = _register_user(server, "collected_user")
        session = _login(server, "collected-session", "collected_user")
        finished = _dispatch(server, session, "PLAYER_CREATE", {"name": "Finished"})
        finished_id = finished["payload"]["player_id"]
        waiting = _dispatch(server, session, "PLAYER_CREATE", {"name": "Waiting"})
        waiting_id = waiting["payload"]["player_id"]
        active = _dispatch(server, session, "PLAYER_CREATE", {"name": "Active"})
        active_id = active["payload"]["player_id"]

        over = _dispatch(server, session, "GAME_CREATE", {"name": "Over"})["payload"]["game_id"]
        running = _dispatch(server, session, "GAME_CREATE", {"name": "Running"})["payload"]["game_id"]
        _dispatch(server, session, "GAME_JOIN", {"game_id": over, "role": "PLAYER", "player_id": finished_id})
        _dispatch(server, session, "GAME_JOIN", {"game_id": running, "role": "OBSERVER", "player_id": active_id})
        server._games[over].start()
        server._games[over].stop()

        server._collect_finished_players()

        assert finished_id not in server._players
        assert finished_id not in session.players
        assert user.players_id == [waiting_id, active_id]
        assert {waiting_id, active_id} <= set(server._players)
        # The finished game keeps its participants for its results.
        assert finished_id in server._games[over].players
    finally:
        User._existing_usernames.discard("collected_user")


def test_garbage_collection_removes_the_unreachable_players_without_game():
    server = GameServer()
    try:
        user = _register_user(server, "unreachable_user")
        account = _login(server, "account-session", "unreachable_user")
        owned = _dispatch(server, account, "PLAYER_CREATE", {"name": "Owned"})
        owned_id = owned["payload"]["player_id"]
        guest_session = _make_named_session(server, "guest-session")
        closed = _dispatch(server, guest_session, "PLAYER_CREATE", {"name": "Closed"})
        closed_id = closed["payload"]["player_id"]
        open_session = _make_named_session(server, "open-session")
        waiting = _dispatch(server, open_session, "PLAYER_CREATE", {"name": "Waiting"})
        waiting_id = waiting["payload"]["player_id"]
        for session in (account, guest_session):
            server._close_session(session)
            server._sessions.pop(session.session_id, None)

        server._collect_finished_players()

        # The guest of the closed session can no longer be reached.
        assert closed_id not in server._players
        # The player of the account and the one of the open session are kept.
        assert {owned_id, waiting_id} <= set(server._players)
        assert user.players_id == [owned_id]
    finally:
        User._existing_usernames.discard("unreachable_user")


def test_player_list_all_reports_the_players_of_the_accounts_as_persistent():
    server = GameServer()
    try:
        _register_user(server, "persistent_user")
        session = _login(server, "persistent-session", "persistent_user")
        owned = _dispatch(server, session, "PLAYER_CREATE", {"name": "Owned"})["payload"]["player_id"]
        guest = _dispatch(
            server, _make_named_session(server, "guest"), "PLAYER_CREATE", {"name": "Guest"}
        )["payload"]["player_id"]
        admin = _make_named_session(server, "admin-session", AccessLevel.ADMIN)

        listed = _dispatch(server, admin, "PLAYER_LIST_ALL")

        persistence = {p["player_id"]: p["is_persistent"] for p in listed["payload"]["players"]}
        assert persistence == {owned: True, guest: False}
    finally:
        User._existing_usernames.discard("persistent_user")


# ---------------------------------------------------------------------- #
# Protocol revision 2.1: protocol information and player factories
# ---------------------------------------------------------------------- #
_CHESS_OPTIONS = [
    {
        "type": "LIST", "name": "Color", "choices": ["white", "black"],
        "default": "%%RANDOM_CHOICE%%", "unicity": True, "hide": True, "target": "STATIC",
    },
    {
        "type": "TEXT", "name": "Nickname", "default": "%%USERNAME%%",
        "unicity": True, "target": "ATTRIBUTE", "attribute": "name",
    },
]


def _create_chess_template(server):
    admin = _make_named_session(server, "template-admin", AccessLevel.ADMIN)
    created = _dispatch(
        server, admin, "FACTORY_TEMPLATE_CREATE", {"name": "Chess", "options": _CHESS_OPTIONS}
    )
    assert created["payload"]["success"] is True
    return created["payload"]["template_id"]


def test_protocol_info_is_available_at_open_level():
    server = GameServer(password="secret")
    session, _ = _make_session(server, AccessLevel.OPEN)
    response = _dispatch(server, session, "PROTOCOL_INFO")
    assert response["type"] == "PROTOCOL_INFO_RESPONSE"
    assert response["payload"]["success"] is True
    assert response["payload"]["version"] == 2
    assert response["payload"]["revision"] == "2.4"
    assert response["payload"]["features"] == ["player_factory", "game_factory"]
    assert isinstance(response["payload"]["library_version"], str)
    assert response["payload"]["library_version"]


def test_discovery_response_announces_the_revision():
    assert GameServer().build_discovery_response()["revision"] == "2.4"


def test_player_create_with_static_and_dynamic_attributes():
    server = GameServer()
    session, _ = _make_session(server)
    created = _dispatch(server, session, "PLAYER_CREATE", {
        "name": "Alice",
        "static_attributes": {"color": "blue"},
        "dynamic_attributes": {"score": 0},
        "attributes": {"lives": 3},
    })
    player = server._players[created["payload"]["player_id"]]
    assert player.static_state == {"color": "blue"}
    assert player.dynamic_state == {"score": 0, "lives": 3}
    conflict = _dispatch(server, session, "PLAYER_CREATE", {
        "name": "Bob", "dynamic_attributes": {"score": 0}, "attributes": {"score": 1},
    })
    assert conflict["payload"]["error_code"] == "INVALID_DATA"
    malformed = _dispatch(server, session, "PLAYER_CREATE", {"name": "Bob", "static_attributes": []})
    assert malformed["payload"]["error_code"] == "INVALID_DATA"


def test_factory_template_management_requires_admin():
    server = GameServer()
    session, _ = _make_session(server)
    denied = _dispatch(
        server, session, "FACTORY_TEMPLATE_CREATE", {"name": "Chess", "options": []}
    )
    assert denied["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"


def test_factory_template_crud():
    server = GameServer()
    template_id = _create_chess_template(server)
    session, _ = _make_session(server)
    listed = _dispatch(server, session, "FACTORY_TEMPLATE_LIST")
    assert listed["payload"]["templates"] == [
        {
            "template_id": template_id,
            "factory_type": "player_factory",
            "name": "Chess",
            "options_count": 2,
        }
    ]
    details = _dispatch(server, session, "FACTORY_TEMPLATE_GET", {"template_id": template_id})
    assert details["payload"]["name"] == "Chess"
    assert details["payload"]["options"][1]["default"] == "%%USERNAME%%"
    assert details["payload"]["options"][1]["key"] == "Nickname"
    assert details["payload"]["options"][0]["hide"] is True
    assert details["payload"]["options"][1]["hide"] is False

    admin = _make_named_session(server, "crud-admin", AccessLevel.ADMIN)
    renamed = _dispatch(
        server, admin, "FACTORY_TEMPLATE_UPDATE", {"template_id": template_id, "name": "Chess 2"}
    )
    assert renamed["payload"]["success"] is True
    assert renamed["payload"]["option_ids"] == [
        option["option_id"] for option in details["payload"]["options"]
    ]
    replaced = _dispatch(server, admin, "FACTORY_TEMPLATE_UPDATE", {
        "template_id": template_id, "options": _CHESS_OPTIONS[:1],
    })
    assert len(replaced["payload"]["option_ids"]) == 1
    assert replaced["payload"]["option_ids"][0] != details["payload"]["options"][0]["option_id"]
    empty = _dispatch(server, admin, "FACTORY_TEMPLATE_UPDATE", {"template_id": template_id})
    assert empty["payload"]["error_code"] == "INVALID_DATA"

    deleted = _dispatch(server, admin, "FACTORY_TEMPLATE_DELETE", {"template_id": template_id})
    assert deleted["payload"]["success"] is True
    missing = _dispatch(server, session, "FACTORY_TEMPLATE_GET", {"template_id": template_id})
    assert missing["payload"]["error_code"] == "FACTORY_TEMPLATE_NOT_FOUND"
    actions = [entry["action"] for entry in server._audit_log]
    assert actions == [
        "FACTORY_TEMPLATE_CREATE",
        "FACTORY_TEMPLATE_UPDATE",
        "FACTORY_TEMPLATE_UPDATE",
        "FACTORY_TEMPLATE_DELETE",
    ]


def test_factory_template_create_reports_the_invalid_option():
    server = GameServer()
    admin, _ = _make_session(server, AccessLevel.ADMIN)
    invalid = _dispatch(server, admin, "FACTORY_TEMPLATE_CREATE", {"name": "Bad", "options": [
        _CHESS_OPTIONS[0],
        {"type": "RANGE", "name": "Level", "target": "ATTRIBUTE", "attribute": "name"},
    ]})
    assert invalid["payload"]["error_code"] == "INVALID_OPTION"
    assert invalid["payload"]["details"]["option_index"] == 1
    duplicate = _dispatch(server, admin, "FACTORY_TEMPLATE_CREATE", {
        "name": "Bad", "options": [_CHESS_OPTIONS[0], _CHESS_OPTIONS[0]],
    })
    assert duplicate["payload"]["error_code"] == "OPTION_ALREADY_EXISTS"
    assert duplicate["payload"]["details"]["option_index"] == 1
    assert server._factory_templates == {}


def test_game_create_with_unknown_template_creates_no_game():
    server = GameServer()
    session, _ = _make_session(server)
    response = _dispatch(
        server, session, "GAME_CREATE", {"name": "Chess", "factory_template_id": "unknown"}
    )
    assert response["payload"]["error_code"] == "FACTORY_TEMPLATE_NOT_FOUND"
    assert server._games == {}


def test_game_factory_get_and_join_with_notifications():
    server = GameServer(name="srv")
    try:
        template_id = _create_chess_template(server)
        _register_user(server, "factory_alice")
        _register_user(server, "factory_bob")
        alice = _login(server, "alice-session", "factory_alice")
        bob = _login(server, "bob-session", "factory_bob")
        created = _dispatch(
            server, alice, "GAME_CREATE", {"name": "Chess", "factory_template_id": template_id}
        )
        game_id = created["payload"]["game_id"]
        listed = _dispatch(server, alice, "GAME_LIST")
        assert listed["payload"]["games"][0]["has_player_factory"] is True

        form = _dispatch(server, bob, "GAME_FACTORY_GET", {"game_id": game_id})
        assert form["payload"]["success"] is True
        nickname = form["payload"]["options"][1]
        assert nickname["proposed_value"] == "factory_bob" and nickname["exclusions"] == []
        assert form["payload"]["options"][0]["hide"] is True
        assert nickname["hide"] is False
        assert bob.factory_game_id == game_id

        color_id = form["payload"]["options"][0]["option_id"]
        joined = _dispatch(server, alice, "GAME_FACTORY_JOIN", {
            "game_id": game_id, "values": {color_id: "white"},
        })
        assert joined["payload"]["success"] is True
        assert joined["payload"]["name"] == "factory_alice"
        assert joined["payload"]["static_attributes"] == {"Color": "white"}
        player_id = joined["payload"]["player_id"]
        assert player_id in server._users["factory_alice"].players_id
        assert server._game_roles[game_id][player_id] == "PLAYER"

        notifications = [
            message for message in _decode_messages(bob.writer.buffer)
            if message["type"] == "GAME_FACTORY_UPDATED"
        ]
        assert notifications[-1]["payload"] == {
            "game_id": game_id,
            "options": [
                {"option_id": color_id, "exclusions": ["white"]},
                {"option_id": nickname["option_id"], "exclusions": ["factory_alice"]},
            ],
        }

        taken = _dispatch(server, bob, "GAME_FACTORY_JOIN", {
            "game_id": game_id, "values": {color_id: "white"},
        })
        assert taken["payload"]["error_code"] == "OPTION_VALUE_ALREADY_GIVEN"
        assert taken["payload"]["details"] == {"option_id": color_id, "value": "white"}
        unknown = _dispatch(
            server, bob, "GAME_FACTORY_JOIN", {"game_id": game_id, "values": {"x": 1}}
        )
        assert unknown["payload"]["error_code"] == "INVALID_OPTION_VALUE"
        assert unknown["payload"]["details"]["reason"] == "UNKNOWN_OPTION"

        second = _dispatch(server, bob, "GAME_FACTORY_JOIN", {"game_id": game_id})
        assert second["payload"]["static_attributes"] == {"Color": "black"}
        assert bob.factory_game_id is None
    finally:
        User._existing_usernames.discard("factory_alice")
        User._existing_usernames.discard("factory_bob")


def test_game_factory_requests_errors():
    server = GameServer()
    session, _ = _make_session(server)
    plain = _dispatch(server, session, "GAME_CREATE", {"name": "Plain"})["payload"]["game_id"]
    missing = _dispatch(server, session, "GAME_FACTORY_GET", {"game_id": "nope"})
    assert missing["payload"]["error_code"] == "GAME_NOT_FOUND"
    no_factory = _dispatch(server, session, "GAME_FACTORY_GET", {"game_id": plain})
    assert no_factory["payload"]["error_code"] == "NO_PLAYER_FACTORY"
    template_id = _create_chess_template(server)
    private = _dispatch(server, session, "GAME_CREATE", {
        "name": "Private", "password": "pw", "factory_template_id": template_id,
    })["payload"]["game_id"]
    wrong = _dispatch(server, session, "GAME_FACTORY_GET", {"game_id": private})
    assert wrong["payload"]["error_code"] == "INVALID_PASSWORD"
    right = _dispatch(server, session, "GAME_FACTORY_GET", {"game_id": private, "password": "pw"})
    assert right["payload"]["success"] is True
    guest_join = _dispatch(server, session, "GAME_FACTORY_JOIN", {"game_id": private})
    assert guest_join["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"


def test_game_start_ends_the_factory_subscriptions():
    server = GameServer()
    template_id = _create_chess_template(server)
    session, _ = _make_session(server)
    game_id = _dispatch(server, session, "GAME_CREATE", {
        "name": "Chess", "factory_template_id": template_id,
    })["payload"]["game_id"]
    _dispatch(server, session, "GAME_FACTORY_GET", {"game_id": game_id})
    assert session.factory_game_id == game_id
    _dispatch(server, session, "GAME_CONTROL", {"game_id": game_id, "action": "START"})
    assert session.factory_game_id is None


def test_game_join_checks_the_player_factory():
    server = GameServer()
    template_id = _create_chess_template(server)
    session, _ = _make_session(server)
    game_id = _dispatch(server, session, "GAME_CREATE", {
        "name": "Chess", "factory_template_id": template_id,
    })["payload"]["game_id"]
    _dispatch(server, session, "PLAYER_CREATE", {"name": "Plain", "is_default": True})
    lacking = _dispatch(server, session, "GAME_JOIN", {"game_id": game_id, "role": "PLAYER"})
    assert lacking["payload"]["error_code"] == "LACKING_OPTION"
    assert lacking["payload"]["details"]["reason"] == "ABSENT_FROM_PLAYER"
    _dispatch(server, session, "PLAYER_CREATE", {
        "name": "Fit", "is_default": True, "static_attributes": {"Color": "white"},
    })
    joined = _dispatch(server, session, "GAME_JOIN", {"game_id": game_id, "role": "PLAYER"})
    assert joined["payload"]["success"] is True


def test_factory_templates_survive_a_restart(tmp_path):
    path = tmp_path / "data.json"
    server = GameServer(persistence_mode=SaveFormat.JSON, persistence_path=path)
    template_id = _create_chess_template(server)
    session, _ = _make_session(server)
    game_id = _dispatch(server, session, "GAME_CREATE", {
        "name": "Chess", "factory_template_id": template_id,
    })["payload"]["game_id"]
    factory_id = server._games[game_id].player_factory.ID
    server.save_persistence()

    restored = GameServer(persistence_mode=SaveFormat.JSON, persistence_path=path)
    restored._load_persistence()
    assert restored._factory_templates[template_id].name == "Chess"
    assert restored._games[game_id].player_factory.ID == factory_id


# Change-triggered persistence


def test_persistence_on_change_config_field_and_validation():
    server = GameServer()
    assert server.persistence_on_change is False
    admin_session, _ = _make_session(server, level=AccessLevel.ADMIN)

    config = _dispatch(server, admin_session, "SERVER_CONFIG_GET")["payload"]["config"]
    assert config["persistence_on_change"] is False

    result = _dispatch(
        server, admin_session, "SERVER_CONFIG_SET", {"persistence_on_change": True}
    )
    assert result["payload"]["success"] is True
    assert "persistence_on_change" in result["payload"]["updated_fields"]
    assert server.persistence_on_change is True
    config = _dispatch(server, admin_session, "SERVER_CONFIG_GET")["payload"]["config"]
    assert config["persistence_on_change"] is True

    invalid = _dispatch(
        server, admin_session, "SERVER_CONFIG_SET", {"persistence_on_change": "yes"}
    )
    assert invalid["payload"]["success"] is False
    assert invalid["payload"]["error_code"] == "INVALID_DATA"
    assert server.persistence_on_change is True


@pytest.mark.parametrize("save_format", [SaveFormat.JSON, SaveFormat.SQLITE])
def test_persistence_on_change_setting_survives_restart(tmp_path, save_format):
    path = tmp_path / f"autosave_config.{save_format.value}"

    async def exercise():
        first = GameServer(port=0, persistence_mode=save_format, persistence_path=path)
        await first.start()
        try:
            admin_session, _ = _make_session(first, level=AccessLevel.ADMIN)
            result = await _dispatch_async(
                first, admin_session, "SERVER_CONFIG_SET", {"persistence_on_change": True}
            )
            assert result["payload"]["success"] is True
        finally:
            await first.stop()

        second = GameServer(port=0, persistence_mode=save_format, persistence_path=path)
        await second.start()
        try:
            assert second.persistence_on_change is True
        finally:
            await second.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("save_format", [SaveFormat.JSON, SaveFormat.SQLITE])
def test_persistence_on_change_saves_create_update_and_delete(tmp_path, save_format):
    path = tmp_path / f"autosave_mutations.{save_format.value}"
    username = f"autosaved_{save_format.value}"

    async def exercise():
        server = GameServer(port=0, persistence_mode=save_format, persistence_path=path)
        await server.start()
        try:
            admin_session, _ = _make_session(server, level=AccessLevel.ADMIN)
            await _dispatch_async(
                server, admin_session, "SERVER_CONFIG_SET", {"persistence_on_change": True}
            )

            created = await _dispatch_async(
                server,
                admin_session,
                "USER_CREATE",
                {"username": username, "password": "secret"},
            )
            assert created["payload"]["success"] is True
            saved = {user.username for user in Save(path, save_format).load(User)}
            assert username in saved

            updated = await _dispatch_async(
                server,
                admin_session,
                "USER_UPDATE",
                {"username": username, "role": "GROUP_ADMIN"},
            )
            assert updated["payload"]["success"] is True
            restored = {user.username: user for user in Save(path, save_format).load(User)}
            assert restored[username].role.name == "GROUP_ADMIN"

            deleted = await _dispatch_async(
                server, admin_session, "USER_DELETE", {"username": username}
            )
            assert deleted["payload"]["success"] is True
            saved = {user.username for user in Save(path, save_format).load(User)}
            assert username not in saved
        finally:
            await server.stop()
            User._existing_usernames.discard(username)

    asyncio.run(exercise())


@pytest.mark.parametrize("save_format", [SaveFormat.JSON, SaveFormat.SQLITE])
def test_persistence_on_change_disabled_keeps_the_previous_behavior(tmp_path, save_format):
    path = tmp_path / f"autosave_disabled.{save_format.value}"
    username = f"not_autosaved_{save_format.value}"

    async def exercise():
        server = GameServer(port=0, persistence_mode=save_format, persistence_path=path)
        await server.start()
        try:
            admin_session, _ = _make_session(server, level=AccessLevel.ADMIN)
            created = await _dispatch_async(
                server,
                admin_session,
                "USER_CREATE",
                {"username": username, "password": "secret"},
            )
            assert created["payload"]["success"] is True
            saved = {user.username for user in Save(path, save_format).load(User)}
            assert username not in saved
        finally:
            await server.stop()
            User._existing_usernames.discard(username)

        saved = {user.username for user in Save(path, save_format).load(User)}
        assert username in saved

    asyncio.run(exercise())


@pytest.mark.parametrize("save_format", [SaveFormat.JSON, SaveFormat.SQLITE])
def test_persistence_on_change_saves_after_garbage_collection(tmp_path, save_format):
    path = tmp_path / f"autosave_gc.{save_format.value}"
    username = f"gc_user_{save_format.value}"

    async def exercise():
        server = GameServer(
            port=0,
            persistence_mode=save_format,
            persistence_path=path,
            garbage_collection_periodicity=3600,
        )
        await server.start()
        try:
            admin_session, _ = _make_session(server, level=AccessLevel.ADMIN)
            await _dispatch_async(
                server, admin_session, "SERVER_CONFIG_SET", {"persistence_on_change": True}
            )
            created = await _dispatch_async(
                server,
                admin_session,
                "USER_CREATE",
                {"username": username, "password": "secret"},
            )
            assert created["payload"]["success"] is True

            session, _ = _make_session(server, level=AccessLevel.BASE)
            assert (await _dispatch_async(
                server, session, "USER_LOGIN", {"username": username, "password": "secret"}
            ))["payload"]["success"] is True
            player_id = (await _dispatch_async(
                server, session, "PLAYER_CREATE", {"name": "Doomed"}
            ))["payload"]["player_id"]
            game_id = (await _dispatch_async(
                server, session, "GAME_CREATE", {"name": "Finished"}
            ))["payload"]["game_id"]
            assert (await _dispatch_async(
                server,
                session,
                "GAME_JOIN",
                {"game_id": game_id, "player_id": player_id, "role": "PLAYER"},
            ))["payload"]["success"] is True
            assert (await _dispatch_async(
                server, session, "GAME_CONTROL", {"game_id": game_id, "action": "START"}
            ))["payload"]["success"] is True
            assert (await _dispatch_async(
                server, session, "GAME_CONTROL", {"game_id": game_id, "action": "STOP"}
            ))["payload"]["success"] is True

            assert player_id in server._players
            original_save = server._save_persistence
            saves = []
            server._save_persistence = lambda: saves.append(1)
            try:
                server._collect_finished_players()
            finally:
                server._save_persistence = original_save
            assert player_id not in server._players
            assert saves
        finally:
            await server.stop()
            User._existing_usernames.discard(username)

    asyncio.run(exercise())


@pytest.mark.parametrize("save_format", [SaveFormat.JSON, SaveFormat.SQLITE])
def test_persistence_on_change_saves_after_disconnection(tmp_path, save_format):
    path = tmp_path / f"autosave_disconnect.{save_format.value}"

    async def exercise():
        server = GameServer(port=0, persistence_mode=save_format, persistence_path=path)
        await server.start()
        try:
            session, _ = _make_session(server, level=AccessLevel.ADMIN)
            await _dispatch_async(
                server, session, "SERVER_CONFIG_SET", {"persistence_on_change": True}
            )
            game_id = (await _dispatch_async(
                server, session, "GAME_CREATE", {"name": "Auto"}
            ))["payload"]["game_id"]
            player_id = (await _dispatch_async(
                server, session, "PLAYER_CREATE", {"name": "Guest"}
            ))["payload"]["player_id"]
            joined = await _dispatch_async(
                server,
                session,
                "GAME_JOIN",
                {"game_id": game_id, "player_id": player_id, "role": "PLAYER"},
            )
            assert joined["payload"]["success"] is True

            def saved_participants():
                games = {game.ID: game for game in Save(path, save_format).load(Game)}
                return list(games[game_id].players)

            assert player_id in saved_participants()
            server._close_session(session)
            assert player_id not in saved_participants()
        finally:
            await server.stop()

    asyncio.run(exercise())


# ---------------------------------------------------------------------------
# Deletion of finished games
# ---------------------------------------------------------------------------
def _make_finished_game(server, creator=None):
    """Creates a finished game through the protocol, with one player."""
    creator = creator or _make_named_session(server, f"creator-{uuid.uuid4().hex[:8]}")
    name = f"Deleter-{uuid.uuid4().hex[:8]}"
    _dispatch(server, creator, "PLAYER_CREATE", {"name": name, "is_default": True})
    game_id = _dispatch(server, creator, "GAME_CREATE", {"name": "Finished"})["payload"][
        "game_id"
    ]
    joined = _dispatch(
        server, creator, "GAME_JOIN", {"game_id": game_id, "role": "PLAYER"}
    )
    assert joined["payload"]["success"] is True
    started = _dispatch(
        server, creator, "GAME_CONTROL", {"game_id": game_id, "action": "START"}
    )
    assert started["payload"]["success"] is True
    stopped = _dispatch(
        server, creator, "GAME_CONTROL", {"game_id": game_id, "action": "STOP"}
    )
    assert stopped["payload"]["success"] is True
    return creator, game_id


def _allow_deletion(server, admin, authority=0):
    return _dispatch(
        server,
        admin,
        "SERVER_CONFIG_SET",
        {
            "finished_game_deletion_allowed": True,
            "finished_game_deletion_authority": authority,
        },
    )


def test_finished_game_deletion_is_disabled_by_default():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    config = _dispatch(server, admin, "SERVER_CONFIG_GET")["payload"]["config"]
    assert config["finished_game_deletion_allowed"] is False
    assert config["finished_game_deletion_authority"] == 0

    _, game_id = _make_finished_game(server)
    refused = _dispatch(server, admin, "GAME_DELETE", {"game_id": game_id})
    assert refused["payload"]["success"] is False
    assert refused["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"
    assert game_id in server._games


def test_finished_game_deletion_setting_is_validated_and_exposed():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)

    updated = _allow_deletion(server, admin, authority=2)
    assert updated["payload"]["success"] is True
    assert "finished_game_deletion_allowed" in updated["payload"]["updated_fields"]
    assert "finished_game_deletion_authority" in updated["payload"]["updated_fields"]
    config = _dispatch(server, admin, "SERVER_CONFIG_GET")["payload"]["config"]
    assert config["finished_game_deletion_allowed"] is True
    assert config["finished_game_deletion_authority"] == 2

    for value in ("2", True, -1, 3):
        refused = _dispatch(
            server,
            admin,
            "SERVER_CONFIG_SET",
            {"finished_game_deletion_authority": value},
        )
        assert refused["payload"]["success"] is False
        assert refused["payload"]["error_code"] == "INVALID_DATA"
    assert server.finished_game_deletion_authority == 2

    for value in ("yes", 1):
        refused = _dispatch(
            server,
            admin,
            "SERVER_CONFIG_SET",
            {"finished_game_deletion_allowed": value},
        )
        assert refused["payload"]["success"] is False
        assert refused["payload"]["error_code"] == "INVALID_DATA"


def test_finished_game_deletion_setting_survives_a_restart(tmp_path):
    path = tmp_path / "deletion.json"
    server = GameServer(persistence_path=path, persistence_mode=SaveFormat.JSON)
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    assert _allow_deletion(server, admin, authority=2)["payload"]["success"] is True

    restarted = GameServer(persistence_path=path, persistence_mode=SaveFormat.JSON)
    restarted._load_persistence()
    assert restarted.finished_game_deletion_allowed is True
    assert restarted.finished_game_deletion_authority == 2


def test_only_a_finished_game_can_be_deleted():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    _allow_deletion(server, admin)
    pending_id = _dispatch(server, admin, "GAME_CREATE", {"name": "Pending"})["payload"][
        "game_id"
    ]

    refused = _dispatch(server, admin, "GAME_DELETE", {"game_id": pending_id})
    assert refused["payload"]["success"] is False
    assert refused["payload"]["error_code"] == "GAME_NOT_FINISHED"
    assert pending_id in server._games

    missing = _dispatch(server, admin, "GAME_DELETE", {"game_id": "unknown"})
    assert missing["payload"]["error_code"] == "GAME_NOT_FOUND"


def test_server_admin_may_delete_a_finished_game_when_allowed():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    creator, game_id = _make_finished_game(server)
    _allow_deletion(server, admin)

    deleted = _dispatch(server, admin, "GAME_DELETE", {"game_id": game_id})
    assert deleted["type"] == "GAME_DELETE_RESPONSE"
    assert deleted["payload"]["success"] is True
    assert game_id not in server._games
    assert game_id not in server._game_roles
    assert game_id not in server._game_creator_session
    assert creator.joined_games == set()


def test_group_admin_may_delete_a_finished_game_of_its_group():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    creator, game_id = _make_finished_game(server)
    group = GameGroup("Administered")
    other_group = GameGroup("Other")
    server._groups[group.ID] = group
    server._groups[other_group.ID] = other_group
    group.add_game(server._games[game_id])
    username = f"group_admin_{uuid.uuid4().hex[:8]}"
    account = User(username, "secret")
    account.groups_id.append(group.ID)
    server._users[username] = account
    other_account = User(f"other_{uuid.uuid4().hex[:8]}", "secret")
    other_account.groups_id.append(other_group.ID)
    server._users[other_account.username] = other_account
    try:
        _allow_deletion(server, admin, authority=1)

        wrong_admin = _make_named_session(server, "wrong", AccessLevel.GROUP_ADMIN)
        wrong_admin.user = other_account
        refused = _dispatch(server, wrong_admin, "GAME_DELETE", {"game_id": game_id})
        assert refused["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"

        refused = _dispatch(server, creator, "GAME_DELETE", {"game_id": game_id})
        assert refused["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"

        right_admin = _make_named_session(server, "right", AccessLevel.GROUP_ADMIN)
        right_admin.user = account
        assert (
            _dispatch(server, right_admin, "GAME_DELETE", {"game_id": game_id})[
                "payload"
            ]["success"]
            is True
        )
        assert game_id not in group.games
    finally:
        User._existing_usernames.discard(username)
        User._existing_usernames.discard(other_account.username)


def test_creator_may_delete_its_finished_game_at_the_base_level():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    creator, game_id = _make_finished_game(server)
    _allow_deletion(server, admin, authority=2)

    other = _make_named_session(server, "other", AccessLevel.BASE)
    refused = _dispatch(server, other, "GAME_DELETE", {"game_id": game_id})
    assert refused["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"

    deleted = _dispatch(server, creator, "GAME_DELETE", {"game_id": game_id})
    assert deleted["payload"]["success"] is True
    assert game_id not in server._games


def test_deleting_a_grouped_game_notifies_the_group_and_updates_the_factory():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    _, game_id = _make_finished_game(server)
    group = GameGroup("Notified")
    server._groups[group.ID] = group
    group.add_game(server._games[game_id])
    subscriber = _make_named_session(server, "subscriber")
    subscriber.subscribed_groups.add(group.ID)
    _allow_deletion(server, admin)

    assert (
        _dispatch(server, admin, "GAME_DELETE", {"game_id": game_id})["payload"][
            "success"
        ]
        is True
    )
    messages = _decode_messages(subscriber.writer.buffer)
    assert any(
        message.get("type") == "GROUP_GAME_REMOVED"
        and message["payload"]["game_id"] == game_id
        for message in messages
    )
    assert any(message.get("type") == "GAME_DELETED" for message in messages)


# ---------------------------------------------------------------------------
# Deletion of games which have not started
# ---------------------------------------------------------------------------
def _make_pending_game(server, creator=None):
    """Creates a pending game through the protocol, with one player."""
    creator = creator or _make_named_session(server, f"creator-{uuid.uuid4().hex[:8]}")
    name = f"Deleter-{uuid.uuid4().hex[:8]}"
    _dispatch(server, creator, "PLAYER_CREATE", {"name": name, "is_default": True})
    game_id = _dispatch(server, creator, "GAME_CREATE", {"name": "Pending"})["payload"][
        "game_id"
    ]
    joined = _dispatch(
        server, creator, "GAME_JOIN", {"game_id": game_id, "role": "PLAYER"}
    )
    assert joined["payload"]["success"] is True
    return creator, game_id


def _allow_pending_deletion(server, admin, authority=0):
    return _dispatch(
        server,
        admin,
        "SERVER_CONFIG_SET",
        {
            "pending_game_deletion_allowed": True,
            "pending_game_deletion_authority": authority,
        },
    )


def test_pending_game_deletion_is_disabled_by_default():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    config = _dispatch(server, admin, "SERVER_CONFIG_GET")["payload"]["config"]
    assert config["pending_game_deletion_allowed"] is False
    assert config["pending_game_deletion_authority"] == 0

    _, game_id = _make_pending_game(server)
    refused = _dispatch(server, admin, "GAME_DELETE_PENDING", {"game_id": game_id})
    assert refused["payload"]["success"] is False
    assert refused["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"
    assert game_id in server._games


def test_pending_game_deletion_setting_is_validated_and_exposed():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)

    updated = _allow_pending_deletion(server, admin, authority=2)
    assert updated["payload"]["success"] is True
    assert "pending_game_deletion_allowed" in updated["payload"]["updated_fields"]
    assert "pending_game_deletion_authority" in updated["payload"]["updated_fields"]
    config = _dispatch(server, admin, "SERVER_CONFIG_GET")["payload"]["config"]
    assert config["pending_game_deletion_allowed"] is True
    assert config["pending_game_deletion_authority"] == 2

    for value in ("2", True, -1, 3):
        refused = _dispatch(
            server,
            admin,
            "SERVER_CONFIG_SET",
            {"pending_game_deletion_authority": value},
        )
        assert refused["payload"]["success"] is False
        assert refused["payload"]["error_code"] == "INVALID_DATA"
    assert server.pending_game_deletion_authority == 2

    for value in ("yes", 1):
        refused = _dispatch(
            server,
            admin,
            "SERVER_CONFIG_SET",
            {"pending_game_deletion_allowed": value},
        )
        assert refused["payload"]["success"] is False
        assert refused["payload"]["error_code"] == "INVALID_DATA"


def test_pending_game_deletion_setting_survives_a_restart(tmp_path):
    path = tmp_path / "pending_deletion.json"
    server = GameServer(persistence_path=path, persistence_mode=SaveFormat.JSON)
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    assert _allow_pending_deletion(server, admin, authority=2)["payload"]["success"] is True

    restarted = GameServer(persistence_path=path, persistence_mode=SaveFormat.JSON)
    restarted._load_persistence()
    assert restarted.pending_game_deletion_allowed is True
    assert restarted.pending_game_deletion_authority == 2


def test_only_a_pending_game_can_be_deleted():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    _allow_pending_deletion(server, admin)
    pending_id = _dispatch(server, admin, "GAME_CREATE", {"name": "Pending"})["payload"][
        "game_id"
    ]

    started = _dispatch(
        server, admin, "GAME_CONTROL", {"game_id": pending_id, "action": "START"}
    )
    assert started["payload"]["success"] is True
    refused = _dispatch(server, admin, "GAME_DELETE_PENDING", {"game_id": pending_id})
    assert refused["payload"]["success"] is False
    assert refused["payload"]["error_code"] == "GAME_NOT_PENDING"
    assert pending_id in server._games

    finished_id = _make_finished_game(server)[1]
    refused = _dispatch(server, admin, "GAME_DELETE_PENDING", {"game_id": finished_id})
    assert refused["payload"]["error_code"] == "GAME_NOT_PENDING"

    missing = _dispatch(server, admin, "GAME_DELETE_PENDING", {"game_id": "unknown"})
    assert missing["payload"]["error_code"] == "GAME_NOT_FOUND"


def test_server_admin_may_delete_a_pending_game_when_allowed():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    creator, game_id = _make_pending_game(server)
    _allow_pending_deletion(server, admin)

    deleted = _dispatch(server, admin, "GAME_DELETE_PENDING", {"game_id": game_id})
    assert deleted["type"] == "GAME_DELETE_PENDING_RESPONSE"
    assert deleted["payload"]["success"] is True
    assert game_id not in server._games
    assert game_id not in server._game_roles
    assert game_id not in server._game_creator_session
    assert creator.joined_games == set()


def test_group_admin_may_delete_a_pending_game_of_its_group():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    creator, game_id = _make_pending_game(server)
    group = GameGroup("Administered")
    other_group = GameGroup("Other")
    server._groups[group.ID] = group
    server._groups[other_group.ID] = other_group
    group.add_game(server._games[game_id])
    username = f"group_admin_{uuid.uuid4().hex[:8]}"
    account = User(username, "secret")
    account.groups_id.append(group.ID)
    server._users[username] = account
    other_account = User(f"other_{uuid.uuid4().hex[:8]}", "secret")
    other_account.groups_id.append(other_group.ID)
    server._users[other_account.username] = other_account
    try:
        _allow_pending_deletion(server, admin, authority=1)

        wrong_admin = _make_named_session(server, "wrong", AccessLevel.GROUP_ADMIN)
        wrong_admin.user = other_account
        refused = _dispatch(server, wrong_admin, "GAME_DELETE_PENDING", {"game_id": game_id})
        assert refused["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"

        refused = _dispatch(server, creator, "GAME_DELETE_PENDING", {"game_id": game_id})
        assert refused["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"

        right_admin = _make_named_session(server, "right", AccessLevel.GROUP_ADMIN)
        right_admin.user = account
        assert (
            _dispatch(server, right_admin, "GAME_DELETE_PENDING", {"game_id": game_id})[
                "payload"
            ]["success"]
            is True
        )
        assert game_id not in group.games
    finally:
        User._existing_usernames.discard(username)
        User._existing_usernames.discard(other_account.username)


def test_creator_may_delete_its_pending_game_at_the_base_level():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    creator, game_id = _make_pending_game(server)
    _allow_pending_deletion(server, admin, authority=2)

    other = _make_named_session(server, "other", AccessLevel.BASE)
    refused = _dispatch(server, other, "GAME_DELETE_PENDING", {"game_id": game_id})
    assert refused["payload"]["error_code"] == "INSUFFICIENT_PERMISSIONS"

    deleted = _dispatch(server, creator, "GAME_DELETE_PENDING", {"game_id": game_id})
    assert deleted["payload"]["success"] is True
    assert game_id not in server._games


def test_deleting_a_grouped_pending_game_notifies_the_group_and_updates_the_factory():
    server = GameServer()
    admin = _make_named_session(server, "admin", AccessLevel.ADMIN)
    _, game_id = _make_pending_game(server)
    group = GameGroup("Notified")
    server._groups[group.ID] = group
    group.add_game(server._games[game_id])
    subscriber = _make_named_session(server, "subscriber")
    subscriber.subscribed_groups.add(group.ID)
    _allow_pending_deletion(server, admin)

    assert (
        _dispatch(server, admin, "GAME_DELETE_PENDING", {"game_id": game_id})["payload"][
            "success"
        ]
        is True
    )
    messages = _decode_messages(subscriber.writer.buffer)
    assert any(
        message.get("type") == "GROUP_GAME_REMOVED"
        and message["payload"]["game_id"] == game_id
        for message in messages
    )
    assert any(message.get("type") == "GAME_DELETED" for message in messages)



# --------------------------------------------------------------------------- #
# Protocol revision 2.4: permanent instance identifier
# --------------------------------------------------------------------------- #
def test_instance_id_is_a_generated_uuid():
    first, second = GameServer(), GameServer()
    assert str(uuid.UUID(first.instance_id)) == first.instance_id
    assert first.instance_id != second.instance_id


def test_explicit_instance_id_is_normalized_and_validated():
    identifier = "0F8FAD5B-D9CB-469F-A165-70867728950E"
    assert GameServer(instance_id=identifier).instance_id == identifier.lower()
    with pytest.raises(ValueError):
        GameServer(instance_id="not-a-uuid")


def test_instance_id_is_announced_to_clients():
    server = GameServer(password="secret")
    assert server.build_discovery_response()["instance_id"] == server.instance_id
    open_session, _ = _make_session(server, AccessLevel.OPEN)
    info = _dispatch(server, open_session, "PROTOCOL_INFO")
    assert info["payload"]["instance_id"] == server.instance_id
    admin_session, _ = _make_session(server, AccessLevel.ADMIN)
    server_info = _dispatch(server, admin_session, "SERVER_INFO_GET")
    assert server_info["payload"]["info"]["instance_id"] == server.instance_id


@pytest.mark.parametrize("save_format", [SaveFormat.JSON, SaveFormat.SQLITE])
def test_instance_id_survives_restarts_and_changes_of_configuration(tmp_path, save_format):
    path = tmp_path / "server.data"

    async def run_once(**kwargs):
        server = GameServer(
            port=0, persistence_mode=save_format, persistence_path=path, **kwargs
        )
        await server.start()
        try:
            return server.instance_id
        finally:
            await server.stop()

    first = asyncio.run(run_once(name="Before"))
    # Another name and another port, like a new version of the container.
    assert asyncio.run(run_once(name="After", host="127.0.0.1")) == first
    assert asyncio.run(run_once()) == first


def test_instance_id_is_recorded_at_start_without_waiting_for_a_save(tmp_path):
    path = tmp_path / "server.json"

    async def exercise():
        server = GameServer(port=0, persistence_mode=SaveFormat.JSON, persistence_path=path)
        await server.start()
        try:
            # Read while the server is running, as after a crash.
            recorded = Save(path, SaveFormat.JSON).load_server_config()["instance_id"]
            assert recorded == server.instance_id
        finally:
            await server.stop()

    asyncio.run(exercise())


def test_instance_id_is_found_again_when_persistence_is_enabled_at_runtime(tmp_path):
    path = tmp_path / "runtime.json"

    async def exercise():
        server = GameServer(port=0, persistence_path=path)
        await server.start()
        try:
            admin_session, _ = _make_session(server, level=AccessLevel.ADMIN)
            await _dispatch_async(
                server, admin_session, "SERVER_CONFIG_SET", {"persistence_enabled": True}
            )
            identifier = server.instance_id
        finally:
            await server.stop()
        restarted = GameServer(port=0, persistence_path=path)
        await restarted.start()
        try:
            assert restarted.instance_id == identifier
        finally:
            await restarted.stop()

    asyncio.run(exercise())


def test_explicit_instance_id_replaces_the_recorded_one(tmp_path):
    path = tmp_path / "server.json"
    forced = str(uuid.uuid4())

    async def run_once(**kwargs):
        server = GameServer(
            port=0, persistence_mode=SaveFormat.JSON, persistence_path=path, **kwargs
        )
        await server.start()
        try:
            return server.instance_id
        finally:
            await server.stop()

    recorded = asyncio.run(run_once())
    assert recorded != forced
    assert asyncio.run(run_once(instance_id=forced)) == forced
    assert asyncio.run(run_once()) == forced


def test_save_without_instance_id_gets_one_without_losing_data(tmp_path):
    path = tmp_path / "old.json"

    async def exercise():
        old = GameServer(port=0, persistence_mode=SaveFormat.JSON, persistence_path=path)
        await old.start()
        await old.stop()
        # Simulate a save file written by a version without instance IDs.
        save = Save(path, SaveFormat.JSON)
        config = save.load_server_config()
        del config["instance_id"]
        save.save_server_config(config)
        save.flush()
        users = {user.username for user in Save(path, SaveFormat.JSON).load(User)}

        server = GameServer(port=0, persistence_mode=SaveFormat.JSON, persistence_path=path)
        await server.start()
        try:
            recorded = Save(path, SaveFormat.JSON).load_server_config()["instance_id"]
            assert recorded == server.instance_id
            assert {u.username for u in Save(path, SaveFormat.JSON).load(User)} == users
        finally:
            await server.stop()
        again = GameServer(port=0, persistence_mode=SaveFormat.JSON, persistence_path=path)
        await again.start()
        try:
            assert again.instance_id == server.instance_id
        finally:
            await again.stop()

    asyncio.run(exercise())
