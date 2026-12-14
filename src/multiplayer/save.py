"""Persistence layer for the multiplayer library.

This module provides the :class:`Save` class, which is responsible for
serializing and restoring the core domain objects (``Player``, ``User``,
``Game``, ``GameGroup`` and ``PlayerFactoryTemplate``) to and from a save file.
``Option`` and ``PlayerFactory`` objects are saved within the object that
contains them. Two storage formats are
supported: a single JSON document or an SQLite database.

The objects are first stored in an in-memory buffer through the
:meth:`Save.save` method, and are only written to the underlying file when the
:meth:`Save.flush` method is explicitly called.
"""
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from . import GameState, SaveFormat, UserRole
from .exceptions import OptionError, SaveError
from .game import (
    Game,
    GameFactory,
    GameFactoryTemplate,
    GameGroup,
    Player,
    PlayerFactory,
    PlayerFactoryTemplate,
    User,
)

logger = logging.getLogger(__name__)

# Mapping between the public class names and the classes themselves. It defines
# the structure expected in any compatible save file.
_SUPPORTED_CLASSES: dict[str, type] = {
    "Player": Player,
    "User": User,
    "Game": Game,
    "GameGroup": GameGroup,
    "PlayerFactoryTemplate": PlayerFactoryTemplate,
    "GameFactoryTemplate": GameFactoryTemplate,
}

# Classes that a save file produced by an older version may not contain.
_OPTIONAL_CLASSES = frozenset({"PlayerFactoryTemplate", "GameFactoryTemplate"})

# Name of the table used for the SQLite storage format.
_SQLITE_TABLE = "objects"
_SERVER_CONFIG_CLASS = "__server_config__"


def _player_to_dict(player: Player) -> dict[str, Any]:
    """Serializes a Player instance into a JSON-compatible dictionary.

    Args:
        player (Player): The player instance to serialize.

    Returns:
        Dict[str, Any]: The serialized representation of the player.
    """
    return {
        "id": player.ID,
        "name": player.name,
        "static_state": player.static_state,
        "dynamic_state": player.dynamic_state,
    }


def _player_from_dict(data: dict[str, Any]) -> Player:
    """Rebuilds a Player instance from its serialized dictionary.

    Args:
        data (Dict[str, Any]): The serialized representation of the player.

    Returns:
        Player: The reconstructed player instance.
    """
    player = Player.__new__(Player)
    player._id = data["id"]
    player.name = data["name"]
    player.static_state = data.get("static_state", {})
    player.dynamic_state = data.get("dynamic_state", {})
    # Restored players must be found by their ID, like newly created ones.
    Player._registry[player._id] = player
    return player


def _user_to_dict(user: User) -> dict[str, Any]:
    """Serializes a User instance into a JSON-compatible dictionary.

    Args:
        user (User): The user instance to serialize.

    Returns:
        Dict[str, Any]: The serialized representation of the user.
    """
    return {
        "id": user.ID,
        "username": user.username,
        "hash": user.hash,
        "email": user.email,
        "role": user.role.value,
        "groups_id": list(user.groups_id),
        "players_id": list(user.players_id),
    }


def _user_from_dict(data: dict[str, Any]) -> User:
    """Rebuilds a User instance from its serialized dictionary.

    Args:
        data (Dict[str, Any]): The serialized representation of the user.

    Returns:
        User: The reconstructed user instance.
    """
    user = User.__new__(User)
    user._id = data["id"]
    user._username = data["username"]
    user._hash = data["hash"]
    user.email = data.get("email", "")
    user.role = UserRole(data["role"])
    user._groups_id = list(data.get("groups_id", []))
    if "players_id" in data:
        user._players_id = list(data["players_id"])
    elif isinstance(data.get("player"), dict) and "id" in data["player"]:
        # Older save files embedded the single player owned by the account.
        user._players_id = [data["player"]["id"]]
    else:
        user._players_id = []
    User._existing_usernames.add(user._username)
    return user


