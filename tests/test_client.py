import asyncio
import struct
import threading
import time

import pytest

from multiplayer import UserRole
from multiplayer.client import (
    PROTOCOL_VERSION,
    GameClient,
    _build_user_from_payload,
)
from multiplayer.exceptions import (
    MultiplayerError,
    PasswordError,
    UnsupportedFeatureError,
    UserNotFoundError,
)
from multiplayer.game import User
from multiplayer.server import GameServer


# --------------------------------------------------------------------------- #
# Server helper running a real GameServer in a background asyncio loop.
# --------------------------------------------------------------------------- #
class ServerRunner:
    """Runs a GameServer in a dedicated thread and event loop for testing."""

    def __init__(self, **kwargs):
        self.server = GameServer(host="127.0.0.1", port=0, **kwargs)
        self.loop = asyncio.new_event_loop()
        self.port = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self.server.start())
        self.port = self.server._actual_port
        self._ready.set()
        self.loop.run_forever()

    def start(self):
        self._thread.start()
        assert self._ready.wait(5), "Server did not start in time"
        return self.port

    def run_coro(self, coro):
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return future.result(5)

    def stop(self):
        try:
            self.run_coro(self.server.stop())
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self._thread.join(5)


@pytest.fixture
def server():
    runner = ServerRunner()
    runner.start()
    yield runner
    runner.stop()


# --------------------------------------------------------------------------- #
# Unit tests (no network)
# --------------------------------------------------------------------------- #
def test_client_instantiation_defaults():
    client = GameClient()
    assert client.host == "127.0.0.1"
    assert client.port == 65432
    assert client.use_tls is False
    assert client.tls_ca_path is None
    assert client.is_connected is False
    assert client.session_user is None


def test_invalid_port_raises():
    with pytest.raises(ValueError):
        GameClient(port=70000)


def test_framing_roundtrip():
    message = {"type": "GAME_LIST", "version": PROTOCOL_VERSION, "payload": {}}
    framed = GameClient._encode_message(message, binary=False)
    (length,) = struct.unpack(">I", framed[:4])
    assert length == len(framed) - 4
    assert GameClient._decode_body(framed[4:]) == message


def test_build_user_from_payload():
    payload = {
        "username": "alice",
        "role": "SERVER_ADMIN",
        "players": [
            {"player_id": "player-123", "name": "Alice"},
            {"player_id": "player-456", "name": "Bob"},
        ],
    }
    user = _build_user_from_payload(payload)
    assert user.username == "alice"
    assert user.role == UserRole.SERVER_ADMIN
    assert user.players_id == ["player-123", "player-456"]


def test_build_user_from_payload_without_players():
    user = _build_user_from_payload({"username": "bob", "role": "PLAYER"})
    assert user.players_id == []


def test_raise_login_error_mapping():
    with pytest.raises(PasswordError):
        GameClient._raise_login_error({"error_code": "INVALID_CREDENTIALS"})
    with pytest.raises(UserNotFoundError):
        GameClient._raise_login_error({"error_code": "USER_NOT_FOUND"})
    with pytest.raises(MultiplayerError):
        GameClient._raise_login_error({"error_code": "SOMETHING_ELSE"})


def test_on_notification_dispatch():
    client = GameClient()
    received = []
    globals_received = []
    client.on_notification("GAME_EVENT", lambda n: received.append(n))
    client.on_notification(None, lambda n: globals_received.append(n))

    event = {"type": "GAME_EVENT", "version": PROTOCOL_VERSION, "payload": {"x": 1}}
    other = {"type": "SERVER_SHUTDOWN", "version": PROTOCOL_VERSION, "payload": {}}
    client._dispatch_notification(event)
    client._dispatch_notification(other)

    assert received == [event]
    assert globals_received == [event, other]


def test_route_message_notification_without_request_id():
    client = GameClient()
    seen = []
    client.on_notification(None, lambda n: seen.append(n))
    client._route_message({"type": "GAME_TURN_CHANGED", "payload": {}})
    assert len(seen) == 1


def test_send_request_when_not_connected_raises():
    client = GameClient()
    with pytest.raises(ConnectionError):
        client.send_request("GAME_LIST")


def test_delete_game_sends_the_request(monkeypatch):
    client = GameClient()
    seen = []

    def record(command, **kwargs):
        seen.append((command, kwargs))
        return {"success": True}

    monkeypatch.setattr(client, "send_request", record)
    assert client.delete_game("game-id") == {"success": True}
    assert seen == [("GAME_DELETE", {"game_id": "game-id"})]


def test_delete_pending_game_sends_the_request(monkeypatch):
    client = GameClient()
    seen = []

    def record(command, **kwargs):
        seen.append((command, kwargs))
        return {"success": True}

    monkeypatch.setattr(client, "send_request", record)
    assert client.delete_pending_game("game-id") == {"success": True}
    assert seen == [("GAME_DELETE_PENDING", {"game_id": "game-id"})]


