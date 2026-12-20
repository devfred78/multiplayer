"""Server-side logic for the multiplayer library.

This module implements the :class:`GameServer` class and the server side of the
client/server protocol (version 2). It is responsible for accepting client
connections, validating incoming messages, enforcing access levels, executing
the requested actions on the multiplayer domain objects (players, users, games
and groups) and broadcasting notifications to interested clients.

The transport layer relies on :mod:`asyncio`:

* TCP is used for the main communication. Each message is framed with a 4-byte
  big-endian length header followed by the serialized payload (JSON or
  MessagePack).
* UDP multicast is used for the optional network discovery feature.
"""
import asyncio
import json
import logging
import socket
import ssl
import struct
import time
import uuid
from contextlib import suppress
from enum import IntEnum
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Any, ClassVar

import bcrypt

from . import GameState, SaveFormat, UserRole
from .exceptions import (
    GameAlreadyStartedError,
    GameFactoryNotDefinedError,
    GameIsFinishedError,
    GameIsFullError,
    GameNotFoundInGroupError,
    GameNotPausedError,
    GameNotStartedError,
    GameNotTurnBasedError,
    GroupHasGamesError,
    InvalidOptionValueError,
    LackingOptionError,
    MultiplayerError,
    NotEnoughPlayersError,
    OptionAlreadyExistsError,
    OptionError,
    OptionValueAlreadyGivenError,
    PasswordError,
    PlayerFactoryNotDefinedError,
    PlayerFactoryTemplateNotFoundError,
    PlayerNotFoundInGameError,
    UserAlreadyExistsError,
)
from .game import (
    Game,
    GameFactoryTemplate,
    GameGroup,
    OptionEntry,
    Player,
    PlayerFactoryTemplate,
    User,
)
from .save import Save

try:
    import msgpack

    _MSGPACK_AVAILABLE = True
except ImportError:  # pragma: no cover - optional dependency
    msgpack = None
    _MSGPACK_AVAILABLE = False

logger = logging.getLogger(__name__)

# Protocol-wide constants. The major version is sent in every message, while
# the revision and the optional features are announced by the server.
PROTOCOL_VERSION = 2
PROTOCOL_REVISION = "2.4"
PROTOCOL_FEATURES: tuple[str, ...] = ("player_factory", "game_factory")
SERVICE_NAME = "multiplayer_server"