def _game_to_dict(game: Game) -> dict[str, Any]:
    """Serializes a Game instance into a JSON-compatible dictionary.

    Args:
        game (Game): The game instance to serialize.

    Returns:
        Dict[str, Any]: The serialized representation of the game.
    """
    return {
        "id": game.ID,
        "name": game.name,
        "min_players": game._min_players,
        "max_players": game._max_players,
        "max_observers": game._max_observers,
        "hash": game.hash,
        "observer_hash": game.observer_hash,
        "turn_based": game.turn_based,
        "players": list(game.players),
        "observers": list(game.observers),
        "game_state": game.game_state.value,
        "static_state": game.static_state,
        "dynamic_state": game.dynamic_state,
        "player_factory": (
            game.player_factory.to_dict() if game.player_factory is not None else None
        ),
    }


def _entry_id(entry: Any) -> str:
    """Extracts an object ID from a serialized reference.

    Games store the IDs of their participants and groups the IDs of their
    games. Older save files embedded a full copy of each referenced object
    instead, whose ID is then returned.

    Args:
        entry (Any): An object ID, or a serialized object dictionary.

    Returns:
        str: The ID of the referenced object.
    """
    return entry["id"] if isinstance(entry, dict) else entry


def _game_from_dict(data: dict[str, Any]) -> Game:
    """Rebuilds a Game instance from its serialized dictionary.

    Args:
        data (Dict[str, Any]): The serialized representation of the game.

    Returns:
        Game: The reconstructed game instance.
    """
    game = Game.__new__(Game)
    game._id = data["id"]
    game.name = data.get("name")
    game._min_players = data.get("min_players", 0)
    game._max_players = data.get("max_players")
    game._max_observers = data.get("max_observers")
    game._hash = data.get("hash")
    game._observer_hash = data.get("observer_hash")
    game._turn_based = data.get("turn_based", False)
    game._players = [_entry_id(p) for p in data.get("players", [])]
    game._observers = [_entry_id(p) for p in data.get("observers", [])]
    game._game_state = GameState(data["game_state"])
    game.static_state = data.get("static_state", {})
    game.dynamic_state = data.get("dynamic_state", {})
    game._lock = threading.RLock()
    factory_data = data.get("player_factory")
    try:
        game._player_factory = (
            PlayerFactory.from_dict(factory_data, game._id) if factory_data is not None else None
        )
    except (TypeError, ValueError, OptionError) as exc:
        raise SaveError(f"Invalid player factory in saved game {game._id}") from exc
    # Restored games must be found by their ID, like newly created ones.
    Game._registry[game._id] = game
    return game


def _group_to_dict(group: GameGroup) -> dict[str, Any]:
    """Serializes a GameGroup instance into a JSON-compatible dictionary.

    Args:
        group (GameGroup): The group instance to serialize.

    Returns:
        Dict[str, Any]: The serialized representation of the group.
    """
    return {
        "id": group.ID,
        "name": group.name,
        "hash": group.hash,
        "games": list(group.games),
        "parameters": group.parameters,
        "game_factory": (
            group.game_factory.to_dict() if group.game_factory is not None else None
        ),
    }


def _group_from_dict(data: dict[str, Any]) -> GameGroup:
    """Rebuilds a GameGroup instance from its serialized dictionary.

    Args:
        data (Dict[str, Any]): The serialized representation of the group.

    Returns:
        GameGroup: The reconstructed group instance.
    """
    group = GameGroup.__new__(GameGroup)
    group._id = data["id"]
    group.name = data["name"]
    # ``hash`` is optional for backward compatibility with older save files.
    group._hash = data.get("hash")
    # Older save files embedded a full copy of each game instead of its ID.
    group._games = [_entry_id(g) for g in data.get("games", [])]
    group.parameters = data.get("parameters", {})
    factory_data = data.get("game_factory")
    group._game_factory = (
        GameFactory.from_dict(factory_data, group._id)
        if isinstance(factory_data, dict)
        else None
    )
    group._lock = threading.RLock()
    GameGroup._registry[group._id] = group
    return group


def _template_to_dict(template: PlayerFactoryTemplate) -> dict[str, Any]:
    """Serializes a PlayerFactoryTemplate instance into a JSON-compatible dictionary.

    Args:
        template (PlayerFactoryTemplate): The template instance to serialize.

    Returns:
        Dict[str, Any]: The serialized representation of the template.
    """
    data = template.to_dict()
    if isinstance(template, GameFactoryTemplate):
        data["factory_type"] = "game_factory"
    else:
        data["factory_type"] = "player_factory"
    return data