def test_game_deleted_is_a_notification():
    from multiplayer.client import NOTIFICATION_TYPES

    assert "GAME_DELETED" in NOTIFICATION_TYPES


# --------------------------------------------------------------------------- #
# Integration tests (real server + real client over TCP)
# --------------------------------------------------------------------------- #
def test_connect_and_disconnect(server):
    client = GameClient(host="127.0.0.1", port=server.port)
    client.connect()
    assert client.is_connected is True
    client.disconnect()
    assert client.is_connected is False


def test_context_manager(server):
    with GameClient(host="127.0.0.1", port=server.port) as client:
        assert client.is_connected is True
    assert client.is_connected is False


def test_create_player_as_guest(server):
    client = GameClient(host="127.0.0.1", port=server.port)
    client.connect()
    try:
        player = client.create_player("Guest", is_default=True)
        assert player.ID
        assert client.session_user is None
        listed = client.send_request("PLAYER_LIST")
        assert [(p["player_id"], p["is_default"]) for p in listed["players"]] == [
            (player.ID, True)
        ]
    finally:
        client.disconnect()


def test_send_request_game_flow(server):
    client = GameClient(host="127.0.0.1", port=server.port)
    client.connect()
    try:
        client.create_player("Alice", is_default=True)
        created = client.send_request("GAME_CREATE", name="Chess", turn_based=True)
        assert created["success"] is True
        game_id = created["game_id"]

        joined = client.send_request("GAME_JOIN", game_id=game_id, role="PLAYER")
        assert joined["success"] is True

        listed = client.send_request("GAME_LIST")
        assert any(g["game_id"] == game_id for g in listed["games"])
    finally:
        client.disconnect()


def test_send_request_error_raises(server):
    client = GameClient(host="127.0.0.1", port=server.port)
    client.connect()
    try:
        with pytest.raises(MultiplayerError):
            # Joining a non-existent game must fail.
            client.send_request("GAME_JOIN", game_id="does-not-exist", role="PLAYER")
    finally:
        client.disconnect()


def test_login_success_and_failure(server):
    username = "client_login_user"
    user = User(username=username, password="secret")
    server.server._users[username] = user

    client = GameClient(host="127.0.0.1", port=server.port)
    client.connect()
    try:
        authenticated = client.login(username, "secret")
        assert authenticated.username == username
        assert authenticated.role == UserRole.PLAYER
        assert authenticated.players_id == []
        assert client.session_user is authenticated
        player = client.create_player("Alice", is_default=True)
        assert client.session_user.players_id == [player.ID]
        assert user.players_id == [player.ID]
    finally:
        client.disconnect()
    assert client.session_user is None

    returning = GameClient(host="127.0.0.1", port=server.port)
    returning.connect()
    try:
        assert returning.login(username, "secret").players_id == [player.ID]
    finally:
        returning.disconnect()

    other = GameClient(host="127.0.0.1", port=server.port)
    other.connect()
    try:
        with pytest.raises(PasswordError):
            other.login(username, "wrong-password")
    finally:
        other.disconnect()


def test_notification_dispatch_over_socket(server):
    client = GameClient(host="127.0.0.1", port=server.port)
    received = []
    event = threading.Event()

    def handler(notification):
        received.append(notification)
        event.set()

    client.on_notification("GAME_EVENT", handler)
    client.connect()
    try:
        # Wait until the server registered the client session.
        deadline = time.time() + 5
        while not server.server._sessions and time.time() < deadline:
            time.sleep(0.02)
        assert server.server._sessions

        session = next(iter(server.server._sessions.values()))
        notification = {
            "type": "GAME_EVENT",
            "version": PROTOCOL_VERSION,
            "payload": {"action_type": "MOVE", "player_id": "p1"},
        }
        server.run_coro(server.server._send(session, notification, binary=False))

        assert event.wait(5), "Notification was not received"
        assert received[0]["payload"]["action_type"] == "MOVE"
    finally:
        client.disconnect()


def test_client_save_persistence(tmp_path):
    path = tmp_path / "client_save_test.json"
    from multiplayer import SaveFormat
    runner = ServerRunner(persistence_mode=SaveFormat.JSON, persistence_path=path)
    runner.start()
    try:
        # Connect client and login as admin (bootstrapped default admin: admin/admin)
        client = GameClient(host="127.0.0.1", port=runner.port)
        client.connect()
        try:
            client.login("admin", "admin")
            res = client.save_persistence()
            assert res.get("success") is True
            assert "saved_at" in res
        finally:
            client.disconnect()

        # Non-admin user should get MultiplayerError when calling save_persistence
        non_admin_client = GameClient(host="127.0.0.1", port=runner.port)
        non_admin_client.connect()
        try:
            with pytest.raises(MultiplayerError):
                non_admin_client.save_persistence()
        finally:
            non_admin_client.disconnect()
    finally:
        runner.stop()
        User._existing_usernames.discard("admin")