def _get_library_version() -> str:
    """Return the installed multiplayer library version."""
    try:
        return _pkg_version("multiplayer")
    except PackageNotFoundError:
        pass
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    try:
        for line in pyproject.read_text(encoding="utf-8").splitlines():
            if line.startswith("version ="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return "unknown"


LIBRARY_VERSION = _get_library_version()

# Values taken by ``finished_game_deletion_authority``: once the deletion of
# finished games is allowed, these levels designate the actors who may perform
# it. The levels are cumulative: each one includes the previous ones.
FINISHED_GAME_DELETION_SERVER_ADMIN = 0
FINISHED_GAME_DELETION_GROUP_ADMIN = 1
FINISHED_GAME_DELETION_CREATOR = 2
FINISHED_GAME_DELETION_AUTHORITIES = (
    FINISHED_GAME_DELETION_SERVER_ADMIN,
    FINISHED_GAME_DELETION_GROUP_ADMIN,
    FINISHED_GAME_DELETION_CREATOR,
)

# Values taken by ``pending_game_deletion_authority``: mirror of the finished
# game deletion levels, applied to games which have not started yet.
PENDING_GAME_DELETION_SERVER_ADMIN = 0
PENDING_GAME_DELETION_GROUP_ADMIN = 1
PENDING_GAME_DELETION_CREATOR = 2
PENDING_GAME_DELETION_AUTHORITIES = (
    PENDING_GAME_DELETION_SERVER_ADMIN,
    PENDING_GAME_DELETION_GROUP_ADMIN,
    PENDING_GAME_DELETION_CREATOR,
)
LENGTH_HEADER_SIZE = 4

# Default network configuration values.
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 65432
DEFAULT_MULTICAST_GROUP = "239.255.0.1"
DEFAULT_MULTICAST_PORT = 65434
DEFAULT_GC_PERIODICITY = 900
DEFAULT_PERSISTENCE_PERIODICITY = 0
DEFAULT_TLS_DOMAIN = "localhost"

# Default persistence paths used when none is provided by the caller.
DEFAULT_JSON_PERSISTENCE_PATH = Path("data/server_data.json")
DEFAULT_SQLITE_PERSISTENCE_PATH = Path("data/server_data.db")


class AccessLevel(IntEnum):
    """Hierarchical access levels granted to connected clients.

    A client holding a given level is allowed to use the requests of that level
    as well as the requests of all the lower levels.
    """

    OPEN = 0
    BASE = 1
    PLAYER = 2
    GROUP_ADMIN = 3
    ADMIN = 4


# Mapping between a user role and the access level granted on authentication.
_ROLE_TO_ACCESS: dict[UserRole, AccessLevel] = {
    UserRole.PLAYER: AccessLevel.PLAYER,
    UserRole.GROUP_ADMIN: AccessLevel.GROUP_ADMIN,
    UserRole.SERVER_ADMIN: AccessLevel.ADMIN,
}


def _check_password(plain: str | None, hashed: str | None) -> bool:
    """Verifies a plain-text password against a bcrypt hash.

    Args:
        plain (str | None): The plain-text password supplied by the client.
        hashed (str | None): The stored bcrypt hash, or ``None`` when no
            password is configured.

    Returns:
        bool: ``True`` if the password matches (or no password is required),
        ``False`` otherwise.
    """
    if hashed is None:
        return True
    if not plain:
        return False
    try:
        return bcrypt.checkpw(plain.encode(), hashed.encode())
    except ValueError:
        return False


class ClientSession:
    """Holds the volatile state associated with a single connected client.

    A session tracks the current access level, the optionally authenticated
    user, the player objects created during the session, the active default
    player, the joined games and the subscribed groups. All of this information
    is discarded when the client disconnects.

    Attributes:
        session_id (str): The unique identifier of the session.
        peername (Any): The remote address of the client connection.
        access_level (AccessLevel): The current access level of the client.
        user (User | None): The authenticated user, if any.
        players (Dict[str, Player]): Session players indexed by their ID.
        subscribed_groups (Set[str]): IDs of the groups the client follows.
        joined_games (Set[str]): IDs of the games the client participates in.
    """

    def __init__(self, session_id: str, writer: "asyncio.StreamWriter", peername: Any):
        """Initializes a new client session.

        Args:
            session_id (str): The unique identifier of the session.
            writer (asyncio.StreamWriter): The stream writer used to send
                messages back to the client.
            peername (Any): The remote address of the client connection.
        """
        self.session_id: str = session_id
        self.peername: Any = peername
        self.access_level: AccessLevel = AccessLevel.OPEN
        self.user: User | None = None
        self.players: dict[str, Player] = {}
        self._writer: asyncio.StreamWriter = writer
        self._default_player_id: str | None = None
        self.subscribed_groups: set[str] = set()
        self.authorized_groups: set[str] = set()
        self.joined_games: set[str] = set()
        # ID of the game whose player factory the session is subscribed to.
        self.factory_game_id: str | None = None
        # ID of the group whose game factory the session is subscribed to.
        self.factory_group_id: str | None = None

    @property
    def writer(self) -> "asyncio.StreamWriter":
        """The stream writer used to push messages to the client.

        Returns:
            asyncio.StreamWriter: The associated writer.
        """
        return self._writer

    def set_default_player(self, player_id: str | None) -> None:
        """Designates a session player as the default one.

        Args:
            player_id (str | None): The ID of the player to use as default, or
                ``None`` to leave the session without a default player.
        """
        self._default_player_id = player_id

    def resolve_default_player_id(self) -> str | None:
        """Resolves the active default player for the session.

        The default player is the last session player designated as such. It
        is only valid while it remains attached to the session.

        Returns:
            str | None: The ID of the active default player, or ``None`` if the
            session has no default player.
        """
        if self._default_player_id in self.players:
            return self._default_player_id
        return None

    def detach_players(self, player_ids: set[str]) -> None:
        """Detaches players from the session.

        The players are not deleted: they are only no longer reachable from
        this session. If the default player is detached, the session is left
        without a default player.

        Args:
            player_ids (Set[str]): The IDs of the players to detach.
        """
        for player_id in player_ids:
            self.players.pop(player_id, None)
        if self._default_player_id in player_ids:
            self._default_player_id = None


class _DiscoveryProtocol(asyncio.DatagramProtocol):
    """UDP datagram protocol that answers network discovery requests."""

    def __init__(self, server: "GameServer"):
        """Initializes the discovery protocol.

        Args:
            server (GameServer): The owning server used to build responses.
        """
        self._server: GameServer = server
        self._transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Stores the datagram transport once the endpoint is ready.

        Args:
            transport (asyncio.BaseTransport): The created datagram transport.
        """
        self._transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        """Handles an incoming discovery datagram.

        Invalid or unsolicited datagrams are silently ignored, as mandated by
        the protocol.

        Args:
            data (bytes): The raw datagram payload.
            addr (Tuple[str, int]): The sender address.
        """
        if self._transport is None:
            return
        try:
            message = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(message, dict):
            return
        if message.get("type") != "DISCOVERY":
            return
        if message.get("service_name") != SERVICE_NAME:
            return
        if message.get("version") != PROTOCOL_VERSION:
            return
        if self._server.hidden:
            return
        response = self._server.build_discovery_response()
        self._transport.sendto(json.dumps(response).encode("utf-8"), addr)


class GameServer:
    """Manages client connections and communications for a multiplayer service.

    The server coordinates the actions of connected clients and broadcasts the
    relevant information to them. It implements the server side of the protocol
    (version 2): network discovery, access control, user/player/game/group
    management, game events and server administration.

    Attributes:
        name (str): The human-readable name of the server.
        host (str): The IPv4 address the server listens on.
        port (int): The main TCP port the server listens on.
        use_tls (bool): Whether TLS is enabled on the main port.
        persistence_on_change (bool): Whether the persistent data is saved on
            every change to a serialized object.
    """

    # Minimal access level required for each request type.
    _MIN_ACCESS: ClassVar[dict[str, AccessLevel]] = {
        "PROTOCOL_INFO": AccessLevel.OPEN,
        "SERVER_AUTH": AccessLevel.OPEN,
        "PLAYER_CREATE": AccessLevel.BASE,
        "PLAYER_LIST": AccessLevel.BASE,
        "PLAYER_UPDATE": AccessLevel.BASE,
        "USER_LOGIN": AccessLevel.BASE,
        "USER_LOGOUT": AccessLevel.BASE,
        "USER_CREATE": AccessLevel.BASE,
        "USER_UPDATE": AccessLevel.PLAYER,
        "USER_DELETE": AccessLevel.ADMIN,
        "USER_LIST": AccessLevel.PLAYER,
        "USER_LIST_ALL": AccessLevel.BASE,
        "PLAYER_LIST_ALL": AccessLevel.ADMIN,
        "GAME_CREATE": AccessLevel.BASE,
        "GAME_LIST": AccessLevel.BASE,
        "GAME_PARTICIPANTS_LIST": AccessLevel.BASE,
        "GAME_JOIN": AccessLevel.BASE,
        "GAME_LEAVE": AccessLevel.BASE,
        "GAME_CONTROL": AccessLevel.BASE,
        "GAME_DELETE": AccessLevel.BASE,
        "GAME_DELETE_PENDING": AccessLevel.BASE,
        "GAME_PLAYER_ORDER": AccessLevel.BASE,
        "GAME_ACTION": AccessLevel.BASE,
        "GAME_STATE_SET": AccessLevel.BASE,
        "GAME_STATE_GET": AccessLevel.BASE,
        "GAME_NEXT_TURN": AccessLevel.BASE,
        "GAME_KICK": AccessLevel.GROUP_ADMIN,
        "GAME_FACTORY_GET": AccessLevel.BASE,
        "GAME_FACTORY_JOIN": AccessLevel.PLAYER,
        "FACTORY_TEMPLATE_LIST": AccessLevel.BASE,
        "FACTORY_TEMPLATE_GET": AccessLevel.BASE,
        "FACTORY_TEMPLATE_CREATE": AccessLevel.ADMIN,
        "FACTORY_TEMPLATE_UPDATE": AccessLevel.ADMIN,
        "FACTORY_TEMPLATE_DELETE": AccessLevel.ADMIN,
        "GROUP_CREATE": AccessLevel.ADMIN,
        "GROUP_LIST": AccessLevel.BASE,
        "GROUP_SUBSCRIBE": AccessLevel.BASE,
        "GROUP_UNSUBSCRIBE": AccessLevel.BASE,
        "GROUP_ADD_GAME": AccessLevel.BASE,
        "GROUP_REMOVE_GAME": AccessLevel.GROUP_ADMIN,
        "GROUP_DELETE": AccessLevel.ADMIN,
        "GROUP_GAME_LIST_ALL": AccessLevel.GROUP_ADMIN,
        "GROUP_PASSWORD_SET": AccessLevel.GROUP_ADMIN,
        "GROUP_FACTORY_GET": AccessLevel.BASE,
        "GROUP_FACTORY_SET": AccessLevel.GROUP_ADMIN,
        "SERVER_INFO_GET": AccessLevel.ADMIN,
        "SERVER_CONFIG_GET": AccessLevel.ADMIN,
        "SERVER_CONFIG_SET": AccessLevel.ADMIN,
        "SERVER_AUDIT_LOG_GET": AccessLevel.ADMIN,
        "SERVER_PERSISTENCE_SAVE": AccessLevel.ADMIN,
        "SERVER_PERSISTENCE_RELOAD": AccessLevel.ADMIN,
        "SERVER_CONTROL": AccessLevel.ADMIN,
    }

    # Mapping between a request type and the type used for its response.
    _RESPONSE_TYPES: ClassVar[dict[str, str]] = {
        "PROTOCOL_INFO": "PROTOCOL_INFO_RESPONSE",
        "SERVER_AUTH": "AUTH_RESPONSE",
        "USER_LOGIN": "AUTH_RESPONSE",
        "USER_LOGOUT": "USER_LOGOUT_RESPONSE",
        "PLAYER_CREATE": "PLAYER_CREATE_RESPONSE",
        "PLAYER_LIST": "PLAYER_LIST_RESPONSE",
        "PLAYER_UPDATE": "PLAYER_UPDATE_RESPONSE",
        "USER_CREATE": "USER_CREATE_RESPONSE",
        "USER_UPDATE": "USER_UPDATE_RESPONSE",
        "USER_DELETE": "USER_DELETE_RESPONSE",
        "USER_LIST": "USER_LIST_RESPONSE",
        "USER_LIST_ALL": "USER_LIST_ALL_RESPONSE",
        "PLAYER_LIST_ALL": "PLAYER_LIST_ALL_RESPONSE",
        "GAME_CREATE": "GAME_CREATE_RESPONSE",
        "GAME_LIST": "GAME_LIST_RESPONSE",
        "GAME_PARTICIPANTS_LIST": "GAME_PARTICIPANTS_LIST_RESPONSE",
        "GAME_JOIN": "GAME_JOIN_RESPONSE",
        "GAME_LEAVE": "GAME_LEAVE_RESPONSE",
        "GAME_CONTROL": "GAME_CONTROL_RESPONSE",
        "GAME_DELETE": "GAME_DELETE_RESPONSE",
        "GAME_DELETE_PENDING": "GAME_DELETE_PENDING_RESPONSE",
        "GAME_PLAYER_ORDER": "GAME_PLAYER_ORDER_RESPONSE",
        "GAME_ACTION": "GAME_ACTION_RESPONSE",
        "GAME_STATE_SET": "GAME_STATE_SET_RESPONSE",
        "GAME_STATE_GET": "GAME_STATE_GET_RESPONSE",
        "GAME_NEXT_TURN": "GAME_NEXT_TURN_RESPONSE",
        "GAME_KICK": "GAME_KICK_RESPONSE",
        "GAME_FACTORY_GET": "GAME_FACTORY_GET_RESPONSE",
        "GAME_FACTORY_JOIN": "GAME_FACTORY_JOIN_RESPONSE",
        "FACTORY_TEMPLATE_LIST": "FACTORY_TEMPLATE_LIST_RESPONSE",
        "FACTORY_TEMPLATE_GET": "FACTORY_TEMPLATE_GET_RESPONSE",
        "FACTORY_TEMPLATE_CREATE": "FACTORY_TEMPLATE_CREATE_RESPONSE",
        "FACTORY_TEMPLATE_UPDATE": "FACTORY_TEMPLATE_UPDATE_RESPONSE",
        "FACTORY_TEMPLATE_DELETE": "FACTORY_TEMPLATE_DELETE_RESPONSE",
        "GROUP_CREATE": "GROUP_CREATE_RESPONSE",
        "GROUP_LIST": "GROUP_LIST_RESPONSE",
        "GROUP_SUBSCRIBE": "GROUP_SUBSCRIBE_RESPONSE",
        "GROUP_UNSUBSCRIBE": "GROUP_UNSUBSCRIBE_RESPONSE",
        "GROUP_ADD_GAME": "GROUP_ADD_GAME_RESPONSE",
        "GROUP_REMOVE_GAME": "GROUP_REMOVE_GAME_RESPONSE",
        "GROUP_DELETE": "GROUP_DELETE_RESPONSE",
        "GROUP_GAME_LIST_ALL": "GROUP_GAME_LIST_ALL_RESPONSE",
        "GROUP_PASSWORD_SET": "GROUP_PASSWORD_SET_RESPONSE",
        "GROUP_FACTORY_GET": "GROUP_FACTORY_GET_RESPONSE",
        "GROUP_FACTORY_SET": "GROUP_FACTORY_SET_RESPONSE",
        "SERVER_INFO_GET": "SERVER_INFO_GET_RESPONSE",
        "SERVER_CONFIG_GET": "SERVER_CONFIG_GET_RESPONSE",
        "SERVER_CONFIG_SET": "SERVER_CONFIG_SET_RESPONSE",
        "SERVER_AUDIT_LOG_GET": "SERVER_AUDIT_LOG_GET_RESPONSE",
        "SERVER_PERSISTENCE_SAVE": "SERVER_PERSISTENCE_SAVE_RESPONSE",
        "SERVER_PERSISTENCE_RELOAD": "SERVER_PERSISTENCE_RELOAD_RESPONSE",
        "SERVER_CONTROL": "SERVER_CONTROL_RESPONSE",
    }

    # Requests whose handlers mutate the serialized domain state. When
    # ``persistence_on_change`` is enabled, a save is performed after each of
    # them. ``SERVER_CONFIG_SET`` is excluded: it already saves the data itself.
    _AUTOSAVE_REQUESTS = frozenset({
        "PLAYER_CREATE",
        "PLAYER_UPDATE",
        "USER_CREATE",
        "USER_UPDATE",
        "USER_DELETE",
        "GAME_CREATE",
        "GAME_JOIN",
        "GAME_LEAVE",
        "GAME_CONTROL",
        "GAME_DELETE",
        "GAME_DELETE_PENDING",
        "GAME_PLAYER_ORDER",
        "GAME_NEXT_TURN",
        "GAME_KICK",
        "GAME_FACTORY_JOIN",
        "FACTORY_TEMPLATE_CREATE",
        "FACTORY_TEMPLATE_UPDATE",
        "FACTORY_TEMPLATE_DELETE",
        "GROUP_CREATE",
        "GROUP_ADD_GAME",
        "GROUP_REMOVE_GAME",
        "GROUP_DELETE",
        "GROUP_PASSWORD_SET",
        "GROUP_FACTORY_SET",
    })

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        unencrypted_port: int | None = None,
        password: str | None = None,
        name: str = "",
        use_tls: bool = False,
        tls_self_signed: bool = False,
        tls_domain: str = DEFAULT_TLS_DOMAIN,
        tls_cert_path: Path | None = None,
        tls_key_path: Path | None = None,
        discoverable: bool = False,
        multicast_group: str = DEFAULT_MULTICAST_GROUP,
        multicast_port: int = DEFAULT_MULTICAST_PORT,
        persistence_mode: SaveFormat | None = None,
        persistence_path: Path | None = None,
        persistence_periodicity: int = DEFAULT_PERSISTENCE_PERIODICITY,
        garbage_collection_periodicity: int = DEFAULT_GC_PERIODICITY,
        instance_id: str | None = None,
    ):
        """Initializes a new multiplayer game server.

        Args:
            host (str): IPv4 address to listen on. Defaults to ``"0.0.0.0"``.
            port (int): Main TCP port. Defaults to ``65432``.
            unencrypted_port (int | None): Optional unencrypted TCP port.
            password (str | None): Optional server password (level ``BASE``).
            name (str): Human-readable server name. Defaults to ``""``.
            use_tls (bool): Enable TLS 1.3 on the main port. Defaults to False.
            tls_self_signed (bool): Generate and use a self-signed certificate.
            tls_domain (str): Domain name used for the certificate.
            tls_cert_path (Path | None): Path to the TLS certificate.
            tls_key_path (Path | None): Path to the TLS private key.
            discoverable (bool): Enable multicast discovery. Defaults to False.
            multicast_group (str): Multicast address for discovery.
            multicast_port (int): UDP multicast port for discovery.
            persistence_mode (SaveFormat | None): Persistence storage format.
            persistence_path (Path | None): Path to the persistence file.
            persistence_periodicity (int): Seconds between cyclic persistence
                saves (0 to disable periodic saving).
            garbage_collection_periodicity (int): Seconds between each
                deletion of the players only associated with finished games,
                or associated with no game and no longer reachable.
            instance_id (str | None): Permanent identifier of the server
                instance (a UUID). When ``None``, the identifier recorded in
                the persistent data is reused, and a new one is generated only
                when none exists yet. An explicit value takes precedence over
                the recorded one, which lets an administrator keep the
                identity of a server whose data have been moved.

        Raises:
            ValueError: If the network or TLS configuration is inconsistent, or
                if ``instance_id`` is not a valid UUID.
        """
        if not isinstance(port, int) or not 0 <= port <= 65535:
            raise ValueError(f"Invalid TCP port: {port}")
        if unencrypted_port is not None:
            if not isinstance(unencrypted_port, int) or not 1 <= unencrypted_port <= 65535:
                raise ValueError(f"Invalid unencrypted port: {unencrypted_port}")
            if unencrypted_port == port:
                raise ValueError("The unencrypted port must differ from the main port.")
        if not isinstance(multicast_port, int) or not 1 <= multicast_port <= 65535:
            raise ValueError(f"Invalid multicast port: {multicast_port}")
        if (
            not isinstance(persistence_periodicity, int)
            or isinstance(persistence_periodicity, bool)
            or persistence_periodicity < 0
        ):
            raise ValueError(f"Invalid persistence periodicity: {persistence_periodicity}")
        if use_tls and not tls_self_signed and (tls_cert_path is None or tls_key_path is None):
            raise ValueError(
                "TLS is enabled without self-signed certificate: both "
                "tls_cert_path and tls_key_path must be provided."
            )

        # Identity of the instance. It is stored with the persistent data, so
        # that it survives restarts and the replacement of the software or of
        # the container, as long as the data are kept.
        self._instance_id_explicit: bool = instance_id is not None
        if instance_id is not None:
            normalized = self._normalize_instance_id(instance_id)
            if normalized is None:
                raise ValueError(f"Invalid instance ID: {instance_id!r}")
            self._instance_id: str = normalized
        else:
            self._instance_id = str(uuid.uuid4())

        self.host: str = host
        self.port: int = port
        self.unencrypted_port: int | None = unencrypted_port
        self.name: str = name
        self.use_tls: bool = use_tls
        self.tls_self_signed: bool = tls_self_signed
        self.tls_domain: str = tls_domain
        self.tls_cert_path: Path | None = Path(tls_cert_path) if tls_cert_path else None
        self.tls_key_path: Path | None = Path(tls_key_path) if tls_key_path else None
        self.discoverable: bool = discoverable
        self.multicast_group: str = multicast_group
        self.multicast_port: int = multicast_port
        self.garbage_collection_periodicity: int = garbage_collection_periodicity
        self.persistence_periodicity: int = persistence_periodicity

        self._server_hash: str | None = (
            bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode() if password else None
        )
        self.user_registration_enabled: bool = True
        self.orphan_games_allowed: bool = True
        self.unauthenticated_game_creation_allowed: bool = True
        self.unauthenticated_player_join_allowed: bool = True
        self.unauthenticated_observer_join_allowed: bool = True
        self.participants_visible_to_all: bool = False
        # Deletion of finished games is disabled by default. When it is
        # allowed, the authority decides which actors may delete them: the
        # server administrator alone, the administrators of the group of the
        # game, and finally the creator of the game.
        self.finished_game_deletion_allowed: bool = False
        self.finished_game_deletion_authority: int = FINISHED_GAME_DELETION_SERVER_ADMIN
        # Deletion of games which have not started yet follows the same rules.
        self.pending_game_deletion_allowed: bool = False
        self.pending_game_deletion_authority: int = PENDING_GAME_DELETION_SERVER_ADMIN
        self.hidden: bool = False
        # When enabled, every change to a serialized object is saved at once.
        self.persistence_on_change: bool = False

        # Persistence configuration.
        self.persistence_mode: SaveFormat | None = persistence_mode
        if persistence_mode is None:
            self.persistence_path: Path | None = (
                Path(persistence_path) if persistence_path else None
            )
        elif persistence_path is not None:
            self.persistence_path = Path(persistence_path)
        elif persistence_mode == SaveFormat.SQLITE:
            self.persistence_path = DEFAULT_SQLITE_PERSISTENCE_PATH
        else:
            self.persistence_path = DEFAULT_JSON_PERSISTENCE_PATH
        self._save: Save | None = None
        # Format used if persistence is enabled later through SERVER_CONFIG_SET.
        # A server started without persistence defaults to JSON.
        self._persistence_format: SaveFormat = persistence_mode or SaveFormat.JSON

        # Domain registries shared by all sessions.
        self._users: dict[str, User] = {}
        self._games: dict[str, Game] = {}
        self._groups: dict[str, GameGroup] = {}
        self._players: dict[str, Player] = {}
        self._factory_templates: dict[str, PlayerFactoryTemplate] = {}
        self._game_factory_templates: dict[str, GameFactoryTemplate] = {}
        self._game_custom_state: dict[str, dict[str, Any]] = {}
        self._game_roles: dict[str, dict[str, str]] = {}
        self._game_creator_session: dict[str, str] = {}
        self._game_creator_user: dict[str, str] = {}
        self._audit_log: list[dict[str, Any]] = []

        # Suspends the automatic saves during bulk operations (shutdown,
        # configuration updates and persistence loading) that already save or
        # restore the data themselves.
        self._autosave_suspended: bool = False

        # Runtime state.
        self._sessions: dict[str, ClientSession] = {}
        self._tcp_server: asyncio.AbstractServer | None = None
        self._unencrypted_server: asyncio.AbstractServer | None = None
        self._discovery_transport: asyncio.DatagramTransport | None = None
        self._gc_task: asyncio.Task | None = None
        self._persistence_task: asyncio.Task | None = None
        self._running: bool = False
        self._start_time: float = 0.0
        self._actual_port: int = port

    @staticmethod
    def _normalize_instance_id(value: object) -> str | None:
        """Normalizes an instance identifier.

        Args:
            value (object): The candidate identifier.

        Returns:
            str | None: The identifier as a lowercase canonical UUID string, or
            ``None`` if ``value`` is not a valid UUID.
        """
        if not isinstance(value, str):
            return None
        try:
            return str(uuid.UUID(value.strip()))
        except ValueError:
            return None

    @property
    def instance_id(self) -> str:
        """The permanent identifier of this server instance.

        The identifier is generated once, then stored with the persistent data
        and reused at every start, so it stays the same when the server is
        restarted or updated, even if its host, port or name change. A server
        which never persists its data cannot keep it across restarts.

        Returns:
            str: The identifier, as a UUID string.
        """
        return self._instance_id

    @property
    def password_required(self) -> bool:
        """Indicates whether a server password is required to reach ``BASE``.

        Returns:
            bool: ``True`` if a server password is configured.
        """
        return self._server_hash is not None

    @property
    def persistence_enabled(self) -> bool:
        """Indicates whether the server currently persists its data.

        Returns:
            bool: ``True`` when a storage format is configured, whether it was
            given at construction, restored from a save file or enabled through
            ``SERVER_CONFIG_SET``.
        """
        return self.persistence_mode is not None

    def build_discovery_response(self) -> dict[str, Any]:
        """Builds the discovery response advertised on the local network.

        Returns:
            Dict[str, Any]: The JSON-serializable discovery response message.
        """
        return {
            "type": "DISCOVERY_RESPONSE",
            "service_name": SERVICE_NAME,
            "version": PROTOCOL_VERSION,
            "revision": PROTOCOL_REVISION,
            "service_host": self.host,
            "service_port": self._actual_port,
            "unencrypted_port": self.unencrypted_port,
            "name": self.name,
            "instance_id": self._instance_id,
            "use_tls": self.use_tls,
            "password_required": self.password_required,
        }

    # ------------------------------------------------------------------ #
    # Lifecycle management
    # ------------------------------------------------------------------ #
    async def start(self) -> None:
        """Starts the server asynchronously.

        Loads the persistent data when persistence is enabled, then sets up the
        TCP listener (secured with TLS when configured), the optional
        unencrypted TCP listener, the optional multicast discovery endpoint and
        the periodic garbage collection task.

        Raises:
            ValueError: If the TLS configuration cannot be applied.
        """
        if self._running:
            return

        if self.persistence_mode is None:
            self._discover_persistence_from_save()
        self._load_persistence()
        self._ensure_server_admin()

        tls_context = self._build_tls_context() if self.use_tls else None
        self._tcp_server = await asyncio.start_server(
            self._handle_connection, self.host, self.port, ssl=tls_context
        )
        sockets = self._tcp_server.sockets or ()
        if sockets:
            self._actual_port = sockets[0].getsockname()[1]

        if self.unencrypted_port is not None:
            self._unencrypted_server = await asyncio.start_server(
                self._handle_connection, self.host, self.unencrypted_port
            )

        if self.discoverable:
            await self._start_discovery()

        self._running = True
        self._start_time = time.monotonic()
        self._gc_task = asyncio.ensure_future(self._garbage_collection_loop())
        if self.persistence_periodicity > 0:
            self._persistence_task = asyncio.ensure_future(self._persistence_loop())
        logger.info("Server '%s' started on %s:%s", self.name, self.host, self._actual_port)

    async def stop(self) -> None:
        """Stops the server.

        Attempts to close the client connections cleanly, persists the data when
        persistence is enabled and releases the network resources.
        """
        if not self._running:
            return
        self._running = False

        if self._gc_task is not None:
            self._gc_task.cancel()
            try:
                await self._gc_task
            except asyncio.CancelledError:
                pass
            self._gc_task = None

        if self._persistence_task is not None:
            self._persistence_task.cancel()
            try:
                await self._persistence_task
            except asyncio.CancelledError:
                pass
            self._persistence_task = None

        await self._broadcast_shutdown()

        # Closing the sessions only updates volatile state and the participants
        # of a few games: one final save is enough.
        self._autosave_suspended = True
        for session in list(self._sessions.values()):
            self._close_session(session)
        self._autosave_suspended = False
        self._sessions.clear()

        if self._discovery_transport is not None:
            self._discovery_transport.close()
            self._discovery_transport = None

        for server in (self._tcp_server, self._unencrypted_server):
            if server is not None:
                server.close()
                await server.wait_closed()
        self._tcp_server = None
        self._unencrypted_server = None

        self._save_persistence()
        logger.info("Server '%s' stopped", self.name)

    async def restart(self) -> None:
        """Restarts the server.

        Equivalent to calling :meth:`stop` followed by :meth:`start`, persisting
        and reloading the data when persistence is enabled.
        """
        await self.stop()
        await self.start()

    def save_persistence(self) -> None:
        """Immediately saves persistent server data.

        This method has no effect if persistence is not enabled.
        """
        self._save_persistence()

    def _build_tls_context(self) -> ssl.SSLContext:
        """Builds the TLS 1.3 context used to secure the main TCP port.

        Returns:
            ssl.SSLContext: The configured server-side TLS context.

        Raises:
            ValueError: If the certificate material cannot be loaded or
                generated.
        """
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        if self.tls_self_signed:
            cert_path, key_path = self._generate_self_signed_cert()
        else:
            cert_path, key_path = self.tls_cert_path, self.tls_key_path
        if cert_path is None or key_path is None:
            raise ValueError("Missing TLS certificate or key path.")
        try:
            context.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
        except (ssl.SSLError, OSError) as exc:
            logger.exception("Failed to load the TLS certificate chain.")
            raise ValueError(f"Cannot load TLS material: {exc}") from exc
        return context

    def _generate_self_signed_cert(self) -> tuple[Path, Path]:
        """Generates a self-signed certificate and its private key.

        Returns:
            Tuple[Path, Path]: The paths to the generated certificate and key.

        Raises:
            ValueError: If the ``cryptography`` package is not available.
        """
        try:
            import datetime

            from cryptography import x509
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import rsa
            from cryptography.x509.oid import NameOID
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise ValueError(
                "Self-signed TLS certificates require the 'cryptography' package."
            ) from exc

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = issuer = x509.Name(
            [x509.NameAttribute(NameOID.COMMON_NAME, self.tls_domain)]
        )
        now = datetime.datetime.now(datetime.timezone.utc)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=365))
            .add_extension(
                x509.SubjectAlternativeName([x509.DNSName(self.tls_domain)]),
                critical=False,
            )
            .sign(key, hashes.SHA256())
        )

        cert_dir = Path("data")
        cert_dir.mkdir(parents=True, exist_ok=True)
        cert_path = cert_dir / "self_signed_cert.pem"
        key_path = cert_dir / "self_signed_key.pem"
        cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        return cert_path, key_path

    async def _start_discovery(self) -> None:
        """Sets up the multicast UDP endpoint used for network discovery."""
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", self.multicast_port))
        group_bin = socket.inet_aton(self.multicast_group)
        membership = group_bin + socket.inet_aton("0.0.0.0")
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _DiscoveryProtocol(self), sock=sock
        )
        self._discovery_transport = transport  # type: ignore[assignment]

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #
    def _ensure_server_admin(self) -> None:
        """Creates the default server administrator when none exists.

        The persistence layer must be loaded before this method is called so
        that a restored administrator prevents the bootstrap account from
        being created.
        """
        if any(user.role == UserRole.SERVER_ADMIN for user in self._users.values()):
            return

        admin = self._users.get("admin")
        if admin is None:
            try:
                admin = User(username="admin", password="admin")
            except UserAlreadyExistsError:
                # ``User`` keeps a process-wide username registry.  A username
                # left by another server instance must not prevent this
                # server from bootstrapping its own account.
                User._existing_usernames.discard("admin")
                admin = User(username="admin", password="admin")
        else:
            admin.change_password("admin")

        admin.role = UserRole.SERVER_ADMIN
        self._users[admin.username] = admin
        self._maybe_autosave()

    def _discover_persistence_from_save(self) -> None:
        """Restores persistence enabled at runtime during a previous session.

        A server started without ``persistence_mode`` cannot know which save
        file to read. The format and path recorded in a save file by
        ``_save_persistence`` are therefore used to re-enable persistence at
        startup. An explicit constructor configuration always takes precedence,
        and a save file without those fields is left untouched.
        """
        candidates: list[tuple[Path, SaveFormat]] = []
        if self.persistence_path is not None:
            candidates.append((self.persistence_path, self._persistence_format))
        else:
            candidates.extend(
                (
                    (DEFAULT_JSON_PERSISTENCE_PATH, SaveFormat.JSON),
                    (DEFAULT_SQLITE_PERSISTENCE_PATH, SaveFormat.SQLITE),
                )
            )
        for path, save_format in candidates:
            if not path.exists():
                continue
            try:
                config = Save(path, save_format).load_server_config()
            except MultiplayerError:
                continue
            mode = config.get("persistence_mode")
            if not isinstance(mode, str):
                continue
            try:
                discovered_format = SaveFormat(mode)
            except ValueError:
                continue
            saved_path = config.get("persistence_path")
            self.persistence_path = (
                Path(saved_path) if isinstance(saved_path, str) and saved_path else path
            )
            self._persistence_format = discovered_format
            self.persistence_mode = discovered_format
            return

    def _load_persistence(self) -> None:
        """Loads persistent data into memory when persistence is enabled."""
        if self.persistence_mode is None or self.persistence_path is None:
            return
        self.persistence_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._save = Save(self.persistence_path, self.persistence_mode)
            config = self._save.load_server_config()
            if isinstance(config.get("name"), str):
                self.name = config["name"]
            stored_id = self._normalize_instance_id(config.get("instance_id"))
            if stored_id is not None and not self._instance_id_explicit:
                self._instance_id = stored_id
            for field in (
                "user_registration_enabled",
                "orphan_games_allowed",
                "unauthenticated_game_creation_allowed",
                "unauthenticated_player_join_allowed",
                "unauthenticated_observer_join_allowed",
                "participants_visible_to_all",
                "finished_game_deletion_allowed",
                "pending_game_deletion_allowed",
                "hidden",
                "persistence_on_change",
            ):
                if isinstance(config.get(field), bool):
                    setattr(self, field, config[field])
            authority = config.get("finished_game_deletion_authority")
            if (
                isinstance(authority, int)
                and not isinstance(authority, bool)
                and authority in FINISHED_GAME_DELETION_AUTHORITIES
            ):
                self.finished_game_deletion_authority = authority
            authority = config.get("pending_game_deletion_authority")
            if (
                isinstance(authority, int)
                and not isinstance(authority, bool)
                and authority in PENDING_GAME_DELETION_AUTHORITIES
            ):
                self.pending_game_deletion_authority = authority
            if (
                isinstance(config.get("persistence_periodicity"), int)
                and not isinstance(config.get("persistence_periodicity"), bool)
                and config["persistence_periodicity"] >= 0
            ):
                self.persistence_periodicity = config["persistence_periodicity"]
            if isinstance(config.get("server_hash"), str) or config.get("server_hash") is None:
                self._server_hash = config.get("server_hash")
            for game in self._save.load(Game):
                self._games[game.ID] = game
            for group in self._save.load(GameGroup):
                self._prune_group_games(group)
                self._groups[group.ID] = group
            for player in self._save.load(Player):
                self._players[player.ID] = player
            for user in self._save.load(User):
                self._users[user.username] = user
            for template in self._save.load(PlayerFactoryTemplate):
                self._factory_templates[template.ID] = template
            for template in self._save.load(GameFactoryTemplate):
                self._game_factory_templates[template.ID] = template
            self._restore_game_participants()
            creators = config.get("game_creators")
            if isinstance(creators, dict):
                self._game_creator_user = {
                    game_id: username
                    for game_id, username in creators.items()
                    if game_id in self._games and username in self._users
                }
            if stored_id != self._instance_id:
                # Record the identity at once, without waiting for the next
                # save, so that a crash cannot make the server lose it. The
                # buffer holds the data just loaded: writing it back leaves
                # them unchanged.
                self._save.save_server_config({**config, "instance_id": self._instance_id})
                self._save.flush()
        except MultiplayerError:
            logger.exception("Failed to load persistent data.")

    def _restore_game_participants(self) -> None:
        """Rebuilds the participants of the games restored from the save file.

        A save file stores the IDs of the players and observers of a game.
        Only the IDs of the players known by the server and belonging to a
        user account are kept, in their original order, which gives the turns:
        a guest player belonged to a session that no longer exists. The role
        of each kept participant is recorded, so that it can be listed, leave
        the game or be kicked.
        """
        persistent_ids = self._persistent_player_ids()
        for game in self._games.values():
            roles: dict[str, str] = {}
            players: list[str] = []
            observers: list[str] = []
            for saved_ids, kept, role in (
                (game.players, players, "PLAYER"),
                (game.observers, observers, "OBSERVER"),
            ):
                for player_id in saved_ids:
                    if (
                        player_id not in self._players
                        or player_id not in persistent_ids
                        or player_id in roles
                    ):
                        continue
                    kept.append(player_id)
                    roles[player_id] = role
            # The restored lists are replaced in place, as the save layer does:
            # joining again would check the passwords and the capacities.
            game._players = players
            game._observers = observers
            self._game_roles[game.ID] = roles

    def _prune_group_games(self, group: GameGroup) -> None:
        """Drops the unknown games from a group restored from the save file.

        A group stores the IDs of its games. Only the IDs of the games known
        by the server are kept, in their original order.

        Args:
            group (GameGroup): The group restored from the save file.
        """
        for game_id in group.games:
            if game_id not in self._games:
                group.remove_game(game_id)

    def _group_games(self, group: GameGroup) -> list[Game]:
        """Returns the games of a group known by the server, in group order.

        Args:
            group (GameGroup): The group to inspect.

        Returns:
            List[Game]: The games of the group.
        """
        return [self._games[game_id] for game_id in group.games if game_id in self._games]

    def _save_persistence(
        self, overrides: dict[str, Any] | None = None
    ) -> None:
        """Persists the in-memory domain objects when persistence is enabled.

        The save buffer is cleared first so that objects deleted from the
        server are also removed from the save file. Only the players of a user
        account are saved: a guest player belongs to a session, which does not
        survive a restart, so it could never be used again. The games keep
        the IDs of all their participants, guests included.

        Args:
            overrides (Dict[str, Any] | None): Values replacing the ones
                normally written to the saved configuration. Used to record a
                disabling of persistence before its format is cleared.
        """
        if self.persistence_mode is None or self.persistence_path is None:
            return
        try:
            if self._save is None:
                self._save = Save(self.persistence_path, self.persistence_mode)
            self._save.clear()
            for game in self._games.values():
                self._save.save(game)
            for group in self._groups.values():
                self._save.save(group)
            for template in self._factory_templates.values():
                self._save.save(template)
            for template in self._game_factory_templates.values():
                self._save.save(template)
            # The users are saved before the players: saving a user cleans its
            # list of players, which then gives the players worth persisting.
            for user in self._users.values():
                self._save.save(user)
            persistent_ids = self._persistent_player_ids()
            for player in self._players.values():
                if player.ID in persistent_ids:
                    self._save.save(player)
            config: dict[str, Any] = {
                "name": self.name,
                "instance_id": self._instance_id,
                "user_registration_enabled": self.user_registration_enabled,
                "orphan_games_allowed": self.orphan_games_allowed,
                "unauthenticated_game_creation_allowed": self.unauthenticated_game_creation_allowed,
                "unauthenticated_player_join_allowed": self.unauthenticated_player_join_allowed,
                "unauthenticated_observer_join_allowed": self.unauthenticated_observer_join_allowed,
                "participants_visible_to_all": self.participants_visible_to_all,
                "finished_game_deletion_allowed": self.finished_game_deletion_allowed,
                "finished_game_deletion_authority": self.finished_game_deletion_authority,
                "pending_game_deletion_allowed": self.pending_game_deletion_allowed,
                "pending_game_deletion_authority": self.pending_game_deletion_authority,
                "hidden": self.hidden,
                "persistence_on_change": self.persistence_on_change,
                "persistence_periodicity": self.persistence_periodicity,
                "persistence_mode": (
                    self.persistence_mode.value if self.persistence_mode is not None else None
                ),
                "persistence_path": (
                    str(self.persistence_path) if self.persistence_path is not None else None
                ),
                "server_hash": self._server_hash,
                "game_creators": {
                    game_id: username
                    for game_id, username in self._game_creator_user.items()
                    if game_id in self._games
                },
            }
            if overrides:
                config.update(overrides)
            self._save.save_server_config(config)
            self._save.flush()
        except MultiplayerError:
            logger.exception("Failed to persist data.")

    def _maybe_autosave(self) -> None:
        """Saves the persistent data when change-triggered saving is enabled.

        The helper does nothing when persistence is disabled or when it is
        called from an operation that already saves or restores the data. It is
        deliberately synchronous: like :meth:`_save_persistence`, it can be
        called from both synchronous handlers and asynchronous ones, but it
        blocks the event loop for the duration of the disk write.
        """
        if self.persistence_on_change and not self._autosave_suspended:
            self._save_persistence()

    # ------------------------------------------------------------------ #
    # Serialization and framing
    # ------------------------------------------------------------------ #
    @staticmethod
    def _encode_message(message: dict[str, Any], binary: bool) -> bytes:
        """Serializes and frames a message for TCP transmission.

        Args:
            message (Dict[str, Any]): The message to serialize.
            binary (bool): Whether to use MessagePack instead of JSON.

        Returns:
            bytes: The framed message (4-byte big-endian length + payload).
        """
        if binary and _MSGPACK_AVAILABLE:
            body = msgpack.packb(message, use_bin_type=True)
        else:
            body = json.dumps(message).encode("utf-8")
        return struct.pack(">I", len(body)) + body

    @staticmethod
    def _decode_body(body: bytes) -> dict[str, Any]:
        """Deserializes a received message body.

        The serialization format is detected automatically: JSON is attempted
        first, then MessagePack as a fallback.

        Args:
            body (bytes): The raw message body (without the length header).

        Returns:
            Dict[str, Any]: The deserialized message.

        Raises:
            ValueError: If the body cannot be deserialized into a mapping.
        """
        try:
            message = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            if not _MSGPACK_AVAILABLE:
                raise ValueError("Cannot decode message body.")
            try:
                message = msgpack.unpackb(body, raw=False)
            except Exception as exc:  # pragma: no cover - defensive
                raise ValueError("Cannot decode message body.") from exc
        if not isinstance(message, dict):
            # Keep the documented ValueError contract for malformed payloads.
            raise ValueError("Message is not a JSON/MessagePack object.")  # noqa: TRY004
        return message

    async def _read_message(self, reader: "asyncio.StreamReader") -> dict[str, Any] | None:
        """Reads a single length-prefixed message from a TCP stream.

        Args:
            reader (asyncio.StreamReader): The stream reader to consume.

        Returns:
            Dict[str, Any] | None: The decoded message, or ``None`` if the
            connection was closed.

        Raises:
            ValueError: If the message body cannot be decoded.
        """
        header = await reader.readexactly(LENGTH_HEADER_SIZE)
        (length,) = struct.unpack(">I", header)
        body = await reader.readexactly(length)
        return self._decode_body(body)

    # ------------------------------------------------------------------ #
    # Connection handling and dispatch
    # ------------------------------------------------------------------ #
    async def _handle_connection(
        self, reader: "asyncio.StreamReader", writer: "asyncio.StreamWriter"
    ) -> None:
        """Handles the lifecycle of a single client TCP connection.

        Args:
            reader (asyncio.StreamReader): The stream reader for the client.
            writer (asyncio.StreamWriter): The stream writer for the client.
        """
        peername = writer.get_extra_info("peername")
        session = ClientSession(str(uuid.uuid4()), writer, peername)
        # A server password lifts the level to BASE; otherwise OPEN behaves as BASE.
        session.access_level = AccessLevel.OPEN if self.password_required else AccessLevel.BASE
        self._sessions[session.session_id] = session
        logger.info("Client connected: %s", peername)
        try:
            while self._running:
                try:
                    message = await self._read_message(reader)
                except (asyncio.IncompleteReadError, ConnectionError):
                    break
                except ValueError:
                    await self._send(
                        session,
                        self._make_error("ERROR", "INVALID_MESSAGE", "Malformed message."),
                    )
                    continue
                if message is None:
                    break
                await self._dispatch(session, message)
        finally:
            self._close_session(session)
            self._sessions.pop(session.session_id, None)
            logger.info("Client disconnected: %s", peername)

    async def _dispatch(self, session: ClientSession, message: dict[str, Any]) -> None:
        """Validates and routes an incoming request to its handler.

        Args:
            session (ClientSession): The originating client session.
            message (Dict[str, Any]): The decoded request message.
        """
        request_id = message.get("request_id")
        msg_type = message.get("type")
        version = message.get("version")

        if not isinstance(msg_type, str):
            await self._send(
                session, self._make_error("ERROR", "INVALID_MESSAGE", "Missing type.", request_id)
            )
            return
        if version != PROTOCOL_VERSION:
            await self._send(
                session,
                self._make_error(
                    "ERROR", "UNSUPPORTED_VERSION", "Unsupported protocol version.", request_id
                ),
            )
            return

        handler = getattr(self, f"_handle_{msg_type.lower()}", None)
        response_type = self._RESPONSE_TYPES.get(msg_type, "ERROR")
        if handler is None or msg_type not in self._MIN_ACCESS:
            await self._send(
                session,
                self._make_error("ERROR", "UNKNOWN_TYPE", f"Unknown type: {msg_type}", request_id),
            )
            return

        if session.access_level < self._MIN_ACCESS[msg_type]:
            await self._send(
                session,
                self._make_response(
                    response_type,
                    {
                        "success": False,
                        "error_code": "INSUFFICIENT_PERMISSIONS",
                        "message": "Insufficient access level for this request.",
                    },
                    request_id,
                ),
            )
            return

        payload = message.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        try:
            result = await self._call_handler(handler, session, payload)
        except Exception:  # pragma: no cover - defensive
            logger.exception("Unhandled error while processing %s", msg_type)
            await self._send(
                session,
                self._make_response(
                    response_type,
                    {
                        "success": False,
                        "error_code": "INTERNAL_ERROR",
                        "message": "Internal server error.",
                    },
                    request_id,
                ),
            )
            return

        resp_type, resp_payload = result
        # Saving after the handler has completed keeps the snapshot consistent
        # for operations that mutate several objects in sequence.
        if msg_type in self._AUTOSAVE_REQUESTS and resp_payload.get("success") is True:
            self._maybe_autosave()
        await self._send(session, self._make_response(resp_type, resp_payload, request_id))

    @staticmethod
    async def _call_handler(handler: Any, session: ClientSession, payload: dict[str, Any]) -> Any:
        """Invokes a handler, awaiting it if it is a coroutine.

        Args:
            handler (Any): The bound handler method.
            session (ClientSession): The originating client session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Any: A ``(response_type, response_payload)`` tuple.
        """
        result = handler(session, payload)
        if asyncio.iscoroutine(result):
            return await result
        return result

    @staticmethod
    def _make_response(
        response_type: str, payload: dict[str, Any], request_id: str | None = None
    ) -> dict[str, Any]:
        """Builds a protocol response message.

        Args:
            response_type (str): The response message type.
            payload (Dict[str, Any]): The response payload.
            request_id (str | None): The correlation identifier to echo back.

        Returns:
            Dict[str, Any]: The complete response message.
        """
        message: dict[str, Any] = {
            "type": response_type,
            "version": PROTOCOL_VERSION,
            "payload": payload,
        }
        if request_id is not None:
            message["request_id"] = request_id
        return message

    @staticmethod
    def _make_error(
        response_type: str,
        error_code: str,
        message: str,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Builds a protocol error response message.

        Args:
            response_type (str): The response message type.
            error_code (str): The machine-readable error code.
            message (str): The human-readable error message.
            request_id (str | None): The correlation identifier to echo back.

        Returns:
            Dict[str, Any]: The complete error message.
        """
        return GameServer._make_response(
            response_type,
            {"success": False, "error_code": error_code, "message": message},
            request_id,
        )

    async def _send(
        self, session: ClientSession, message: dict[str, Any], binary: bool = False
    ) -> None:
        """Sends a framed message to a single client.

        Args:
            session (ClientSession): The destination session.
            message (Dict[str, Any]): The message to send.
            binary (bool): Whether to use MessagePack encoding.
        """
        writer = session.writer
        try:
            writer.write(self._encode_message(message, binary))
            await writer.drain()
        except ConnectionError:
            logger.debug("Failed to send message to %s", session.peername)

    def _close_session(self, session: ClientSession) -> None:
        """Closes a client session and releases its resources.

        Args:
            session (ClientSession): The session to close.
        """
        for game_id in list(session.joined_games):
            self._remove_session_players_from_game(session, game_id)
        session.factory_game_id = None
        session.factory_group_id = None
        with suppress(Exception):  # pragma: no cover - defensive
            session.writer.close()
        # The departed guest players have been removed from the participants of
        # their games: those lists are part of the saved data.
        self._maybe_autosave()

    def _remove_session_players_from_game(self, session: ClientSession, game_id: str) -> None:
        """Removes the guest players of a session from a game on disconnection.

        A guest player only exists for the session that created it, so it
        leaves its games with the connection. A player listed in the
        ``players_id`` of a user account stays in its games: the user finds
        them again from any later session, including after a restart of a
        server with persistence enabled.

        Args:
            session (ClientSession): The disconnecting session.
            game_id (str): The game to clean up.
        """
        game = self._games.get(game_id)
        if game is None:
            return
        roles = self._game_roles.get(game_id, {})
        persistent_ids = self._persistent_player_ids()
        player_left = False
        for player_id in list(session.players):
            if player_id not in roles or player_id in persistent_ids:
                continue
            try:
                if roles[player_id] == "OBSERVER":
                    game.remove_observer(player_id)
                else:
                    game.remove_player(player_id)
                    player_left = True
            except PlayerNotFoundInGameError:
                pass
            roles.pop(player_id, None)
        session.joined_games.discard(game_id)
        if player_left:
            self._schedule_factory_update(game_id)

    def _persistent_player_ids(self) -> set[str]:
        """Returns the IDs of the players listed by a user account.

        Returns:
            Set[str]: The IDs of the persistent players.
        """
        return {
            player_id
            for user in self._users.values()
            for player_id in user.players_id
        }

    def _remove_player_from_games(self, player_id: str) -> set[str]:
        """Removes a player from every game it takes part in.

        Args:
            player_id (str): The ID of the player to remove.

        Returns:
            Set[str]: The IDs of the games the player left as a player (not as
            an observer).
        """
        left: set[str] = set()
        for game_id, roles in self._game_roles.items():
            role = roles.pop(player_id, None)
            game = self._games.get(game_id)
            if role is None or game is None:
                continue
            try:
                if role == "OBSERVER":
                    game.remove_observer(player_id)
                else:
                    game.remove_player(player_id)
                    left.add(game_id)
            except PlayerNotFoundInGameError:
                pass
        return left

    # ------------------------------------------------------------------ #
    # Broadcasting and notifications
    # ------------------------------------------------------------------ #
    async def _broadcast(
        self, session_ids: set[str], message: dict[str, Any], binary: bool = True
    ) -> None:
        """Sends a notification to a set of sessions.

        Args:
            session_ids (Set[str]): The IDs of the destination sessions.
            message (Dict[str, Any]): The notification message.
            binary (bool): Whether to use MessagePack encoding.
        """
        for session_id in list(session_ids):
            session = self._sessions.get(session_id)
            if session is not None:
                await self._send(session, message, binary=binary)

    async def _broadcast_group(self, group_id: str, message: dict[str, Any]) -> None:
        """Sends a notification to every client subscribed to a group.

        Args:
            group_id (str): The concerned group ID.
            message (Dict[str, Any]): The notification message.
        """
        targets = {
            session.session_id
            for session in self._sessions.values()
            if group_id in session.subscribed_groups
        }
        await self._broadcast(targets, message)

    async def _broadcast_game(self, game_id: str, message: dict[str, Any]) -> None:
        """Sends a notification to every client participating in a game.

        Args:
            game_id (str): The concerned game ID.
            message (Dict[str, Any]): The notification message.
        """
        targets = {
            session.session_id
            for session in self._sessions.values()
            if game_id in session.joined_games
        }
        await self._broadcast(targets, message)

    async def _broadcast_shutdown(self) -> None:
        """Notifies every connected client that the server is shutting down."""
        message = {
            "type": "SERVER_SHUTDOWN",
            "version": PROTOCOL_VERSION,
            "payload": {"delay": 0, "message": "The server is shutting down."},
        }
        await self._broadcast(set(self._sessions), message)

    def _factory_exclusions(self, game: Game) -> list[dict[str, Any]]:
        """Computes the exclusions of the unique options of a game factory.

        Args:
            game (Game): The game concerned.

        Returns:
            List[Dict[str, Any]]: One ``{option_id, exclusions}`` entry per
            unique option, in their order of definition.
        """
        factory = game.player_factory
        if factory is None:
            return []
        result = []
        for option_id, _ in factory.options:
            entry = factory._find(option_id)
            if entry.unicity:
                result.append({"option_id": option_id, "exclusions": factory._exclusions(entry)})
        return result

    async def _notify_factory_update(self, game_id: str) -> None:
        """Sends ``GAME_FACTORY_UPDATED`` to the sessions subscribed to a game.

        Args:
            game_id (str): The ID of the game whose players changed.
        """
        game = self._games.get(game_id)
        if game is None or game.player_factory is None:
            return
        targets = {
            session.session_id
            for session in self._sessions.values()
            if session.factory_game_id == game_id
        }
        if not targets:
            return
        message = {
            "type": "GAME_FACTORY_UPDATED",
            "version": PROTOCOL_VERSION,
            "payload": {"game_id": game_id, "options": self._factory_exclusions(game)},
        }
        await self._broadcast(targets, message)

    def _schedule_factory_update(self, game_id: str) -> None:
        """Schedules a ``GAME_FACTORY_UPDATED`` notification from synchronous code.

        Args:
            game_id (str): The ID of the game whose players changed.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self._notify_factory_update(game_id))

    def _unsubscribe_factory(self, game_id: str) -> None:
        """Ends every subscription to the player factory of a game.

        Args:
            game_id (str): The ID of the game concerned.
        """
        for session in self._sessions.values():
            if session.factory_game_id == game_id:
                session.factory_game_id = None

    def _game_creation_factory_exclusions(self, group: GameGroup) -> list[dict[str, Any]]:
        """Computes the exclusions of the unique options of a group game factory.

        Args:
            group (GameGroup): The group concerned.

        Returns:
            List[Dict[str, Any]]: One ``{option_id, exclusions}`` entry per
            unique option, in their order of definition.
        """
        factory = group.game_factory
        if factory is None:
            return []
        result = []
        for option_id, _ in factory.options:
            entry = factory._find(option_id)
            if entry.unicity:
                result.append({"option_id": option_id, "exclusions": factory._exclusions(entry)})
        return result

    async def _notify_game_creation_factory_update(self, group_id: str) -> None:
        """Sends ``GAME_CREATION_FACTORY_UPDATED`` to the subscribed sessions.

        Args:
            group_id (str): The ID of the group whose game factory changed.
        """
        group = self._groups.get(group_id)
        if group is None or group.game_factory is None:
            return
        targets = {
            session.session_id
            for session in self._sessions.values()
            if session.factory_group_id == group_id
        }
        if not targets:
            return
        message = {
            "type": "GAME_CREATION_FACTORY_UPDATED",
            "version": PROTOCOL_VERSION,
            "payload": {
                "group_id": group_id,
                "options": self._game_creation_factory_exclusions(group),
            },
        }
        await self._broadcast(targets, message)

    def _schedule_game_creation_factory_update(self, group_id: str) -> None:
        """Schedules a group factory update notification from synchronous code."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self._notify_game_creation_factory_update(group_id))

    def _unsubscribe_game_creation_factory(self, group_id: str) -> None:
        """Ends every subscription to the game factory of a group."""
        for session in self._sessions.values():
            if session.factory_group_id == group_id:
                session.factory_group_id = None

    async def _garbage_collection_loop(self) -> None:
        """Periodically removes the players that are no longer needed."""
        while self._running:
            try:
                await asyncio.sleep(self.garbage_collection_periodicity)
            except asyncio.CancelledError:
                break
            self._collect_finished_players()

    async def _persistence_loop(self) -> None:
        """Periodically saves server data when persistence is enabled."""
        while self._running:
            try:
                await asyncio.sleep(self.persistence_periodicity)
            except asyncio.CancelledError:
                break
            if self._running and self.persistence_mode is not None:
                self._save_persistence()

    def _collect_finished_players(self) -> None:
        """Removes the players that are no longer needed.

        Two kinds of players are removed:

        * the players only associated with finished games;
        * the players associated with no game that are no longer reachable,
          i.e. attached to no open session and listed by no user account (for
          instance the player of a guest whose session has been closed).

        A player associated with no game but still reachable (for instance a
        newly created player waiting to be assigned to a game) is kept. A
        removed player is also detached from the sessions and from the
        ``players_id`` list of the user accounts. The finished games keep their
        participants, so that their results remain available.
        """
        states: dict[str, list[GameState]] = {}
        for game_id, roles in self._game_roles.items():
            game = self._games.get(game_id)
            if game is None:
                continue
            for player_id in roles:
                states.setdefault(player_id, []).append(game.game_state)
        finished = {
            player_id
            for player_id, player_states in states.items()
            if all(state == GameState.FINISHED for state in player_states)
        }
        reachable = self._persistent_player_ids()
        for session in self._sessions.values():
            reachable.update(session.players)
        unreachable = {
            player_id
            for player_id in self._players
            if player_id not in states and player_id not in reachable
        }
        finished.intersection_update(self._players)
        finished.update(unreachable)
        if not finished:
            return
        for player_id in finished:
            self._players.pop(player_id, None)
        for session in self._sessions.values():
            session.detach_players(finished)
        for user in self._users.values():
            user.players_id[:] = [pid for pid in user.players_id if pid not in finished]
        self._maybe_autosave()

    # ------------------------------------------------------------------ #
    # Connection and access handlers
    # ------------------------------------------------------------------ #
    def _handle_protocol_info(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``PROTOCOL_INFO`` request (version, revision and features).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        return "PROTOCOL_INFO_RESPONSE", {
            "success": True,
            "version": PROTOCOL_VERSION,
            "revision": PROTOCOL_REVISION,
            "features": list(PROTOCOL_FEATURES),
            "instance_id": self._instance_id,
            "library_version": LIBRARY_VERSION,
            "message": "Protocol information retrieved successfully",
        }

    def _handle_server_auth(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``SERVER_AUTH`` request (server password presentation).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        password = payload.get("password")
        if not _check_password(password, self._server_hash):
            return "AUTH_RESPONSE", {
                "success": False,
                "access_level": session.access_level.name,
                "error_code": "INVALID_PASSWORD",
                "message": "Invalid server password.",
            }
        session.access_level = max(session.access_level, AccessLevel.BASE)
        return "AUTH_RESPONSE", {
            "success": True,
            "access_level": session.access_level.name,
            "message": "Authentication successful",
        }

    def _handle_user_login(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``USER_LOGIN`` request (user authentication).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        username = payload.get("username")
        password = payload.get("password")
        if session.user is not None:
            return "AUTH_RESPONSE", {
                "success": False,
                "access_level": session.access_level.name,
                "error_code": "ALREADY_AUTHENTICATED",
                "message": "Already authenticated.",
            }
        user = self._users.get(username) if isinstance(username, str) else None
        if user is None or not _check_password(password, user.hash):
            return "AUTH_RESPONSE", {
                "success": False,
                "access_level": session.access_level.name,
                "error_code": "INVALID_CREDENTIALS",
                "message": "Invalid username or password",
            }
        session.user = user
        session.access_level = _ROLE_TO_ACCESS.get(user.role, AccessLevel.PLAYER)
        attached = [
            self._players[player_id]
            for player_id in user.players_id
            if player_id in self._players
        ]
        for player in attached:
            session.players[player.ID] = player
        if attached and session.resolve_default_player_id() is None:
            session.set_default_player(attached[0].ID)
        # The active players of the account stay in their games between
        # connections: the session takes them back, to be notified of their
        # updates.
        attached_ids = {player.ID for player in attached}
        session.joined_games.update(
            game_id
            for game_id, roles in self._game_roles.items()
            if attached_ids.intersection(roles)
        )
        return "AUTH_RESPONSE", {
            "success": True,
            "access_level": session.access_level.name,
            "username": user.username,
            **({"email": user.email} if user.email else {}),
            "role": user.role.name,
            "players": [
                {"player_id": player.ID, "name": player.name} for player in attached
            ],
            "message": "Authentication successful",
        }

    def _handle_user_logout(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``USER_LOGOUT`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        if session.user is not None:
            # The players of the account are detached from the session, but
            # stay in their games: they will be attached again at the next
            # authentication of the user.
            detached = set(session.user.players_id).intersection(session.players)
            session.detach_players(detached)
            for game_id in list(session.joined_games):
                roles = self._game_roles.get(game_id, {})
                if not any(player_id in roles for player_id in session.players):
                    session.joined_games.discard(game_id)
        session.user = None
        session.access_level = (
            AccessLevel.OPEN if self.password_required else AccessLevel.BASE
        )
        session.access_level = max(session.access_level, AccessLevel.BASE)
        return "USER_LOGOUT_RESPONSE", {
            "success": True,
            "access_level": session.access_level.name,
            "message": "Logged out successfully",
        }

    # ------------------------------------------------------------------ #
    # Player handlers
    # ------------------------------------------------------------------ #
    def _handle_player_create(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``PLAYER_CREATE`` request (session player creation).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip():
            return "PLAYER_CREATE_RESPONSE", {
                "success": False,
                "error_code": "INVALID_NAME",
                "message": "Invalid player name.",
            }
        is_default = payload.get("is_default")
        sections: dict[str, dict[str, Any]] = {}
        for field in ("static_attributes", "dynamic_attributes", "attributes"):
            value = payload.get(field)
            if value is not None and not isinstance(value, dict):
                return "PLAYER_CREATE_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": f"{field} must be an object.",
                }
            sections[field] = value or {}
        # ``attributes`` is kept for compatibility and equals ``dynamic_attributes``.
        if set(sections["attributes"]).intersection(sections["dynamic_attributes"]):
            return "PLAYER_CREATE_RESPONSE", {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "A key cannot appear in both attributes and dynamic_attributes.",
            }
        player = Player(name=name)
        player.static_state.update(sections["static_attributes"])
        player.dynamic_state.update(sections["attributes"])
        player.dynamic_state.update(sections["dynamic_attributes"])
        session.players[player.ID] = player
        self._players[player.ID] = player
        if session.user is not None:
            # The player is kept by the account to be found again at its next
            # authentication, as long as it remains active.
            session.user.players_id.append(player.ID)
        if is_default or session.resolve_default_player_id() is None:
            session.set_default_player(player.ID)
        return "PLAYER_CREATE_RESPONSE", {
            "success": True,
            "player_id": player.ID,
            "message": "Player created successfully",
        }

    def _handle_player_list(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``PLAYER_LIST`` request (list of the session players).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        default_id = session.resolve_default_player_id()
        players = [
            {"player_id": player.ID, "name": player.name, "is_default": player.ID == default_id}
            for player in session.players.values()
        ]
        return "PLAYER_LIST_RESPONSE", {"success": True, "players": players}

    def _handle_player_update(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``PLAYER_UPDATE`` request (update a session player).

        The request renames the player, empties its ``static_state`` and
        ``dynamic_state`` attributes (``reset_state``), or both. A player
        taking part in a game cannot be reset, since its attributes belong to
        that game: resetting it lets a client reuse a player that left its
        game for another game, without carrying attributes that could disturb
        it.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        player_id = payload.get("player_id")
        name = payload.get("name")
        reset_state = payload.get("reset_state") is True
        player = session.players.get(player_id) if isinstance(player_id, str) else None
        if player is None:
            return "PLAYER_UPDATE_RESPONSE", {
                "success": False,
                "error_code": "PLAYER_NOT_FOUND",
                "message": "Player not found in this session.",
            }
        if (name is not None or not reset_state) and (
            not isinstance(name, str) or not name.strip()
        ):
            return "PLAYER_UPDATE_RESPONSE", {
                "success": False,
                "error_code": "INVALID_NAME",
                "message": "Invalid player name.",
            }
        if reset_state and any(player.ID in roles for roles in self._game_roles.values()):
            return "PLAYER_UPDATE_RESPONSE", {
                "success": False,
                "error_code": "ALREADY_IN_GAME",
                "message": "Player takes part in a game: its state cannot be reset.",
            }
        if name is not None:
            player.name = name
        if reset_state:
            player.static_state.clear()
            player.dynamic_state.clear()
        return "PLAYER_UPDATE_RESPONSE", {
            "success": True,
            "player_id": player.ID,
            "message": "Player updated successfully",
        }

    def _handle_player_list_all(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``PLAYER_LIST_ALL`` request (admin: every player).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        persistent_ids = self._persistent_player_ids()
        connected_ids: set[str] = set()
        for client in self._sessions.values():
            connected_ids.update(client.players)
        players = []
        for player in self._players.values():
            players.append(
                {
                    "player_id": player.ID,
                    "name": player.name,
                    "connected": player.ID in connected_ids,
                    "is_persistent": player.ID in persistent_ids,
                    "games": self._games_summary_for_player(player.ID),
                }
            )
        return "PLAYER_LIST_ALL_RESPONSE", {"success": True, "players": players}

    def _games_summary_for_player(self, player_id: str) -> list[dict[str, Any]]:
        """Builds the per-game summary for a given player.

        Args:
            player_id (str): The player ID to inspect.

        Returns:
            List[Dict[str, Any]]: The list of game summaries with the role.
        """
        summaries = []
        for game in self._games.values():
            roles = self._game_roles.get(game.ID, {})
            if player_id not in roles:
                continue
            summary = self._game_summary(game)
            summary["role"] = roles[player_id]
            summaries.append(summary)
        return summaries

    # ------------------------------------------------------------------ #
    # User management handlers
    # ------------------------------------------------------------------ #
    def _handle_user_create(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``USER_CREATE`` request (account creation).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        username = payload.get("username")
        password = payload.get("password")
        email = payload.get("email", "")
        role_name = payload.get("role", "PLAYER")
        if not isinstance(username, str) or not username or not isinstance(password, str):
            return "USER_CREATE_RESPONSE", {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "Invalid username or password.",
            }
        try:
            role = UserRole[role_name] if isinstance(role_name, str) else UserRole.PLAYER
        except KeyError:
            return "USER_CREATE_RESPONSE", {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": f"Unknown role: {role_name}",
            }
        is_admin = session.access_level >= AccessLevel.ADMIN
        if not is_admin:
            if role != UserRole.PLAYER:
                return "USER_CREATE_RESPONSE", {
                    "success": False,
                    "error_code": "INSUFFICIENT_PERMISSIONS",
                    "message": "Only an administrator can assign this role.",
                }
            if not self.user_registration_enabled:
                return "USER_CREATE_RESPONSE", {
                    "success": False,
                    "error_code": "REGISTRATION_DISABLED",
                    "message": "User registration is disabled.",
                }
        try:
            user = User(username=username, password=password, email=email if isinstance(email, str) else "")
        except UserAlreadyExistsError:
            return "USER_CREATE_RESPONSE", {
                "success": False,
                "error_code": "USER_ALREADY_EXISTS",
                "message": "Username already taken",
            }
        user.role = role
        self._users[user.username] = user
        self._audit("USER_CREATE", session, username)
        return "USER_CREATE_RESPONSE", {
            "success": True,
            "username": user.username,
            "message": "User account created successfully",
        }

    def _handle_user_update(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``USER_UPDATE`` request (account modification).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        username = payload.get("username")
        user = self._users.get(username) if isinstance(username, str) else None
        if user is None:
            return "USER_UPDATE_RESPONSE", {
                "success": False,
                "error_code": "USER_NOT_FOUND",
                "message": "User not found",
            }
        is_admin = session.access_level >= AccessLevel.ADMIN
        is_owner = session.user is not None and session.user.username == username
        if not is_admin and not is_owner:
            return "USER_UPDATE_RESPONSE", {
                "success": False,
                "error_code": "INSUFFICIENT_PERMISSIONS",
                "message": "Cannot modify this user.",
            }
        if ("role" in payload or "managed_groups" in payload) and not is_admin:
            return "USER_UPDATE_RESPONSE", {
                "success": False,
                "error_code": "INSUFFICIENT_PERMISSIONS",
                "message": "Only an administrator can change role or managed groups.",
            }
        new_password = payload.get("password")
        if isinstance(new_password, str) and new_password:
            user.change_password(new_password)
        if isinstance(payload.get("email"), str):
            user.email = payload["email"]
        if is_admin and isinstance(payload.get("role"), str):
            try:
                user.role = UserRole[payload["role"]]
            except KeyError:
                return "USER_UPDATE_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "Unknown role.",
                }
        if is_admin and isinstance(payload.get("managed_groups"), list):
            user.groups_id.clear()
            user.groups_id.extend(
                gid for gid in payload["managed_groups"] if gid in self._groups
            )
        self._audit("USER_UPDATE", session, username)
        return "USER_UPDATE_RESPONSE", {
            "success": True,
            "username": user.username,
            "message": "User account updated successfully",
        }

    async def _handle_user_delete(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``USER_DELETE`` request (account deletion).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        username = payload.get("username")
        user = self._users.get(username) if isinstance(username, str) else None
        if user is None:
            return "USER_DELETE_RESPONSE", {
                "success": False,
                "error_code": "USER_NOT_FOUND",
                "message": "User not found",
            }
        if session.user is not None and session.user.username == username:
            return "USER_DELETE_RESPONSE", {
                "success": False,
                "error_code": "CANNOT_DELETE_SELF",
                "message": "Cannot delete your own account.",
            }
        self._users.pop(username, None)
        # The players of an account outlive its connections in their games, so
        # they must leave them with the account.
        account_players = set(user.players_id)
        left_games: set[str] = set()
        for player_id in account_players:
            self._players.pop(player_id, None)
            left_games.update(self._remove_player_from_games(player_id))
        for client in self._sessions.values():
            client.detach_players(account_players)
        for game_id, creator in list(self._game_creator_user.items()):
            if creator == username:
                self._game_creator_user.pop(game_id, None)
        User._existing_usernames.discard(username)
        for game_id in left_games:
            await self._notify_factory_update(game_id)
        self._audit("USER_DELETE", session, username)
        return "USER_DELETE_RESPONSE", {
            "success": True,
            "username": username,
            "message": "User account deleted successfully",
        }

    def _handle_user_list(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``USER_LIST`` request (connected users).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        seen: set[str] = set()
        users = []
        for client in self._sessions.values():
            if client.user is None or client.user.username in seen:
                continue
            seen.add(client.user.username)
            users.append({"username": client.user.username, "role": client.user.role.name})
        return "USER_LIST_RESPONSE", {"success": True, "users": users}

    def _handle_user_list_all(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``USER_LIST_ALL`` request (every account).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        is_admin = session.access_level >= AccessLevel.ADMIN
        users = [
            {
                "username": user.username,
                "role": user.role.name,
                "managed_groups": list(user.groups_id),
                **({"email": user.email} if is_admin else {}),
            }
            for user in self._users.values()
        ]
        return "USER_LIST_ALL_RESPONSE", {"success": True, "users": users}

    # ------------------------------------------------------------------ #
    # Game helpers
    # ------------------------------------------------------------------ #
    def _game_summary(self, game: Game) -> dict[str, Any]:
        """Builds the public summary of a game.

        Args:
            game (Game): The game to summarize.

        Returns:
            Dict[str, Any]: The summary used in list and notification messages.
        """
        return {
            "game_id": game.ID,
            "name": game.name,
            "state": game.game_state.name,
            "players_count": len(game.players),
            "min_players": game.min_players,
            "max_players": getattr(game, "_max_players", None),
            "observers_count": len(game.observers),
            "max_observers": getattr(game, "_max_observers", None),
            "requires_password": game.hash is not None,
            "has_player_factory": game.player_factory is not None,
            "creator": self._game_creator_user.get(game.ID),
        }

    def _resolve_player(
        self, session: ClientSession, player_id: str | None
    ) -> Player | None:
        """Resolves the player object targeted by a request.

        Args:
            session (ClientSession): The originating session.
            player_id (str | None): The explicit player ID, if any.

        Returns:
            Player | None: The resolved player, or ``None`` if it cannot be
            determined.
        """
        if player_id is None:
            player_id = session.resolve_default_player_id()
        if player_id is None:
            return None
        return self._players.get(player_id)

    def _groups_of_game(self, game_id: str) -> list[str]:
        """Returns the IDs of the groups that contain a given game.

        Args:
            game_id (str): The game ID to look up.

        Returns:
            List[str]: The matching group IDs.
        """
        return [
            group.ID
            for group in self._groups.values()
            if game_id in group.games
        ]

    async def _notify_game_update(self, game: Game, changed_fields: list[str]) -> None:
        """Notifies group subscribers that a game summary changed.

        Args:
            game (Game): The updated game.
            changed_fields (List[str]): The list of changed summary fields.
        """
        summary = self._game_summary(game)
        for group_id in self._groups_of_game(game.ID):
            message = {
                "type": "GROUP_GAME_UPDATED",
                "version": PROTOCOL_VERSION,
                "payload": {
                    "group_id": group_id,
                    "game_id": game.ID,
                    "changed_fields": changed_fields,
                    "game": summary,
                },
            }
            await self._broadcast_group(group_id, message)

    # ------------------------------------------------------------------ #
    # Game handlers
    # ------------------------------------------------------------------ #
    async def _handle_game_create(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_CREATE`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        name = payload.get("name")
        if not isinstance(name, str) or not name:
            return "GAME_CREATE_RESPONSE", {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "A game name is required.",
            }
        if session.user is None and not self.unauthenticated_game_creation_allowed:
            return "GAME_CREATE_RESPONSE", {
                "success": False,
                "error_code": "AUTHENTICATION_REQUIRED",
                "message": "An authenticated user is required to create a game.",
            }
        min_players = payload.get("min_players", 0)
        if min_players is None:
            min_players = 0
        if not isinstance(min_players, int) or isinstance(min_players, bool):
            return "GAME_CREATE_RESPONSE", {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "min_players must be an integer.",
            }
        group_id = payload.get("group_id")
        group = None
        if group_id is None and not self.orphan_games_allowed:
            return "GAME_CREATE_RESPONSE", {
                "success": False,
                "error_code": "ORPHAN_GAMES_DISABLED",
                "message": "Creating a game without a group is disabled.",
            }
        if group_id is not None:
            group = self._groups.get(group_id)
            if group is None:
                return "GAME_CREATE_RESPONSE", {
                    "success": False, "error_code": "GROUP_NOT_FOUND",
                    "message": "Group not found.",
                }
            if not self._authorize_group(session, group, payload.get("group_password")):
                return "GAME_CREATE_RESPONSE", {
                    "success": False, "error_code": "INVALID_GROUP_PASSWORD",
                    "message": "Invalid group password.",
                }
        factory_values = payload.get("game_factory_values")
        if factory_values is not None and not isinstance(factory_values, dict):
            return "GAME_CREATE_RESPONSE", {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "game_factory_values must be an object.",
            }
        if factory_values is not None and (
            group is None or group.game_factory is None
        ):
            return "GAME_CREATE_RESPONSE", {
                "success": False,
                "error_code": "NO_GAME_FACTORY",
                "message": "The group has no game factory.",
            }
        template_id = payload.get("factory_template_id")
        template = None
        if template_id is not None:
            if isinstance(template_id, str):
                template = self._factory_templates.get(template_id)
            if template is None:
                return "GAME_CREATE_RESPONSE", {
                    "success": False,
                    "error_code": "FACTORY_TEMPLATE_NOT_FOUND",
                    "message": "Factory template not found.",
                }
        if factory_values is not None:
            context = self._factory_context(session)
            try:
                # Creation and addition to the group are atomic.
                with group._lock:
                    game = group._game_factory.create_game(factory_values, context)
                    group._add_game_unlocked(game)
            except OptionError as exc:
                return "GAME_CREATE_RESPONSE", self._option_error_payload(exc)
            except PlayerFactoryTemplateNotFoundError:
                # The form chose a player creation template the server does
                # not hold (deleted since, or a typed identifier).
                return "GAME_CREATE_RESPONSE", {
                    "success": False,
                    "error_code": "FACTORY_TEMPLATE_NOT_FOUND",
                    "message": "Player factory template not found.",
                }
            except GameFactoryNotDefinedError:
                return "GAME_CREATE_RESPONSE", {
                    "success": False,
                    "error_code": "NO_GAME_FACTORY",
                    "message": "The group has no game factory.",
                }
            except PasswordError:
                return "GAME_CREATE_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_GROUP_PASSWORD",
                    "message": "Invalid group password.",
                }
        else:
            game = Game(
                name=name,
                max_players=payload.get("max_players"),
                max_observers=payload.get("max_observers"),
                password=payload.get("password"),
                observer_password=payload.get("observer_password"),
                turn_based=bool(payload.get("turn_based", False)),
                min_players=min_players,
            )
            if template is not None:
                # The game has just been created: it is pending and has no player.
                game.create_player_factory(template)
        attributes = payload.get("attributes")
        if isinstance(attributes, dict):
            game.dynamic_state.update(attributes)
        self._games[game.ID] = game
        self._game_roles[game.ID] = {}
        self._game_custom_state[game.ID] = {}
        self._game_creator_session[game.ID] = session.session_id
        if session.user is not None:
            self._game_creator_user[game.ID] = session.user.username
        if group is not None and factory_values is None:
            group.add_game(game)
        if group is not None:
            await self._notify_game_creation_factory_update(group.ID)
        return "GAME_CREATE_RESPONSE", {
            "success": True,
            "game_id": game.ID,
            "message": "Game created successfully",
        }

    def _handle_game_list(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_LIST`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        group_id = payload.get("group_id")
        if group_id is not None:
            group = self._groups.get(group_id)
            if group is None:
                return "GAME_LIST_RESPONSE", {
                    "success": False,
                    "error_code": "GROUP_NOT_FOUND",
                    "message": "Group not found.",
                }
            if (
                not self._can_admin_group(session, group.ID)
                and not self._authorize_group(session, group, payload.get("group_password"))
            ):
                return "GAME_LIST_RESPONSE", {
                    "success": False, "error_code": "INVALID_GROUP_PASSWORD",
                    "message": "Invalid group password.",
                }
            games = [self._game_summary(game) for game in self._group_games(group)]
        else:
            games = [self._game_summary(game) for game in self._games.values()]
        return "GAME_LIST_RESPONSE", {"success": True, "games": games}

    def _handle_game_participants_list(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_PARTICIPANTS_LIST`` request.

        The participants of a game are visible to every client when the
        ``participants_visible_to_all`` setting is enabled. Otherwise, only a
        server administrator, an administrator of a group holding the game,
        and the creator of the game may read them.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        game = self._games.get(payload.get("game_id"))
        if game is None:
            return "GAME_PARTICIPANTS_LIST_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        if not (
            self.participants_visible_to_all
            or self._can_control_game(session, game.ID)
            or self._is_game_creator(session, game.ID)
        ):
            return "GAME_PARTICIPANTS_LIST_RESPONSE", {
                "success": False,
                "error_code": "INSUFFICIENT_PERMISSIONS",
                "message": "The participants of this game are not visible.",
            }
        participants = []
        factory = game.player_factory
        for player_id, role in self._game_roles.get(game.ID, {}).items():
            player = self._players.get(player_id)
            if player is None:
                continue
            participant = {"player_id": player.ID, "name": player.name, "role": role}
            if role == "PLAYER" and factory is not None:
                participant["options"] = factory.player_values(player)
            participants.append(participant)
        return "GAME_PARTICIPANTS_LIST_RESPONSE", {
            "success": True,
            "game_id": game.ID,
            "participants": participants,
        }

    def _is_game_creator(self, session: ClientSession, game_id: str) -> bool:
        """Checks whether a session created a given game.

        A game is attributed to the session which created it and, when that
        session was authenticated, to its user, so that the user is still
        recognized as the creator from another session.

        Args:
            session (ClientSession): The originating session.
            game_id (str): The game ID concerned.

        Returns:
            bool: ``True`` if the session or its user created the game.
        """
        if self._game_creator_session.get(game_id) == session.session_id:
            return True
        creator = self._game_creator_user.get(game_id)
        return creator is not None and session.user is not None and session.user.username == creator

    async def _handle_game_join(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_JOIN`` request (join as player or observer).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        game = self._games.get(payload.get("game_id"))
        if game is None:
            return "GAME_JOIN_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        group_password = payload.get("group_password")
        for group in self._groups.values():
            if game.ID in group.games and not self._authorize_group(session, group, group_password):
                return "GAME_JOIN_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_GROUP_PASSWORD",
                    "message": "Invalid group password.",
                }
        role = payload.get("role")
        if role not in ("PLAYER", "OBSERVER"):
            return "GAME_JOIN_RESPONSE", {
                "success": False,
                "error_code": "INVALID_ACTION",
                "message": "Invalid role.",
            }
        if role == "PLAYER" and session.user is None and not self.unauthenticated_player_join_allowed:
            return "GAME_JOIN_RESPONSE", {
                "success": False,
                "error_code": "AUTHENTICATION_REQUIRED",
                "message": "An authenticated user is required to join as a player.",
            }
        if role == "OBSERVER" and session.user is None and not self.unauthenticated_observer_join_allowed:
            return "GAME_JOIN_RESPONSE", {
                "success": False,
                "error_code": "AUTHENTICATION_REQUIRED",
                "message": "An authenticated user is required to join as an observer.",
            }
        player = self._resolve_player(session, payload.get("player_id"))
        if player is None:
            return "GAME_JOIN_RESPONSE", {
                "success": False,
                "error_code": "PLAYER_NOT_FOUND",
                "message": "No player available for this session.",
            }
        roles = self._game_roles.setdefault(game.ID, {})
        if player.ID in roles:
            return "GAME_JOIN_RESPONSE", {
                "success": False,
                "error_code": "ALREADY_IN_GAME",
                "message": "Already in this game.",
            }
        # A player object takes part in a single game: a user taking part in
        # several games needs a distinct player for each participation.
        if any(player.ID in other_roles for other_roles in self._game_roles.values()):
            return "GAME_JOIN_RESPONSE", {
                "success": False,
                "error_code": "ALREADY_IN_GAME",
                "message": "Player already takes part in another game.",
            }
        password = payload.get("password")
        try:
            if role == "PLAYER":
                if game.game_state != GameState.PENDING:
                    return "GAME_JOIN_RESPONSE", {
                        "success": False,
                        "error_code": "GAME_ALREADY_STARTED",
                        "message": "Game already started.",
                    }
                game.join_game_as_player(player, password=password)
            else:
                game.join_game_as_observer(player, password=password)
        except PasswordError:
            return "GAME_JOIN_RESPONSE", {
                "success": False,
                "error_code": "INVALID_PASSWORD",
                "message": "Invalid game password.",
            }
        except GameIsFullError:
            return "GAME_JOIN_RESPONSE", {
                "success": False,
                "error_code": "GAME_FULL",
                "message": "Game is full.",
            }
        except OptionError as exc:
            return "GAME_JOIN_RESPONSE", self._option_error_payload(exc)
        roles[player.ID] = role
        session.joined_games.add(game.ID)
        await self._notify_game_update(game, ["players_count", "observers_count"])
        if role == "PLAYER":
            await self._notify_factory_update(game.ID)
        return "GAME_JOIN_RESPONSE", {"success": True, "message": "Joined game successfully"}

    async def _handle_game_leave(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_LEAVE`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        game = self._games.get(payload.get("game_id"))
        if game is None:
            return "GAME_LEAVE_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        player_id = payload.get("player_id")
        if not isinstance(player_id, str) or player_id not in session.players:
            return "GAME_LEAVE_RESPONSE", {
                "success": False,
                "error_code": "PLAYER_NOT_FOUND",
                "message": "Player not found in this session.",
            }
        roles = self._game_roles.get(game.ID, {})
        if player_id not in roles:
            return "GAME_LEAVE_RESPONSE", {
                "success": False,
                "error_code": "NOT_IN_GAME",
                "message": "Player is not in this game.",
            }
        left_role = roles[player_id]
        try:
            if left_role == "OBSERVER":
                game.remove_observer(player_id)
            else:
                game.remove_player(player_id)
        except PlayerNotFoundInGameError:
            pass
        roles.pop(player_id, None)
        if not any(pid in roles for pid in session.players):
            session.joined_games.discard(game.ID)
        await self._notify_game_update(game, ["players_count", "observers_count"])
        if left_role == "PLAYER":
            await self._notify_factory_update(game.ID)
        return "GAME_LEAVE_RESPONSE", {"success": True, "message": "Left game successfully"}

    async def _handle_game_control(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_CONTROL`` request (start, pause, resume, stop).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        game = self._games.get(payload.get("game_id"))
        if game is None:
            return "GAME_CONTROL_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        if not self._can_control_game(session, game.ID):
            return "GAME_CONTROL_RESPONSE", {
                "success": False,
                "error_code": "INSUFFICIENT_PERMISSIONS",
                "message": "Cannot control this game.",
            }
        action = payload.get("action")
        try:
            if action == "START":
                game.start()
            elif action == "PAUSE":
                game.pause()
            elif action == "RESUME":
                game.resume()
            elif action == "STOP":
                game.stop()
            else:
                return "GAME_CONTROL_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_ACTION",
                    "message": "Unknown action.",
                }
        except GameAlreadyStartedError:
            return "GAME_CONTROL_RESPONSE", {
                "success": False,
                "error_code": "GAME_ALREADY_STARTED",
                "message": "Game already started.",
            }
        except NotEnoughPlayersError as exc:
            return "GAME_CONTROL_RESPONSE", {
                "success": False,
                "error_code": "NOT_ENOUGH_PLAYERS",
                "message": str(exc),
            }
        except (GameNotStartedError, GameNotPausedError, GameIsFinishedError):
            return "GAME_CONTROL_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_STARTED",
                "message": "Game is not in the required state.",
            }
        if game.game_state != GameState.PENDING:
            # No new player can join the game any more.
            self._unsubscribe_factory(game.ID)
        await self._broadcast_game(
            game.ID,
            {
                "type": "GAME_STATE_CHANGED",
                "version": PROTOCOL_VERSION,
                "payload": {"game_id": game.ID, "new_status": game.game_state.name},
            },
        )
        await self._notify_game_update(game, ["state"])
        return "GAME_CONTROL_RESPONSE", {
            "success": True,
            "message": f"Action {action} executed successfully",
        }

    def _can_control_game(self, session: ClientSession, game_id: str) -> bool:
        """Checks whether a session may control a given game.

        Args:
            session (ClientSession): The originating session.
            game_id (str): The game ID concerned.

        Returns:
            bool: ``True`` if the session or its user created the game, or if
            the session has sufficient administrative rights.
        """
        if self._is_game_creator(session, game_id):
            return True
        if session.access_level >= AccessLevel.ADMIN:
            return True
        if session.access_level >= AccessLevel.GROUP_ADMIN and session.user is not None:
            managed = set(session.user.groups_id)
            return any(gid in managed for gid in self._groups_of_game(game_id))
        return False

    def _can_delete_finished_game(self, session: ClientSession, game_id: str) -> bool:
        """Checks whether a session may delete a finished game.

        Deletion must first be enabled by the
        ``finished_game_deletion_allowed`` setting. The authority setting then
        designates the actors: the server administrator alone by default, the
        administrators of the group holding the game as well, and finally the
        creator of the game. A group administrator only administers the groups
        assigned to its user; a creator is recognized from its session or its
        account, including at the ``BASE`` level.

        Args:
            session (ClientSession): The originating session.
            game_id (str): The game ID concerned.

        Returns:
            bool: ``True`` when the session is allowed to delete the game.
        """
        if not self.finished_game_deletion_allowed:
            return False
        if session.access_level >= AccessLevel.ADMIN:
            return True
        authority = self.finished_game_deletion_authority
        if (
            authority >= FINISHED_GAME_DELETION_GROUP_ADMIN
            and session.access_level >= AccessLevel.GROUP_ADMIN
            and session.user is not None
        ):
            managed = set(session.user.groups_id)
            if any(gid in managed for gid in self._groups_of_game(game_id)):
                return True
        return (
            authority >= FINISHED_GAME_DELETION_CREATOR
            and self._is_game_creator(session, game_id)
        )

    def _can_delete_pending_game(self, session: ClientSession, game_id: str) -> bool:
        """Checks whether a session may delete a game that has not started.

        This is the exact counterpart of :meth:`_can_delete_finished_game`,
        based on the ``pending_game_deletion_allowed`` and
        ``pending_game_deletion_authority`` settings.

        Args:
            session (ClientSession): The originating session.
            game_id (str): The game ID concerned.

        Returns:
            bool: ``True`` when the session is allowed to delete the game.
        """
        if not self.pending_game_deletion_allowed:
            return False
        if session.access_level >= AccessLevel.ADMIN:
            return True
        authority = self.pending_game_deletion_authority
        if (
            authority >= PENDING_GAME_DELETION_GROUP_ADMIN
            and session.access_level >= AccessLevel.GROUP_ADMIN
            and session.user is not None
        ):
            managed = set(session.user.groups_id)
            if any(gid in managed for gid in self._groups_of_game(game_id)):
                return True
        return (
            authority >= PENDING_GAME_DELETION_CREATOR
            and self._is_game_creator(session, game_id)
        )

    async def _finalize_game_deletion(
        self, session: ClientSession, game: Game, response_type: str, audit_action: str
    ) -> tuple[str, dict[str, Any]]:
        """Removes an already authorized game and notifies the clients.

        Shared by the deletion of finished and of not-yet-started games so
        that both operations behave identically beyond their eligibility
        checks.

        Args:
            session (ClientSession): The originating session.
            game (Game): The game to remove.
            response_type (str): The response type of the calling request.
            audit_action (str): The action name recorded in the audit log.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        group_ids = self._groups_of_game(game.ID)
        for group_id in group_ids:
            self._groups[group_id].remove_game(game.ID)
        self._games.pop(game.ID, None)
        self._game_roles.pop(game.ID, None)
        self._game_creator_session.pop(game.ID, None)
        self._game_creator_user.pop(game.ID, None)
        self._unsubscribe_factory(game.ID)
        for client in self._sessions.values():
            client.joined_games.discard(game.ID)

        for group_id in group_ids:
            await self._notify_game_creation_factory_update(group_id)
            await self._broadcast_group(
                group_id,
                {
                    "type": "GROUP_GAME_REMOVED",
                    "version": PROTOCOL_VERSION,
                    "payload": {
                        "group_id": group_id,
                        "game_id": game.ID,
                        "game_name": game.name,
                    },
                },
            )
        await self._broadcast(
            set(self._sessions),
            {
                "type": "GAME_DELETED",
                "version": PROTOCOL_VERSION,
                "payload": {"game_id": game.ID, "game_name": game.name},
            },
        )
        self._audit(audit_action, session, game.ID)
        return response_type, {
            "success": True,
            "message": "Game deleted successfully",
        }

    async def _handle_game_delete(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_DELETE`` request (deletion of a finished game).

        Only a finished game can be deleted, and only when the server allows
        it and the session belongs to an authorized actor.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        game = self._games.get(payload.get("game_id"))
        if game is None:
            return "GAME_DELETE_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        if game.game_state is not GameState.FINISHED:
            return "GAME_DELETE_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FINISHED",
                "message": "Only finished games can be deleted.",
            }
        if not self._can_delete_finished_game(session, game.ID):
            return "GAME_DELETE_RESPONSE", {
                "success": False,
                "error_code": "INSUFFICIENT_PERMISSIONS",
                "message": "Cannot delete this finished game.",
            }
        return await self._finalize_game_deletion(
            session, game, "GAME_DELETE_RESPONSE", "GAME_DELETE"
        )

    async def _handle_game_delete_pending(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_DELETE_PENDING`` request.

        Only a game that has not started yet (``PENDING`` state) can be
        deleted, and only when the server allows it and the session belongs
        to an authorized actor. The removal itself is identical to the
        deletion of a finished game.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        game = self._games.get(payload.get("game_id"))
        if game is None:
            return "GAME_DELETE_PENDING_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        if game.game_state is not GameState.PENDING:
            return "GAME_DELETE_PENDING_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_PENDING",
                "message": "Only games that have not started can be deleted.",
            }
        if not self._can_delete_pending_game(session, game.ID):
            return "GAME_DELETE_PENDING_RESPONSE", {
                "success": False,
                "error_code": "INSUFFICIENT_PERMISSIONS",
                "message": "Cannot delete this pending game.",
            }
        return await self._finalize_game_deletion(
            session, game, "GAME_DELETE_PENDING_RESPONSE", "GAME_DELETE_PENDING"
        )

    async def _handle_game_player_order(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_PLAYER_ORDER`` request (reverse or set rank).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        game = self._games.get(payload.get("game_id"))
        if game is None:
            return "GAME_PLAYER_ORDER_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        if not self._can_control_game(session, game.ID):
            return "GAME_PLAYER_ORDER_RESPONSE", {
                "success": False,
                "error_code": "INSUFFICIENT_PERMISSIONS",
                "message": "Cannot modify player order.",
            }
        action = payload.get("action")
        try:
            if action == "REVERSE":
                game.reverse_order()
            elif action == "SET_RANK":
                game.set_player_rank(payload.get("target_player_id"), payload.get("rank"))
            else:
                return "GAME_PLAYER_ORDER_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_ACTION",
                    "message": "Unknown action.",
                }
        except GameNotTurnBasedError:
            return "GAME_PLAYER_ORDER_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_TURN_BASED",
                "message": "Game is not turn-based.",
            }
        except GameIsFinishedError:
            return "GAME_PLAYER_ORDER_RESPONSE", {
                "success": False,
                "error_code": "GAME_FINISHED",
                "message": "Game is finished.",
            }
        except PlayerNotFoundInGameError:
            return "GAME_PLAYER_ORDER_RESPONSE", {
                "success": False,
                "error_code": "PLAYER_NOT_FOUND",
                "message": "Target player not found in this game.",
            }
        except (IndexError, TypeError):
            return "GAME_PLAYER_ORDER_RESPONSE", {
                "success": False,
                "error_code": "INVALID_RANK",
                "message": "Invalid rank.",
            }
        return "GAME_PLAYER_ORDER_RESPONSE", {
            "success": True,
            "message": "Player order updated successfully",
        }

    async def _handle_game_action(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_ACTION`` request and broadcasts the resulting event.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        game = self._games.get(payload.get("game_id"))
        if game is None:
            return "GAME_ACTION_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        player_id = payload.get("player_id")
        roles = self._game_roles.get(game.ID, {})
        if not isinstance(player_id, str) or player_id not in roles:
            return "GAME_ACTION_RESPONSE", {
                "success": False,
                "error_code": "PLAYER_NOT_FOUND",
                "message": "Player is not in this game.",
            }
        if game.game_state == GameState.PAUSING:
            return "GAME_ACTION_RESPONSE", {
                "success": False,
                "error_code": "GAME_PAUSED",
                "message": "Game is paused.",
            }
        if (
            game.turn_based
            and roles.get(player_id) == "PLAYER"
            and game.current_player is not None
            and game.current_player != player_id
        ):
            return "GAME_ACTION_RESPONSE", {
                "success": False,
                "error_code": "NOT_YOUR_TURN",
                "message": "It is not your turn.",
            }
        await self._broadcast_game(
            game.ID,
            {
                "type": "GAME_EVENT",
                "version": PROTOCOL_VERSION,
                "payload": {
                    "game_id": game.ID,
                    "player_id": player_id,
                    "action_type": payload.get("action_type"),
                    "data": payload.get("data"),
                },
            },
        )
        return "GAME_ACTION_RESPONSE", {"success": True, "message": "Action accepted"}

    async def _handle_game_state_set(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_STATE_SET`` request (update custom state).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        game = self._games.get(payload.get("game_id"))
        if game is None:
            return "GAME_STATE_SET_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        state = payload.get("state")
        if not isinstance(state, dict):
            return "GAME_STATE_SET_RESPONSE", {
                "success": False,
                "error_code": "INVALID_ACTION",
                "message": "Invalid state.",
            }
        self._game_custom_state.setdefault(game.ID, {}).update(state)
        await self._broadcast_game(
            game.ID,
            {
                "type": "GAME_STATE_CHANGED",
                "version": PROTOCOL_VERSION,
                "payload": {
                    "game_id": game.ID,
                    "custom_state": self._game_custom_state[game.ID],
                },
            },
        )
        return "GAME_STATE_SET_RESPONSE", {"success": True, "message": "State updated"}

    def _handle_game_state_get(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_STATE_GET`` request (retrieve full state).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        game = self._games.get(payload.get("game_id"))
        if game is None:
            return "GAME_STATE_GET_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        return "GAME_STATE_GET_RESPONSE", {
            "success": True,
            "state": {
                "status": game.game_state.name,
                "custom": self._game_custom_state.get(game.ID, {}),
                "current_player_id": game.current_player,
            },
        }

    async def _handle_game_next_turn(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_NEXT_TURN`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        game = self._games.get(payload.get("game_id"))
        if game is None:
            return "GAME_NEXT_TURN_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        if not game.turn_based:
            return "GAME_NEXT_TURN_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_TURN_BASED",
                "message": "Game is not turn-based.",
            }
        player_id = payload.get("player_id")
        if game.current_player is not None and game.current_player != player_id:
            return "GAME_NEXT_TURN_RESPONSE", {
                "success": False,
                "error_code": "NOT_YOUR_TURN",
                "message": "It is not your turn.",
            }
        try:
            game.next_turn()
        except (GameNotStartedError, GameIsFinishedError, GameNotTurnBasedError):
            return "GAME_NEXT_TURN_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_TURN_BASED",
                "message": "Cannot advance the turn.",
            }
        current_id = game.current_player
        await self._broadcast_game(
            game.ID,
            {
                "type": "GAME_TURN_CHANGED",
                "version": PROTOCOL_VERSION,
                "payload": {"game_id": game.ID, "current_player_id": current_id},
            },
        )
        return "GAME_NEXT_TURN_RESPONSE", {
            "success": True,
            "current_player_id": current_id,
            "message": "Turn advanced to next player",
        }

    async def _handle_game_kick(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_KICK`` request (force removal of a participant).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        game = self._games.get(payload.get("game_id"))
        if game is None:
            return "GAME_KICK_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        if not self._can_control_game(session, game.ID):
            return "GAME_KICK_RESPONSE", {
                "success": False,
                "error_code": "INSUFFICIENT_PERMISSIONS",
                "message": "Cannot kick from this game.",
            }
        target_id = payload.get("target_id")
        roles = self._game_roles.get(game.ID, {})
        if not isinstance(target_id, str) or target_id not in self._players:
            return "GAME_KICK_RESPONSE", {
                "success": False,
                "error_code": "PLAYER_NOT_FOUND",
                "message": "Target not found.",
            }
        if target_id not in roles:
            return "GAME_KICK_RESPONSE", {
                "success": False,
                "error_code": "NOT_IN_GAME",
                "message": "Target is not in this game.",
            }
        kicked_role = roles[target_id]
        try:
            if kicked_role == "OBSERVER":
                game.remove_observer(target_id)
            else:
                game.remove_player(target_id)
        except PlayerNotFoundInGameError:
            pass
        roles.pop(target_id, None)
        await self._notify_game_update(game, ["players_count", "observers_count"])
        if kicked_role == "PLAYER":
            await self._notify_factory_update(game.ID)
        return "GAME_KICK_RESPONSE", {
            "success": True,
            "game_id": game.ID,
            "target_id": target_id,
            "message": "Player kicked successfully",
        }

    # ------------------------------------------------------------------ #
    # Player factory handlers
    # ------------------------------------------------------------------ #
    @staticmethod
    def _option_error_payload(exc: OptionError) -> dict[str, Any]:
        """Translates an option value error into a protocol error payload.

        Args:
            exc (OptionError): The exception raised by the library.

        Returns:
            Dict[str, Any]: The error payload, with its ``details`` field.
        """
        if isinstance(exc, InvalidOptionValueError):
            code = "INVALID_OPTION_VALUE"
            details = {"option_id": exc.option_id, "value": exc.value, "reason": exc.reason}
        elif isinstance(exc, OptionValueAlreadyGivenError):
            code = "OPTION_VALUE_ALREADY_GIVEN"
            details = {"option_id": exc.option_id, "value": exc.value}
        elif isinstance(exc, LackingOptionError):
            code = "LACKING_OPTION"
            details = {"option_id": exc.option_id, "reason": exc.reason}
        else:  # pragma: no cover - defensive
            return {"success": False, "error_code": "INVALID_DATA", "message": str(exc)}
        return {"success": False, "error_code": code, "details": details, "message": str(exc)}

    def _factory_context(self, session: ClientSession) -> dict[str, str]:
        """Builds the runtime constants context of a session.

        The context is always built by the server, never accepted from the
        client.

        Args:
            session (ClientSession): The session concerned.

        Returns:
            Dict[str, str]: The ``USERNAME`` (if authenticated),
            ``CLIENTADDRESS``, ``SERVERNAME`` and ``SERVERADDRESS`` values.
        """
        context: dict[str, str] = {"SERVERNAME": self.name}
        if session.user is not None:
            context["USERNAME"] = session.user.username
        peer = session.peername
        if isinstance(peer, (tuple, list)) and peer:
            context["CLIENTADDRESS"] = str(peer[0])
        sockname = None
        with suppress(Exception):  # pragma: no cover - defensive
            sockname = session.writer.get_extra_info("sockname")
        if isinstance(sockname, (tuple, list)) and sockname:
            context["SERVERADDRESS"] = str(sockname[0])
        return context

    def _check_game_access(
        self,
        session: ClientSession,
        game: Game,
        payload: dict[str, Any],
        response_type: str,
    ) -> tuple[str, dict[str, Any]] | None:
        """Checks the group password giving access to a game.

        Args:
            session (ClientSession): The originating session.
            game (Game): The game concerned.
            payload (Dict[str, Any]): The request payload.
            response_type (str): The type of the response to build on failure.

        Returns:
            Tuple[str, Dict[str, Any]] | None: The error response, or ``None``
            if access is granted.
        """
        group_password = payload.get("group_password")
        for group in self._groups.values():
            if game.ID in group.games and not self._authorize_group(session, group, group_password):
                return response_type, {
                    "success": False,
                    "error_code": "INVALID_GROUP_PASSWORD",
                    "message": "Invalid group password.",
                }
        return None

    def _handle_game_factory_get(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_FACTORY_GET`` request (player factory of a game).

        A successful request subscribes the session to the
        ``GAME_FACTORY_UPDATED`` notifications of the game while it is pending.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        response_type = "GAME_FACTORY_GET_RESPONSE"
        game_id = payload.get("game_id")
        game = self._games.get(game_id) if isinstance(game_id, str) else None
        if game is None:
            return response_type, {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        denied = self._check_game_access(session, game, payload, response_type)
        if denied is not None:
            return denied
        if not _check_password(payload.get("password"), game.hash):
            return response_type, {
                "success": False,
                "error_code": "INVALID_PASSWORD",
                "message": "Invalid game password.",
            }
        factory = game.player_factory
        if factory is None:
            return response_type, {
                "success": False,
                "error_code": "NO_PLAYER_FACTORY",
                "message": "The game has no player factory.",
            }
        context = self._factory_context(session)
        options = []
        for option_id, _ in factory.options:
            described = factory.get_option(option_id, context)
            option = described["entry"].to_dict()
            option["exclusions"] = described["exclusions"]
            option["proposed_value"] = described["proposed_value"]
            options.append(option)
        if game.game_state == GameState.PENDING:
            session.factory_game_id = game.ID
        return response_type, {
            "success": True,
            "game_id": game.ID,
            "factory_id": factory.ID,
            "options": options,
            "message": "Player factory retrieved successfully",
        }

    async def _handle_game_factory_join(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GAME_FACTORY_JOIN`` request.

        Creates a player from the player factory of a game and makes it join
        the game as a player, in a single operation.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        response_type = "GAME_FACTORY_JOIN_RESPONSE"
        game_id = payload.get("game_id")
        game = self._games.get(game_id) if isinstance(game_id, str) else None
        if game is None:
            return response_type, {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        denied = self._check_game_access(session, game, payload, response_type)
        if denied is not None:
            return denied
        values = payload.get("values")
        if values is None:
            values = {}
        if not isinstance(values, dict):
            return response_type, {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "values must be an object.",
            }
        if game.player_factory is None:
            return response_type, {
                "success": False,
                "error_code": "NO_PLAYER_FACTORY",
                "message": "The game has no player factory.",
            }
        if game.game_state != GameState.PENDING:
            return response_type, {
                "success": False,
                "error_code": "GAME_ALREADY_STARTED",
                "message": "Game already started.",
            }
        try:
            player = game.create_and_join_player(
                values,
                password=payload.get("password"),
                context=self._factory_context(session),
            )
        except PlayerFactoryNotDefinedError:
            return response_type, {
                "success": False,
                "error_code": "NO_PLAYER_FACTORY",
                "message": "The game has no player factory.",
            }
        except PasswordError:
            return response_type, {
                "success": False,
                "error_code": "INVALID_PASSWORD",
                "message": "Invalid game password.",
            }
        except GameIsFullError:
            return response_type, {
                "success": False,
                "error_code": "GAME_FULL",
                "message": "Game is full.",
            }
        except OptionError as exc:
            return response_type, self._option_error_payload(exc)

        # The player is attached to the session as with PLAYER_CREATE.
        self._players[player.ID] = player
        session.players[player.ID] = player
        if session.user is not None:
            session.user.players_id.append(player.ID)
        is_default = payload.get("is_default")
        if is_default or session.resolve_default_player_id() is None:
            session.set_default_player(player.ID)
        self._game_roles.setdefault(game.ID, {})[player.ID] = "PLAYER"
        session.joined_games.add(game.ID)
        if session.factory_game_id == game.ID:
            session.factory_game_id = None
        await self._notify_game_update(game, ["players_count"])
        await self._notify_factory_update(game.ID)
        return response_type, {
            "success": True,
            "player_id": player.ID,
            "name": player.name,
            "static_attributes": dict(player.static_state),
            "dynamic_attributes": dict(player.dynamic_state),
            "message": "Player created and joined game successfully",
        }

    # ------------------------------------------------------------------ #
    # Factory template handlers
    # ------------------------------------------------------------------ #
    def _template_registry(self, factory_type: Any) -> dict[str, Any]:
        """Returns the template registry for a protocol factory type.

        Unknown values are treated as ``player_factory`` so that the caller can
        report the error itself.
        """
        if factory_type == "game_factory":
            return self._game_factory_templates
        return self._factory_templates

    @staticmethod
    def _requested_factory_type(payload: dict[str, Any]) -> str | None:
        """Reads and validates the optional ``factory_type`` field."""
        value = payload.get("factory_type", "player_factory")
        if value in ("player_factory", "game_factory"):
            return value
        return None

    @staticmethod
    def _build_template(
        name: str,
        options: list[Any],
        template_id: str | None = None,
        keep_identity: bool = False,
        factory_type: str = "player_factory",
    ) -> tuple[PlayerFactoryTemplate | None, dict[str, Any] | None]:
        """Builds a template from option definitions sent by a client.

        Unless ``keep_identity`` is set, the IDs and keys provided are ignored:
        the options receive new IDs, and their frozen key is their name.

        Args:
            name (str): The name of the template.
            options (List[Any]): The option definitions, in order.
            template_id (str | None): The ID to give to the template.
            keep_identity (bool): Whether to keep the IDs and keys provided.

        Returns:
            Tuple: The built template and ``None``, or ``None`` and the error
            payload.
        """
        template = (
            GameFactoryTemplate(name)
            if factory_type == "game_factory"
            else PlayerFactoryTemplate(name)
        )
        for index, definition in enumerate(options):
            if not isinstance(definition, dict):
                return None, {
                    "success": False,
                    "error_code": "INVALID_OPTION",
                    "details": {"option_index": index, "reason": "Option must be an object."},
                    "message": f"Invalid option at index {index}.",
                }
            data = dict(definition)
            if not keep_identity:
                data.pop("option_id", None)
                data.pop("key", None)
            try:
                entry = OptionEntry.from_dict(
                    data, is_game=factory_type == "game_factory"
                )
            except (TypeError, ValueError) as exc:
                return None, {
                    "success": False,
                    "error_code": "INVALID_OPTION",
                    "details": {"option_index": index, "reason": str(exc)},
                    "message": f"Invalid option at index {index}: {exc}",
                }
            try:
                template._add_entry(entry)
            except OptionAlreadyExistsError as exc:
                return None, {
                    "success": False,
                    "error_code": "OPTION_ALREADY_EXISTS",
                    "details": {"option_index": index, "reason": str(exc)},
                    "message": f"Option at index {index} already exists.",
                }
        # The ID is only given, and registered, once every option is accepted,
        # so that a refused update never hides the template it should replace.
        if template_id is not None:
            template._restore_id(template_id)
        return template, None

    def _handle_factory_template_list(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``FACTORY_TEMPLATE_LIST`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        factory_type = self._requested_factory_type(payload)
        if factory_type is None:
            return "FACTORY_TEMPLATE_LIST_RESPONSE", {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "Unknown factory type.",
            }
        templates = [
            {
                "template_id": template.ID,
                "factory_type": factory_type,
                "name": template.name,
                "options_count": len(template.options),
            }
            for template in self._template_registry(factory_type).values()
        ]
        return "FACTORY_TEMPLATE_LIST_RESPONSE", {
            "success": True,
            "templates": templates,
            "message": "Factory templates retrieved successfully",
        }

    def _handle_factory_template_get(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``FACTORY_TEMPLATE_GET`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        factory_type = self._requested_factory_type(payload)
        if factory_type is None:
            return "FACTORY_TEMPLATE_GET_RESPONSE", {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "Unknown factory type.",
            }
        template_id = payload.get("template_id")
        template = (
            self._template_registry(factory_type).get(template_id)
            if isinstance(template_id, str)
            else None
        )
        if template is None:
            return "FACTORY_TEMPLATE_GET_RESPONSE", {
                "success": False,
                "error_code": "FACTORY_TEMPLATE_NOT_FOUND",
                "message": "Factory template not found.",
            }
        response = {"success": True, "factory_type": factory_type}
        response.update(template.to_dict())
        response["message"] = "Factory template retrieved successfully"
        return "FACTORY_TEMPLATE_GET_RESPONSE", response

    def _handle_factory_template_create(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``FACTORY_TEMPLATE_CREATE`` request (administrator).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        response_type = "FACTORY_TEMPLATE_CREATE_RESPONSE"
        name = payload.get("name")
        options = payload.get("options")
        if not isinstance(name, str) or not name or not isinstance(options, list):
            return response_type, {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "A template name and a list of options are required.",
            }
        factory_type = self._requested_factory_type(payload)
        if factory_type is None:
            return response_type, {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "Unknown factory type.",
            }
        template, error = self._build_template(name, options, factory_type=factory_type)
        if template is None:
            return response_type, error  # type: ignore[return-value]
        self._template_registry(factory_type)[template.ID] = template
        self._audit("FACTORY_TEMPLATE_CREATE", session, template.ID)
        return response_type, {
            "success": True,
            "template_id": template.ID,
            "option_ids": [option_id for option_id, _ in template.options],
            "message": "Factory template created successfully",
        }

    def _handle_factory_template_update(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``FACTORY_TEMPLATE_UPDATE`` request (administrator).

        The update is atomic: a new template is built, then replaces the
        existing one in the registry.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        response_type = "FACTORY_TEMPLATE_UPDATE_RESPONSE"
        factory_type = self._requested_factory_type(payload)
        if factory_type is None:
            return response_type, {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "Unknown factory type.",
            }
        registry = self._template_registry(factory_type)
        template_id = payload.get("template_id")
        current = registry.get(template_id) if isinstance(template_id, str) else None
        if current is None:
            return response_type, {
                "success": False,
                "error_code": "FACTORY_TEMPLATE_NOT_FOUND",
                "message": "Factory template not found.",
            }
        name = payload.get("name")
        options = payload.get("options")
        if name is None and options is None:
            return response_type, {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "A new name or a new list of options is required.",
            }
        if (name is not None and (not isinstance(name, str) or not name)) or (
            options is not None and not isinstance(options, list)
        ):
            return response_type, {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "Invalid template name or options.",
            }
        keep_identity = options is None
        if options is None:
            options = current.to_dict()["options"]
        template, error = self._build_template(
            name if name is not None else current.name,
            options,
            template_id=current.ID,
            keep_identity=keep_identity,
            factory_type=factory_type,
        )
        if template is None:
            return response_type, error  # type: ignore[return-value]
        registry[template.ID] = template
        self._audit("FACTORY_TEMPLATE_UPDATE", session, template.ID)
        return response_type, {
            "success": True,
            "template_id": template.ID,
            "option_ids": [option_id for option_id, _ in template.options],
            "message": "Factory template updated successfully",
        }

    def _handle_factory_template_delete(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``FACTORY_TEMPLATE_DELETE`` request (administrator).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        factory_type = self._requested_factory_type(payload)
        if factory_type is None:
            return "FACTORY_TEMPLATE_DELETE_RESPONSE", {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "Unknown factory type.",
            }
        registry = self._template_registry(factory_type)
        template_id = payload.get("template_id")
        if not isinstance(template_id, str) or template_id not in registry:
            return "FACTORY_TEMPLATE_DELETE_RESPONSE", {
                "success": False,
                "error_code": "FACTORY_TEMPLATE_NOT_FOUND",
                "message": "Factory template not found.",
            }
        registry.pop(template_id)
        self._audit("FACTORY_TEMPLATE_DELETE", session, template_id)
        return "FACTORY_TEMPLATE_DELETE_RESPONSE", {
            "success": True,
            "message": "Factory template deleted successfully",
        }

    # ------------------------------------------------------------------ #
    # Group handlers
    # ------------------------------------------------------------------ #
    def _handle_group_create(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GROUP_CREATE`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        name = payload.get("name")
        if not isinstance(name, str) or not name:
            return "GROUP_CREATE_RESPONSE", {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "A group name is required.",
            }
        attributes = payload.get("attributes")
        password = payload.get("password")
        if password is not None and (not isinstance(password, str) or not password):
            return "GROUP_CREATE_RESPONSE", {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "Password must be a non-empty string.",
            }
        group_attributes = dict(attributes) if isinstance(attributes, dict) else {}
        group_attributes.pop("password", None)
        group = GameGroup(
            name=name,
            password=password,
            **group_attributes,
        )
        template_id = payload.get("game_factory_template_id")
        if template_id is not None:
            template = (
                self._game_factory_templates.get(template_id)
                if isinstance(template_id, str)
                else None
            )
            if template is None:
                return "GROUP_CREATE_RESPONSE", {
                    "success": False,
                    "error_code": "FACTORY_TEMPLATE_NOT_FOUND",
                    "message": "Game factory template not found.",
                }
            group.create_game_factory(template)
        self._groups[group.ID] = group
        self._audit("GROUP_CREATE", session, group.ID)
        return "GROUP_CREATE_RESPONSE", {
            "success": True,
            "group_id": group.ID,
            "message": "Group created successfully",
        }

    def _handle_group_list(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GROUP_LIST`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        groups = [
            {
                "group_id": group.ID,
                "name": group.name,
                "games_count": len(group.games),
                "requires_password": group.password_required,
                "has_game_factory": group.game_factory is not None,
                "game_factory_template_id": (
                    group.game_factory.template_id if group.game_factory is not None else None
                ),
            }
            for group in self._groups.values()
        ]
        return "GROUP_LIST_RESPONSE", {"success": True, "groups": groups}

    def _handle_group_subscribe(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GROUP_SUBSCRIBE`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        group_id = payload.get("group_id")
        if group_id not in self._groups:
            return "GROUP_SUBSCRIBE_RESPONSE", {
                "success": False,
                "error_code": "GROUP_NOT_FOUND",
                "message": "Group not found.",
            }
        group = self._groups[group_id]
        if not self._authorize_group(session, group, payload.get("password")):
            return "GROUP_SUBSCRIBE_RESPONSE", {
                "success": False,
                "error_code": "INVALID_GROUP_PASSWORD",
                "message": "Invalid group password.",
            }
        if group_id in session.subscribed_groups:
            return "GROUP_SUBSCRIBE_RESPONSE", {
                "success": False,
                "error_code": "ALREADY_SUBSCRIBED",
                "message": "Already subscribed to this group.",
            }
        session.subscribed_groups.add(group_id)
        return "GROUP_SUBSCRIBE_RESPONSE", {
            "success": True,
            "group_id": group_id,
            "message": "Subscribed to group successfully",
        }

    def _handle_group_unsubscribe(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GROUP_UNSUBSCRIBE`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        group_id = payload.get("group_id")
        if group_id not in self._groups:
            return "GROUP_UNSUBSCRIBE_RESPONSE", {
                "success": False,
                "error_code": "GROUP_NOT_FOUND",
                "message": "Group not found.",
            }
        if group_id not in session.subscribed_groups:
            return "GROUP_UNSUBSCRIBE_RESPONSE", {
                "success": False,
                "error_code": "NOT_SUBSCRIBED",
                "message": "Not subscribed to this group.",
            }
        session.subscribed_groups.discard(group_id)
        return "GROUP_UNSUBSCRIBE_RESPONSE", {
            "success": True,
            "group_id": group_id,
            "message": "Unsubscribed from group successfully",
        }

    def _authorize_group(
        self, session: ClientSession, group: GameGroup, password: Any
    ) -> bool:
        """Validates group access and remembers successful session authorization."""
        if not group.password_required:
            session.authorized_groups.add(group.ID)
            return True
        if group.ID in session.authorized_groups:
            return True
        if group.check_password(password):
            session.authorized_groups.add(group.ID)
            return True
        return False

    def _can_admin_group(self, session: ClientSession, group_id: str) -> bool:
        """Checks whether a session can administer a given group.

        Args:
            session (ClientSession): The originating session.
            group_id (str): The group ID concerned.

        Returns:
            bool: ``True`` if the session is a server admin or a group admin of
            this group.
        """
        if session.access_level >= AccessLevel.ADMIN:
            return True
        if session.access_level >= AccessLevel.GROUP_ADMIN and session.user is not None:
            return group_id in session.user.groups_id
        return False

    async def _handle_group_add_game(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GROUP_ADD_GAME`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        group = self._groups.get(payload.get("group_id"))
        if group is None:
            return "GROUP_ADD_GAME_RESPONSE", {
                "success": False,
                "error_code": "GROUP_NOT_FOUND",
                "message": "Group not found.",
            }
        game = self._games.get(payload.get("game_id"))
        if game is None:
            return "GROUP_ADD_GAME_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND",
                "message": "Game not found.",
            }
        is_creator = self._game_creator_session.get(game.ID) == session.session_id
        if not is_creator and not self._can_admin_group(session, group.ID):
            return "GROUP_ADD_GAME_RESPONSE", {
                "success": False,
                "error_code": "INSUFFICIENT_PERMISSIONS",
                "message": "Only the game creator or a group administrator can add this game.",
            }
        if not self._authorize_group(session, group, payload.get("group_password")):
            return "GROUP_ADD_GAME_RESPONSE", {
                "success": False,
                "error_code": "INVALID_GROUP_PASSWORD",
                "message": "Invalid group password.",
            }
        try:
            with group._lock:
                group._add_game_unlocked(game)
        except OptionError as exc:
            return "GROUP_ADD_GAME_RESPONSE", self._option_error_payload(exc)
        await self._broadcast_group(
            group.ID,
            {
                "type": "GROUP_GAME_ADDED",
                "version": PROTOCOL_VERSION,
                "payload": {"group_id": group.ID, "game": self._game_summary(game)},
            },
        )
        await self._notify_game_creation_factory_update(group.ID)
        return "GROUP_ADD_GAME_RESPONSE", {
            "success": True,
            "message": "Game added to group successfully",
        }

    async def _handle_group_remove_game(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GROUP_REMOVE_GAME`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        group = self._groups.get(payload.get("group_id"))
        if group is None:
            return "GROUP_REMOVE_GAME_RESPONSE", {
                "success": False,
                "error_code": "GROUP_NOT_FOUND",
                "message": "Group not found.",
            }
        if not self._can_admin_group(session, group.ID):
            return "GROUP_REMOVE_GAME_RESPONSE", {
                "success": False,
                "error_code": "INSUFFICIENT_PERMISSIONS",
                "message": "Cannot modify this group.",
            }
        game_id = payload.get("game_id")
        game = self._games.get(game_id)
        game_name = game.name if game is not None else None
        try:
            group.remove_game(game_id)
        except GameNotFoundInGroupError:
            return "GROUP_REMOVE_GAME_RESPONSE", {
                "success": False,
                "error_code": "GAME_NOT_FOUND_IN_GROUP",
                "message": "Game not found in this group.",
            }
        await self._notify_game_creation_factory_update(group.ID)
        await self._broadcast_group(
            group.ID,
            {
                "type": "GROUP_GAME_REMOVED",
                "version": PROTOCOL_VERSION,
                "payload": {
                    "group_id": group.ID,
                    "game_id": game_id,
                    "game_name": game_name,
                },
            },
        )
        return "GROUP_REMOVE_GAME_RESPONSE", {
            "success": True,
            "message": "Game removed from group successfully",
        }


    def _handle_group_factory_get(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GROUP_FACTORY_GET`` request.

        A successful request subscribes the session to the
        ``GAME_CREATION_FACTORY_UPDATED`` notifications of the group.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        group = self._groups.get(payload.get("group_id"))
        if group is None:
            return "GROUP_FACTORY_GET_RESPONSE", {
                "success": False,
                "error_code": "GROUP_NOT_FOUND",
                "message": "Group not found.",
            }
        if not self._authorize_group(session, group, payload.get("group_password")):
            return "GROUP_FACTORY_GET_RESPONSE", {
                "success": False,
                "error_code": "INVALID_GROUP_PASSWORD",
                "message": "Invalid group password.",
            }
        factory = group.game_factory
        if factory is None:
            return "GROUP_FACTORY_GET_RESPONSE", {
                "success": False,
                "error_code": "NO_GAME_FACTORY",
                "message": "The group has no game factory.",
            }
        context = self._factory_context(session)
        options = []
        for option_id, _ in factory.options:
            info = factory.get_option(option_id, context)
            definition = info["entry"].to_dict()
            definition["exclusions"] = info["exclusions"]
            definition["proposed_value"] = info["proposed_value"]
            options.append(definition)
        session.factory_group_id = group.ID
        return "GROUP_FACTORY_GET_RESPONSE", {
            "success": True,
            "group_id": group.ID,
            "factory_id": factory.ID,
            "template_id": factory.template_id,
            "options": options,
            "message": "Game factory retrieved successfully",
        }

    async def _handle_group_factory_set(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GROUP_FACTORY_SET`` request (group administrator).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        group = self._groups.get(payload.get("group_id"))
        if group is None:
            return "GROUP_FACTORY_SET_RESPONSE", {
                "success": False,
                "error_code": "GROUP_NOT_FOUND",
                "message": "Group not found.",
            }
        if not self._can_admin_group(session, group.ID):
            return "GROUP_FACTORY_SET_RESPONSE", {
                "success": False,
                "error_code": "INSUFFICIENT_PERMISSIONS",
                "message": "Cannot modify this group.",
            }
        if not self._authorize_group(session, group, payload.get("group_password")):
            return "GROUP_FACTORY_SET_RESPONSE", {
                "success": False,
                "error_code": "INVALID_GROUP_PASSWORD",
                "message": "Invalid group password.",
            }
        if "template_id" not in payload:
            return "GROUP_FACTORY_SET_RESPONSE", {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "template_id is required.",
            }
        template_id = payload["template_id"]
        template = None
        if template_id is not None:
            if not isinstance(template_id, str):
                return "GROUP_FACTORY_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "template_id must be a string or null.",
                }
            template = self._game_factory_templates.get(template_id)
            if template is None:
                return "GROUP_FACTORY_SET_RESPONSE", {
                    "success": False,
                    "error_code": "FACTORY_TEMPLATE_NOT_FOUND",
                    "message": "Game factory template not found.",
                }
        try:
            group.create_game_factory(template)
        except GroupHasGamesError:
            return "GROUP_FACTORY_SET_RESPONSE", {
                "success": False,
                "error_code": "GROUP_HAS_GAMES",
                "message": "The group already has games; its factory cannot be changed.",
            }
        if template is None:
            self._unsubscribe_game_creation_factory(group.ID)
        await self._notify_game_creation_factory_update(group.ID)
        self._audit("GROUP_FACTORY_SET", session, group.ID)
        return "GROUP_FACTORY_SET_RESPONSE", {
            "success": True,
            "group_id": group.ID,
            "has_game_factory": template is not None,
            "message": "Game factory set successfully",
        }

    def _handle_group_password_set(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Sets, changes, or removes a group's access password."""
        group_id = payload.get("group_id")
        group = self._groups.get(group_id)
        if group is None:
            return "GROUP_PASSWORD_SET_RESPONSE", {
                "success": False, "error_code": "GROUP_NOT_FOUND",
                "message": "Group not found.",
            }
        if not self._can_admin_group(session, group.ID):
            return "GROUP_PASSWORD_SET_RESPONSE", {
                "success": False, "error_code": "INSUFFICIENT_PERMISSIONS",
                "message": "Cannot modify this group.",
            }
        password = payload.get("password")
        if password is not None and (not isinstance(password, str) or not password):
            return "GROUP_PASSWORD_SET_RESPONSE", {
                "success": False, "error_code": "INVALID_DATA",
                "message": "Password must be a non-empty string or null.",
            }
        group.change_password(password)
        if password is None:
            for client in self._sessions.values():
                client.authorized_groups.add(group.ID)
        else:
            for client in self._sessions.values():
                client.authorized_groups.discard(group.ID)
            session.authorized_groups.add(group.ID)
        self._audit("GROUP_PASSWORD_SET", session, group.ID)
        return "GROUP_PASSWORD_SET_RESPONSE", {
            "success": True,
            "group_id": group.ID,
            "requires_password": group.password_required,
            "message": "Group password updated successfully",
        }

    def _handle_group_delete(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GROUP_DELETE`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        group_id = payload.get("group_id")
        if group_id not in self._groups:
            return "GROUP_DELETE_RESPONSE", {
                "success": False,
                "error_code": "GROUP_NOT_FOUND",
                "message": "Group not found.",
            }
        self._groups.pop(group_id, None)
        for client in self._sessions.values():
            client.subscribed_groups.discard(group_id)
        self._audit("GROUP_DELETE", session, group_id)
        return "GROUP_DELETE_RESPONSE", {
            "success": True,
            "message": "Group deleted successfully",
        }

    def _handle_group_game_list_all(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``GROUP_GAME_LIST_ALL`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        group = self._groups.get(payload.get("group_id"))
        if group is None:
            return "GROUP_GAME_LIST_ALL_RESPONSE", {
                "success": False,
                "error_code": "GROUP_NOT_FOUND",
                "message": "Group not found.",
            }
        if not self._can_admin_group(session, group.ID):
            return "GROUP_GAME_LIST_ALL_RESPONSE", {
                "success": False,
                "error_code": "INSUFFICIENT_PERMISSIONS",
                "message": "Cannot inspect this group.",
            }
        games = [self._game_summary(game) for game in self._group_games(group)]
        return "GROUP_GAME_LIST_ALL_RESPONSE", {"success": True, "games": games}

    # ------------------------------------------------------------------ #
    # Server administration handlers
    # ------------------------------------------------------------------ #
    def _audit(self, action: str, session: ClientSession, target: str) -> None:
        """Appends an entry to the in-memory audit log.

        Args:
            action (str): The audited action name.
            session (ClientSession): The session that triggered the action.
            target (str): The main target of the action.
        """
        actor = session.user.username if session.user is not None else session.session_id
        self._audit_log.append(
            {
                "timestamp": int(time.time()),
                "actor": actor,
                "action": action,
                "target": target,
                "severity": "INFO",
                "summary": f"{action} on {target}",
            }
        )

    def _handle_server_info_get(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``SERVER_INFO_GET`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        uptime = time.monotonic() - self._start_time if self._running else 0.0
        return "SERVER_INFO_GET_RESPONSE", {
            "success": True,
            "info": {
                "name": self.name,
                "instance_id": self._instance_id,
                "uptime": uptime,
                "connected_clients": len(self._sessions),
                "use_tls": self.use_tls,
                "user_registration_enabled": self.user_registration_enabled,
            },
        }

    def _handle_server_config_get(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``SERVER_CONFIG_GET`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        return "SERVER_CONFIG_GET_RESPONSE", {
            "success": True,
            "config": {
                "user_registration_enabled": self.user_registration_enabled,
                "orphan_games_allowed": self.orphan_games_allowed,
                "unauthenticated_game_creation_allowed": self.unauthenticated_game_creation_allowed,
                "unauthenticated_player_join_allowed": self.unauthenticated_player_join_allowed,
                "unauthenticated_observer_join_allowed": self.unauthenticated_observer_join_allowed,
                "participants_visible_to_all": self.participants_visible_to_all,
                "finished_game_deletion_allowed": self.finished_game_deletion_allowed,
                "finished_game_deletion_authority": self.finished_game_deletion_authority,
                "pending_game_deletion_allowed": self.pending_game_deletion_allowed,
                "pending_game_deletion_authority": self.pending_game_deletion_authority,
                "hidden": self.hidden,
                "persistence_enabled": self.persistence_enabled,
                "persistence_on_change": self.persistence_on_change,
                "persistence_periodicity": self.persistence_periodicity,
                "server_password_set": self._server_hash is not None,
            },
        }

    def _handle_server_config_set(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``SERVER_CONFIG_SET`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        updated: list[str] = []
        if "name" in payload:
            value = payload["name"]
            if not isinstance(value, str):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "name must be a string.",
                }
            if value != self.name:
                self.name = value
                updated.append("name")
                self._autosave_suspended = True
                for client in list(self._sessions.values()):
                    self._close_session(client)
                self._autosave_suspended = False
        if "user_registration_enabled" in payload:
            value = payload["user_registration_enabled"]
            if not isinstance(value, bool):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "user_registration_enabled must be a boolean.",
                }
            self.user_registration_enabled = value
            updated.append("user_registration_enabled")
        if "orphan_games_allowed" in payload:
            value = payload["orphan_games_allowed"]
            if not isinstance(value, bool):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "orphan_games_allowed must be a boolean.",
                }
            self.orphan_games_allowed = value
            updated.append("orphan_games_allowed")
        if "unauthenticated_game_creation_allowed" in payload:
            value = payload["unauthenticated_game_creation_allowed"]
            if not isinstance(value, bool):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "unauthenticated_game_creation_allowed must be a boolean.",
                }
            self.unauthenticated_game_creation_allowed = value
            updated.append("unauthenticated_game_creation_allowed")
        if "unauthenticated_player_join_allowed" in payload:
            value = payload["unauthenticated_player_join_allowed"]
            if not isinstance(value, bool):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "unauthenticated_player_join_allowed must be a boolean.",
                }
            self.unauthenticated_player_join_allowed = value
            updated.append("unauthenticated_player_join_allowed")
        if "unauthenticated_observer_join_allowed" in payload:
            value = payload["unauthenticated_observer_join_allowed"]
            if not isinstance(value, bool):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "unauthenticated_observer_join_allowed must be a boolean.",
                }
            self.unauthenticated_observer_join_allowed = value
            updated.append("unauthenticated_observer_join_allowed")
        if "participants_visible_to_all" in payload:
            value = payload["participants_visible_to_all"]
            if not isinstance(value, bool):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "participants_visible_to_all must be a boolean.",
                }
            self.participants_visible_to_all = value
            updated.append("participants_visible_to_all")
        if "finished_game_deletion_allowed" in payload:
            value = payload["finished_game_deletion_allowed"]
            if not isinstance(value, bool):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "finished_game_deletion_allowed must be a boolean.",
                }
            self.finished_game_deletion_allowed = value
            updated.append("finished_game_deletion_allowed")
        if "finished_game_deletion_authority" in payload:
            value = payload["finished_game_deletion_authority"]
            if (
                not isinstance(value, int)
                or isinstance(value, bool)
                or value not in FINISHED_GAME_DELETION_AUTHORITIES
            ):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "finished_game_deletion_authority must be 0, 1 or 2.",
                }
            self.finished_game_deletion_authority = value
            updated.append("finished_game_deletion_authority")
        if "pending_game_deletion_allowed" in payload:
            value = payload["pending_game_deletion_allowed"]
            if not isinstance(value, bool):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "pending_game_deletion_allowed must be a boolean.",
                }
            self.pending_game_deletion_allowed = value
            updated.append("pending_game_deletion_allowed")
        if "pending_game_deletion_authority" in payload:
            value = payload["pending_game_deletion_authority"]
            if (
                not isinstance(value, int)
                or isinstance(value, bool)
                or value not in PENDING_GAME_DELETION_AUTHORITIES
            ):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "pending_game_deletion_authority must be 0, 1 or 2.",
                }
            self.pending_game_deletion_authority = value
            updated.append("pending_game_deletion_authority")
        if "hidden" in payload:
            value = payload["hidden"]
            if not isinstance(value, bool):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "hidden must be a boolean.",
                }
            self.hidden = value
            updated.append("hidden")
        if "persistence_enabled" in payload:
            value = payload["persistence_enabled"]
            if not isinstance(value, bool):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "persistence_enabled must be a boolean.",
                }
            if value and self.persistence_mode is None:
                self.persistence_mode = self._persistence_format
                if self.persistence_path is None:
                    self.persistence_path = (
                        DEFAULT_SQLITE_PERSISTENCE_PATH
                        if self.persistence_mode == SaveFormat.SQLITE
                        else DEFAULT_JSON_PERSISTENCE_PATH
                    )
                self.persistence_path.parent.mkdir(parents=True, exist_ok=True)
                self._save = None
                if (
                    self._running
                    and self.persistence_periodicity > 0
                    and self._persistence_task is None
                ):
                    self._persistence_task = asyncio.ensure_future(
                        self._persistence_loop()
                    )
            elif not value and self.persistence_mode is not None:
                # Record the disabling while the format is still known, so a
                # restart does not re-enable persistence from the save file.
                self._save_persistence({"persistence_mode": None})
                self.persistence_mode = None
                if self._persistence_task is not None:
                    self._persistence_task.cancel()
                    self._persistence_task = None
                self._save = None
            updated.append("persistence_enabled")
        if "persistence_on_change" in payload:
            value = payload["persistence_on_change"]
            if not isinstance(value, bool):
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "persistence_on_change must be a boolean.",
                }
            self.persistence_on_change = value
            updated.append("persistence_on_change")
        if "persistence_periodicity" in payload:
            value = payload["persistence_periodicity"]
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                return "SERVER_CONFIG_SET_RESPONSE", {
                    "success": False,
                    "error_code": "INVALID_DATA",
                    "message": "persistence_periodicity must be a non-negative integer.",
                }
            self.persistence_periodicity = value
            updated.append("persistence_periodicity")
            if self._persistence_task is not None:
                self._persistence_task.cancel()
                self._persistence_task = None
            if self._running and self.persistence_periodicity > 0:
                self._persistence_task = asyncio.ensure_future(self._persistence_loop())
        if isinstance(payload.get("server_password"), str):
            self._server_hash = bcrypt.hashpw(
                payload["server_password"].encode(), bcrypt.gensalt()
            ).decode()
            updated.append("server_password")
            self._autosave_suspended = True
            for client in list(self._sessions.values()):
                self._close_session(client)
            self._autosave_suspended = False
        self._save_persistence()
        self._audit("SERVER_CONFIG_SET", session, "server")
        return "SERVER_CONFIG_SET_RESPONSE", {
            "success": True,
            "updated_fields": updated,
            "message": "Configuration updated successfully",
        }

    def _handle_server_audit_log_get(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``SERVER_AUDIT_LOG_GET`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        limit = payload.get("limit")
        if limit is not None and (not isinstance(limit, int) or limit < 0):
            return "SERVER_AUDIT_LOG_GET_RESPONSE", {
                "success": False,
                "error_code": "INVALID_DATA",
                "message": "Invalid limit.",
            }
        entries = self._audit_log[-limit:] if isinstance(limit, int) and limit else list(self._audit_log)
        return "SERVER_AUDIT_LOG_GET_RESPONSE", {"success": True, "entries": entries}

    def _handle_server_persistence_save(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``SERVER_PERSISTENCE_SAVE`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        if self.persistence_mode is None:
            return "SERVER_PERSISTENCE_SAVE_RESPONSE", {
                "success": False,
                "error_code": "PERSISTENCE_ERROR",
                "message": "Persistence is disabled.",
            }
        self.save_persistence()
        self._audit("SERVER_PERSISTENCE_SAVE", session, "server")
        return "SERVER_PERSISTENCE_SAVE_RESPONSE", {
            "success": True,
            "saved_at": int(time.time()),
            "message": "Persistent data saved successfully",
        }

    def _handle_server_persistence_reload(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``SERVER_PERSISTENCE_RELOAD`` request.

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        if self.persistence_mode is None:
            return "SERVER_PERSISTENCE_RELOAD_RESPONSE", {
                "success": False,
                "error_code": "PERSISTENCE_ERROR",
                "message": "Persistence is disabled.",
            }
        self._save = None
        self._load_persistence()
        self._audit("SERVER_PERSISTENCE_RELOAD", session, "server")
        return "SERVER_PERSISTENCE_RELOAD_RESPONSE", {
            "success": True,
            "reloaded_at": int(time.time()),
            "message": "Persistent data reloaded successfully",
        }

    async def _handle_server_control(
        self, session: ClientSession, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Handles a ``SERVER_CONTROL`` request (stop or restart).

        Args:
            session (ClientSession): The originating session.
            payload (Dict[str, Any]): The request payload.

        Returns:
            Tuple[str, Dict[str, Any]]: The response type and payload.
        """
        action = payload.get("action")
        if action not in ("STOP", "RESTART"):
            return "SERVER_CONTROL_RESPONSE", {
                "success": False,
                "error_code": "INVALID_ACTION",
                "message": "Unknown action.",
            }
        delay = payload.get("delay", 0)
        self._audit("SERVER_CONTROL", session, action)

        async def _deferred() -> None:
            """Performs the deferred stop or restart operation."""
            if isinstance(delay, (int, float)) and delay > 0:
                await asyncio.sleep(delay)
            if action == "STOP":
                await self.stop()
            else:
                await self.restart()

        asyncio.ensure_future(_deferred())
        verb = "shutting down" if action == "STOP" else "restarting"
        return "SERVER_CONTROL_RESPONSE", {
            "success": True,
            "message": f"Server is {verb}",
        }