def _template_from_dict(data: dict[str, Any]) -> PlayerFactoryTemplate:
    """Rebuilds a PlayerFactoryTemplate instance from its serialized dictionary.

    Args:
        data (Dict[str, Any]): The serialized representation of the template.

    Returns:
        PlayerFactoryTemplate: The reconstructed template instance.

    Raises:
        SaveError: If the serialized template is inconsistent.
    """
    try:
        if data.get("factory_type") == "game_factory":
            return GameFactoryTemplate.from_dict(data)
        return PlayerFactoryTemplate.from_dict(data)
    except (TypeError, ValueError, OptionError) as exc:
        raise SaveError(f"Invalid saved factory template: {data.get('template_id')}") from exc


# Mapping between a class name and the pair of (serializer, deserializer).
_SERIALIZERS = {
    "Player": (_player_to_dict, _player_from_dict),
    "User": (_user_to_dict, _user_from_dict),
    "Game": (_game_to_dict, _game_from_dict),
    "GameGroup": (_group_to_dict, _group_from_dict),
    "PlayerFactoryTemplate": (_template_to_dict, _template_from_dict),
    "GameFactoryTemplate": (_template_to_dict, _template_from_dict),
}


class Save:
    """Represents a save file for the multiplayer domain objects.

    An instance of this class maps an in-memory buffer of serialized objects to
    a persistent storage file (either a JSON document or an SQLite database).
    Objects are added or updated through :meth:`save`, retrieved by class
    through :meth:`load`, and only written to disk when :meth:`flush` is called.

    Attributes:
        file_path (Path): The path of the underlying save file.
        save_format (SaveFormat): The storage format used by the save file.
    """

    def __init__(self, file_path: Path, save_format: SaveFormat | str):
        """Initializes a save file handler.

        If the file does not exist, it is created with an empty structure. If it
        already exists, its structure is validated and its content is loaded
        into memory.

        Args:
            file_path (Path): The path of the save file.
            save_format (SaveFormat | str): The storage format, either a
                ``SaveFormat`` member or one of the strings ``"json"`` or
                ``"sqlite"``.

        Raises:
            SaveError: If the storage format is unknown, or if the existing file
                has an incompatible structure.
        """
        self.file_path: Path = Path(file_path)
        try:
            self.save_format: SaveFormat = (
                save_format if isinstance(save_format, SaveFormat) else SaveFormat(save_format)
            )
        except ValueError as exc:
            raise SaveError(f"Unknown save format: {save_format}") from exc

        self._data: dict[str, dict[str, dict[str, Any]]] = {
            name: {} for name in _SUPPORTED_CLASSES
        }
        self._server_config: dict[str, Any] = {}

        if self.file_path.exists():
            self._load_file()
        else:
            self.flush()

    @staticmethod
    def _resolve_class_name(target: str | type) -> str:
        """Resolves a class or class name into a supported class name.

        Args:
            target (str | type): A supported class or its name.

        Returns:
            str: The validated class name.

        Raises:
            SaveError: If the target does not match a supported class.
        """
        name = target if isinstance(target, str) else getattr(target, "__name__", None)
        if name not in _SUPPORTED_CLASSES:
            raise SaveError(f"Unsupported class: {target}")
        return name

    def _load_file(self) -> None:
        """Loads and validates the content of the existing save file.

        Raises:
            SaveError: If the file structure is incompatible or unreadable.
        """
        if self.save_format == SaveFormat.JSON:
            self._load_json()
        else:
            self._load_sqlite()

    def _load_json(self) -> None:
        """Loads the in-memory buffer from a JSON save file.

        Raises:
            SaveError: If the file is not a valid JSON document or does not match
                the expected structure.
        """
        try:
            with self.file_path.open("r", encoding="utf-8") as handle:
                content = json.load(handle)
        except (json.JSONDecodeError, OSError) as exc:
            logger.exception("Failed to read JSON save file.")
            raise SaveError(f"Cannot read save file: {self.file_path}") from exc

        expected = set(_SUPPORTED_CLASSES)
        required = expected - _OPTIONAL_CLASSES
        if (
            not isinstance(content, dict)
            or not required.issubset(content)
            or set(content) - expected - {_SERVER_CONFIG_CLASS}
        ):
            raise SaveError(f"Incompatible save file structure: {self.file_path}")

        for name in _SUPPORTED_CLASSES:
            # Older save files do not contain the optional classes.
            section = content.get(name, {})
            if not isinstance(section, dict):
                raise SaveError(f"Incompatible save file structure: {self.file_path}")
            self._data[name] = dict(section)
        config = content.get(_SERVER_CONFIG_CLASS, {})
        if not isinstance(config, dict):
            raise SaveError(f"Incompatible save file structure: {self.file_path}")
        self._server_config = dict(config)

    def _load_sqlite(self) -> None:
        """Loads the in-memory buffer from an SQLite save file.

        Raises:
            SaveError: If the database does not contain the expected table or
                cannot be read.
        """
        connection = None
        try:
            connection = sqlite3.connect(self.file_path)
            cursor = connection.cursor()
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (_SQLITE_TABLE,),
            )
            if cursor.fetchone() is None:
                raise SaveError(f"Incompatible save file structure: {self.file_path}")

            cursor.execute(f"SELECT class, id, data FROM {_SQLITE_TABLE}")
            for class_name, obj_id, raw in cursor.fetchall():
                if class_name not in _SUPPORTED_CLASSES and class_name != _SERVER_CONFIG_CLASS:
                    raise SaveError(f"Incompatible save file structure: {self.file_path}")
                data = json.loads(raw)
                if class_name == _SERVER_CONFIG_CLASS:
                    if not isinstance(data, dict):
                        raise SaveError(f"Incompatible save file structure: {self.file_path}")
                    self._server_config = data
                else:
                    self._data[class_name][obj_id] = data
        except sqlite3.DatabaseError as exc:
            logger.exception("Failed to read SQLite save file.")
            raise SaveError(f"Cannot read save file: {self.file_path}") from exc
        finally:
            if connection is not None:
                connection.close()

    def save(self, obj: Player | User | Game | GameGroup | PlayerFactoryTemplate) -> None:
        """Saves or updates an object in the in-memory buffer.

        If an object with the same ID and class already exists, it is replaced.
        The change is not persisted until :meth:`flush` is called. ``Option``
        and ``PlayerFactory`` objects are not supported on their own: they are
        saved within the template or the game that contains them.

        Args:
            obj (Player | User | Game | GameGroup | PlayerFactoryTemplate): The
                instance to save.

        Before a ``User`` is saved, its ``players_id`` list is cleaned of the
        players that are no longer associated with any unfinished game (see
        :meth:`_clean_user_players`).

        Raises:
            SaveError: If the object is not an instance of a supported class.
        """
        name = self._resolve_class_name(type(obj))
        if isinstance(obj, User):
            self._clean_user_players(obj)
        serializer = _SERIALIZERS[name][0]
        self._data[name][obj.ID] = serializer(obj)

    def _buffered_games(self) -> dict[str, dict[str, Any]]:
        """Returns the serialized games of the buffer, indexed by their ID.

        Groups only store the IDs of their games. Older save files embedded a
        full copy of each game of a group instead: such a copy is also
        returned when the game was not saved on its own.

        Returns:
            Dict[str, Dict[str, Any]]: The serialized games.
        """
        games: dict[str, dict[str, Any]] = dict(self._data["Game"])
        for group in self._data["GameGroup"].values():
            for game in group.get("games", []):
                if isinstance(game, dict):
                    games.setdefault(game["id"], game)
        return games

    def _player_game_states(self) -> dict[str, list[str]]:
        """Collects the states of the buffered games of each participant.

        Returns:
            Dict[str, List[str]]: The serialized game states, indexed by the ID
            of the players and observers taking part in them.
        """
        states: dict[str, list[str]] = {}
        for game in self._buffered_games().values():
            for participant in game.get("players", []) + game.get("observers", []):
                states.setdefault(_entry_id(participant), []).append(game["game_state"])
        return states

    def _clean_user_players(self, user: User) -> None:
        """Removes the inactive players from the ``players_id`` list of a user.

        A player is inactive when every game of the buffer it takes part in is
        finished. A player taking part in no buffered game is kept, as it may
        be waiting to be assigned to a game. The games must therefore be saved
        before the users for the cleanup to be effective.

        Args:
            user (User): The user whose list is cleaned in place.
        """
        states = self._player_game_states()
        finished = GameState.FINISHED.value
        user.players_id[:] = [
            player_id
            for player_id in user.players_id
            if player_id not in states
            or any(state != finished for state in states[player_id])
        ]

    def load(
        self, target: str | type
    ) -> list[Player | User | Game | GameGroup | PlayerFactoryTemplate]:
        """Loads all stored instances of a given class.

        Loading ``Game`` also returns the games only embedded in the groups of
        an older save file.

        Args:
            target (str | type): The class or class name to load (one of
                ``Player``, ``User``, ``Game``, ``GameGroup`` or
                ``PlayerFactoryTemplate``).

        Returns:
            List: The list of reconstructed instances for the requested class.

        Raises:
            SaveError: If the target does not match a supported class, or if
                a stored option, template or factory is inconsistent.
        """
        name = self._resolve_class_name(target)
        deserializer = _SERIALIZERS[name][1]
        entries = self._buffered_games() if name == "Game" else self._data[name]
        return [deserializer(data) for data in entries.values()]

    def clear(self) -> None:
        """Clears the in-memory buffer without touching the save file.

        The change is not persisted until :meth:`flush` is called.
        """
        self._data = {name: {} for name in _SUPPORTED_CLASSES}
        self._server_config = {}

    def reset(self) -> None:
        """Clears the in-memory buffer and the underlying save file.

        The save file is rewritten with an empty but valid structure.
        """
        self.clear()
        self.flush()

    def save_server_config(self, config: dict[str, Any]) -> None:
        """Stores the serializable server configuration in the save buffer."""
        self._server_config = dict(config)

    def load_server_config(self) -> dict[str, Any]:
        """Returns the stored server configuration, or an empty mapping."""
        return dict(self._server_config)

    def flush(self) -> None:
        """Persists the in-memory buffer to the underlying save file.

        Raises:
            SaveError: If the data cannot be written to the file.
        """
        if self.save_format == SaveFormat.JSON:
            self._flush_json()
        else:
            self._flush_sqlite()

    def _flush_json(self) -> None:
        """Writes the in-memory buffer to a JSON save file.

        The content is first written to a temporary file in the same directory,
        flushed to disk and then moved atomically onto the save file. A failure
        or an interruption therefore leaves the previous save intact instead of
        truncating it.

        On Windows, replacing the target file may fail transiently when another
        process (such as an antivirus scanner) briefly holds it open, so the
        replacement is retried a few times before giving up.

        Raises:
            SaveError: If the data cannot be written.
        """
        temporary_path: Path | None = None
        try:
            content = dict(self._data)
            if self._server_config:
                content[_SERVER_CONFIG_CLASS] = self._server_config
            descriptor, temporary_name = tempfile.mkstemp(
                dir=self.file_path.parent, prefix=f"{self.file_path.name}.", suffix=".tmp"
            )
            temporary_path = Path(temporary_name)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(content, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(5):
                try:
                    os.replace(temporary_path, self.file_path)
                    temporary_path = None
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.05 * (2**attempt))
        except OSError as exc:
            logger.exception("Failed to write JSON save file.")
            raise SaveError(f"Cannot write save file: {self.file_path}") from exc
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink()
                except OSError:  # pragma: no cover - defensive
                    pass

    def _flush_sqlite(self) -> None:
        """Writes the in-memory buffer to an SQLite save file.

        Raises:
            SaveError: If the data cannot be written.
        """
        connection = None
        try:
            connection = sqlite3.connect(self.file_path)
            cursor = connection.cursor()
            cursor.execute(
                f"CREATE TABLE IF NOT EXISTS {_SQLITE_TABLE} ("
                "class TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, "
                "PRIMARY KEY (class, id))"
            )
            cursor.execute(f"DELETE FROM {_SQLITE_TABLE}")
            rows = [
                (name, obj_id, json.dumps(data))
                for name, section in self._data.items()
                for obj_id, data in section.items()
            ]
            if self._server_config:
                rows.append((_SERVER_CONFIG_CLASS, "server", json.dumps(self._server_config)))
            cursor.executemany(
                f"INSERT INTO {_SQLITE_TABLE} (class, id, data) VALUES (?, ?, ?)",
                rows,
            )
            connection.commit()
        except sqlite3.DatabaseError as exc:
            logger.exception("Failed to write SQLite save file.")
            raise SaveError(f"Cannot write save file: {self.file_path}") from exc
        finally:
            if connection is not None:
                connection.close()