def test_client_update_player_resets_its_state(server):
    client = GameClient(host="127.0.0.1", port=server.port)
    client.connect()
    try:
        player = client.create_player("Guest")
        stored = server.server._players[player.ID]
        stored.dynamic_state["score"] = 3

        response = client.update_player(player.ID, name="Alice", reset_state=True)

        assert response["success"] is True
        assert stored.name == "Alice"
        assert stored.dynamic_state == {}
        with pytest.raises(ValueError):
            client.update_player(player.ID)
    finally:
        client.disconnect()


# --------------------------------------------------------------------------- #
# Protocol revision 2.1
# --------------------------------------------------------------------------- #
_COLOR_OPTION = {
    "type": "LIST", "name": "Color", "choices": ["white", "black"],
    "unicity": True, "target": "STATIC",
}


def test_connect_retrieves_the_protocol_revision(server):
    client = GameClient(host="127.0.0.1", port=server.port)
    assert client.server_revision is None and client.server_features == ()
    assert client.server_library_version is None
    client.connect()
    try:
        assert client.server_revision == "2.4"
        assert client.server_features == ("player_factory", "game_factory")
        assert isinstance(client.server_library_version, str)
        assert client.server_library_version
    finally:
        client.disconnect()
    assert client.server_revision is None and client.server_features == ()
    assert client.server_library_version is None


def test_connect_retrieves_the_instance_id(server):
    client = GameClient(host="127.0.0.1", port=server.port)
    assert client.server_instance_id is None
    client.connect()
    try:
        assert client.server_instance_id is not None
    finally:
        client.disconnect()
    assert client.server_instance_id is None


def test_connect_to_a_revision_2_0_server():
    runner = ServerRunner()
    # A revision 2.0 server does not know the PROTOCOL_INFO request.
    runner.server._MIN_ACCESS = {
        key: value for key, value in GameServer._MIN_ACCESS.items() if key != "PROTOCOL_INFO"
    }
    runner.start()
    try:
        client = GameClient(host="127.0.0.1", port=runner.port)
        client.connect()
        try:
            assert client.is_connected
            assert client.server_revision == "2.0"
            assert client.server_features == ()
            with pytest.raises(UnsupportedFeatureError):
                client.list_factory_templates()
            with pytest.raises(UnsupportedFeatureError):
                client.create_game("Chess", factory_template_id="template")
            with pytest.raises(UnsupportedFeatureError):
                client.create_player("Alice", static_attributes={"color": "blue"})
            player = client.create_player("Bob", dynamic_attributes={"score": 1})
            assert runner.server._players[player.ID].dynamic_state == {"score": 1}
        finally:
            client.disconnect()
    finally:
        runner.stop()


def test_create_player_with_attributes(server):
    client = GameClient(host="127.0.0.1", port=server.port)
    client.connect()
    try:
        player = client.create_player(
            "Alice", static_attributes={"color": "blue"}, dynamic_attributes={"score": 0}
        )
        stored = server.server._players[player.ID]
        assert stored.static_state == {"color": "blue"}
        assert stored.dynamic_state == {"score": 0}
        assert player.static_state == {"color": "blue"}
    finally:
        client.disconnect()


def test_factory_template_and_game_factory_workflow(server):
    admin = GameClient(host="127.0.0.1", port=server.port)
    player_client = GameClient(host="127.0.0.1", port=server.port)
    admin.connect()
    player_client.connect()
    username = "client_factory_user"
    try:
        admin.login("admin", "admin")
        created = admin.create_factory_template("Chess", [_COLOR_OPTION])
        template_id = created["template_id"]
        assert admin.list_factory_templates()["templates"][0]["template_id"] == template_id
        assert admin.get_factory_template(template_id)["name"] == "Chess"
        assert admin.update_factory_template(template_id, name="Chess 2")["success"] is True
        with pytest.raises(ValueError):
            admin.update_factory_template(template_id)

        player_client.send_request("USER_CREATE", username=username, password="pw")
        player_client.login(username, "pw")
        game_id = player_client.create_game("Chess", max_players=2, factory_template_id=template_id)
        assert isinstance(game_id, str) and game_id

        updates = []
        player_client.on_notification("GAME_FACTORY_UPDATED", updates.append)
        form = player_client.get_game_factory(game_id)
        option_id = form["options"][0]["option_id"]
        assert form["options"][0]["proposed_value"] == "white"
        joined = player_client.join_game_with_factory(game_id, values={option_id: "black"})
        assert joined["static_attributes"] == {"Color": "black"}
        assert joined["player_id"] in player_client.session_user.players_id

        assert admin.delete_factory_template(template_id)["success"] is True
        with pytest.raises(MultiplayerError):
            admin.get_factory_template(template_id)
    finally:
        admin.disconnect()
        player_client.disconnect()
        User._existing_usernames.discard(username)
