import json
import os
import uuid

import pytest

from multiplayer import GameState, ParameterFamily, SaveFormat, UserRole
from multiplayer.exceptions import SaveError
from multiplayer.game import Game, GameGroup, Player, User
from multiplayer.save import Save


def _unique_username() -> str:
    return f"user_{uuid.uuid4().hex[:8]}"


@pytest.fixture(params=[SaveFormat.JSON, SaveFormat.SQLITE])
def save_format(request):
    return request.param


def test_creates_file_if_missing(tmp_path, save_format):
    file_path = tmp_path / "save.dat"
    assert not file_path.exists()
    Save(file_path, save_format)
    assert file_path.exists()


def test_unknown_format(tmp_path):
    with pytest.raises(SaveError):
        Save(tmp_path / "save.dat", "yaml")


def test_flush_json_replaces_the_file_without_temporary_leftovers(tmp_path):
    file_path = tmp_path / "save.json"
    save = Save(file_path, SaveFormat.JSON)
    save.save_server_config({"marker": "first"})
    save.flush()
    save.save_server_config({"marker": "second"})
    save.flush()

    content = json.loads(file_path.read_text(encoding="utf-8"))
    assert content["__server_config__"]["marker"] == "second"
    assert [path.name for path in tmp_path.iterdir()] == ["save.json"]


def test_flush_json_retries_when_replace_is_temporarily_denied(tmp_path, monkeypatch):
    """A transient Windows file lock does not break the JSON save."""
    file_path = tmp_path / "save.json"
    save = Save(file_path, SaveFormat.JSON)
    save.save_server_config({"marker": "value"})

    real_replace = os.replace
    attempts = {"count": 0}

    def flaky_replace(source, destination):
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise PermissionError("locked")
        return real_replace(source, destination)

    monkeypatch.setattr("multiplayer.save.os.replace", flaky_replace)
    monkeypatch.setattr("multiplayer.save.time.sleep", lambda _: None)

    save.flush()

    content = json.loads(file_path.read_text(encoding="utf-8"))
    assert content["__server_config__"]["marker"] == "value"
    assert attempts["count"] == 3
    assert [path.name for path in tmp_path.iterdir()] == ["save.json"]


def test_save_and_load_player(tmp_path, save_format):
    file_path = tmp_path / "save.dat"
    save = Save(file_path, save_format)
    player = Player("Alice", team=(ParameterFamily.STATIC, "Blue"), score=(ParameterFamily.DYNAMIC, 5))
    save.save(player)
    save.flush()

    reloaded = Save(file_path, save_format)
    players = reloaded.load(Player)
    assert len(players) == 1
    assert players[0].ID == player.ID
    assert players[0].name == "Alice"
    assert players[0].static_state["team"] == "Blue"
    assert players[0].dynamic_state["score"] == 5


def test_save_and_load_user(tmp_path, save_format):
    file_path = tmp_path / "save.dat"
    save = Save(file_path, save_format)
    user = User(_unique_username(), "secret", "a@b.com")
    user.role = UserRole.GROUP_ADMIN
    user.players_id.extend(["player-1", "player-2"])
    save.save(user)
    save.flush()

    reloaded = Save(file_path, save_format)
    users = reloaded.load("User")
    assert len(users) == 1
    restored = users[0]
    assert restored.ID == user.ID
    assert restored.username == user.username
    assert restored.hash == user.hash
    assert restored.email == "a@b.com"
    assert restored.role == UserRole.GROUP_ADMIN
    assert restored.players_id == ["player-1", "player-2"]


def test_save_user_cleans_inactive_players(tmp_path, save_format):
    file_path = tmp_path / "save.dat"
    save = Save(file_path, save_format)
    waiting, active, finished, mixed, grouped = (
        Player(name) for name in ("Waiting", "Active", "Finished", "Mixed", "Grouped")
    )
    running = Game("Running")
    running.join_game_as_player(active)
    running.join_game_as_observer(mixed)
    over = Game("Over")
    over.join_game_as_player(finished)
    over.join_game_as_player(mixed)
    over.start()
    over.stop()
    group = GameGroup("Group")
    in_group = Game("In group")
    in_group.join_game_as_player(grouped)
    group.add_game(in_group)
    save.save(running)
    save.save(over)
    save.save(group)

    user = User(_unique_username(), "secret")
    user.players_id.extend(p.ID for p in (waiting, active, finished, mixed, grouped))
    save.save(user)

    expected = [waiting.ID, active.ID, mixed.ID, grouped.ID]
    assert user.players_id == expected
    save.flush()
    assert Save(file_path, save_format).load(User)[0].players_id == expected


def test_load_user_from_older_save_file(tmp_path):
    file_path = tmp_path / "save.json"
    username = _unique_username()
    content = {
        "Player": {},
        "User": {
            "user-1": {
                "id": "user-1",
                "username": username,
                "hash": "hash",
                "email": "",
                "role": "player",
                "groups_id": [],
                "player": {"id": "player-1", "name": username},
            }
        },
        "Game": {},
        "GameGroup": {},
    }
    file_path.write_text(json.dumps(content), encoding="utf-8")
    assert Save(file_path, SaveFormat.JSON).load(User)[0].players_id == ["player-1"]


def test_save_and_load_game_with_players(tmp_path, save_format):
    file_path = tmp_path / "save.dat"
    save = Save(file_path, save_format)
    game = Game(name="Chess", turn_based=True, min_players=2, style=(ParameterFamily.STATIC, "blitz"))
    p1, p2 = Player("P1"), Player("P2")
    game.join_game_as_player(p1)
    game.join_game_as_player(p2)
    game.start()
    save.save(game)
    save.flush()

    reloaded = Save(file_path, save_format)
    games = reloaded.load(Game)
    assert len(games) == 1
    restored = games[0]
    assert restored.ID == game.ID
    assert restored.name == "Chess"
    assert restored.turn_based is True
    assert restored.min_players == 2
    assert restored.game_state == GameState.IN_PROGRESS
    assert restored.players == (p1.ID, p2.ID)
    assert restored.current_player == p1.ID
    assert restored.static_state["style"] == "blitz"


def test_loaded_games_are_registered(tmp_path, save_format):
    file_path = tmp_path / "save.dat"
    save = Save(file_path, save_format)
    game = Game("Restored")
    save.save(game)
    save.flush()

    restored = Save(file_path, save_format).load(Game)[0]
    assert restored is not game
    assert Game.get_by_id(game.ID) is restored
    group = GameGroup("Group")
    group.add_game(game.ID)
    assert group.games == (game.ID,)


def test_loaded_players_are_registered(tmp_path, save_format):
    file_path = tmp_path / "save.dat"
    save = Save(file_path, save_format)
    player = Player("Restored")
    save.save(player)
    save.flush()

    restored = Save(file_path, save_format).load(Player)[0]
    assert restored is not player
    assert Player.get_by_id(player.ID) is restored
    game = Game()
    game.join_game_as_player(player.ID)
    assert game.players == (player.ID,)


def test_load_game_from_older_save_file(tmp_path):
    file_path = tmp_path / "save.json"
    content = {
        "Player": {},
        "User": {},
        "Game": {
            "game-1": {
                "id": "game-1",
                "name": "Old",
                "hash": None,
                "observer_hash": None,
                "turn_based": True,
                "players": [
                    {"id": "player-1", "name": "P1", "static_state": {}, "dynamic_state": {}},
                    {"id": "player-2", "name": "P2", "static_state": {}, "dynamic_state": {}},
                ],
                "observers": [{"id": "watcher-1", "name": "W", "static_state": {}, "dynamic_state": {}}],
                "game_state": GameState.PENDING.value,
                "static_state": {},
                "dynamic_state": {},
            }
        },
        "GameGroup": {},
    }
    file_path.write_text(json.dumps(content), encoding="utf-8")
    game = Save(file_path, SaveFormat.JSON).load(Game)[0]
    assert game.players == ("player-1", "player-2")
    assert game.observers == ("watcher-1",)


def test_save_and_load_group(tmp_path, save_format):
    file_path = tmp_path / "save.dat"
    save = Save(file_path, save_format)
    group = GameGroup("Tournament", password="group-secret", type="ranked")
    game = Game("G1")
    group.add_game(game)
    save.save(group)
    save.flush()

    reloaded = Save(file_path, save_format)
    groups = reloaded.load(GameGroup)
    assert len(groups) == 1
    assert groups[0].name == "Tournament"
    assert groups[0].hash == group.hash
    assert groups[0].check_password("group-secret") is True
    assert groups[0].check_password("wrong-secret") is False
    assert groups[0].parameters["type"] == "ranked"
    assert groups[0].games == (game.ID,)


def test_group_is_saved_with_game_ids(tmp_path):
    file_path = tmp_path / "save.json"
    save = Save(file_path, SaveFormat.JSON)
    group = GameGroup("Tournament")
    games = [Game("G1"), Game("G2")]
    for game in games:
        group.add_game(game)
    save.save(group)
    save.flush()

    content = json.loads(file_path.read_text(encoding="utf-8"))
    assert content["GameGroup"][group.ID]["games"] == [games[0].ID, games[1].ID]


def test_load_group_from_older_save_file(tmp_path):
    file_path = tmp_path / "save.json"
    embedded = {
        "id": "game-1",
        "name": "Embedded",
        "players": ["player-1"],
        "observers": [],
        "game_state": GameState.PENDING.value,
        "static_state": {},
        "dynamic_state": {},
    }
    content = {
        "Player": {},
        "User": {},
        "Game": {},
        "GameGroup": {
            "group-1": {"id": "group-1", "name": "Old group", "games": [embedded]},
        },
    }
    file_path.write_text(json.dumps(content), encoding="utf-8")
    reloaded = Save(file_path, SaveFormat.JSON)
    assert reloaded.load(GameGroup)[0].games == ("game-1",)
    games = reloaded.load(Game)
    assert [game.ID for game in games] == ["game-1"]
    assert games[0].players == ("player-1",)


def test_save_and_load_server_config(tmp_path, save_format):
    file_path = tmp_path / "save.dat"
    save = Save(file_path, save_format)
    config = {
        "name": "Configured server",
        "hidden": True,
        "server_hash": "bcrypt-hash",
        "orphan_games_allowed": False,
    }
    save.save_server_config(config)
    save.flush()

    reloaded = Save(file_path, save_format)
    assert reloaded.load_server_config() == config


def test_update_existing_object(tmp_path, save_format):
    file_path = tmp_path / "save.dat"
    save = Save(file_path, save_format)
    player = Player("Alice")
    save.save(player)
    player.name = "Bob"
    save.save(player)
    save.flush()

    reloaded = Save(file_path, save_format)
    players = reloaded.load(Player)
    assert len(players) == 1
    assert players[0].name == "Bob"


def test_no_flush_does_not_persist(tmp_path, save_format):
    file_path = tmp_path / "save.dat"
    save = Save(file_path, save_format)
    save.save(Player("Alice"))
    # No flush

    reloaded = Save(file_path, save_format)
    assert reloaded.load(Player) == []


def test_reset(tmp_path, save_format):
    file_path = tmp_path / "save.dat"
    save = Save(file_path, save_format)
    save.save(Player("Alice"))
    save.flush()
    save.reset()

    reloaded = Save(file_path, save_format)
    assert reloaded.load(Player) == []


def test_load_unsupported_class(tmp_path, save_format):
    save = Save(tmp_path / "save.dat", save_format)
    with pytest.raises(SaveError):
        save.load("Unknown")


def test_incompatible_json_file(tmp_path):
    file_path = tmp_path / "save.json"
    file_path.write_text(json.dumps({"foo": "bar"}), encoding="utf-8")
    with pytest.raises(SaveError):
        Save(file_path, SaveFormat.JSON)


def test_incompatible_sqlite_file(tmp_path):
    import sqlite3

    file_path = tmp_path / "save.db"
    connection = sqlite3.connect(file_path)
    connection.execute("CREATE TABLE wrong (id TEXT)")
    connection.commit()
    connection.close()
    with pytest.raises(SaveError):
        Save(file_path, SaveFormat.SQLITE)


def _chess_template():
    from multiplayer import OptionType
    from multiplayer.game import Option, PlayerFactoryTemplate

    template = PlayerFactoryTemplate("Chess")
    template.add_option(
        Option("Color", OptionType.LIST, choices=["white", "black"], default="%%RANDOM_CHOICE%%"),
        ParameterFamily.STATIC,
        hide=True,
        unicity=True,
    )
    template.add_option(Option("Nick", OptionType.TEXT, default="Player_%%RANDOM_NUMBER%%"), "name")
    return template


def test_save_and_load_factory_template(tmp_path, save_format):
    from multiplayer.game import PlayerFactoryTemplate

    file_path = tmp_path / "save.dat"
    save = Save(file_path, save_format)
    template = _chess_template()
    save.save(template)
    save.flush()

    loaded = Save(file_path, save_format).load(PlayerFactoryTemplate)
    assert len(loaded) == 1
    assert loaded[0].ID == template.ID
    assert loaded[0].to_dict() == template.to_dict()
    assert loaded[0].to_dict()["options"][0]["hide"] is True
    assert loaded[0].to_dict()["options"][1]["default"] == "Player_%%RANDOM_NUMBER%%"


def test_save_and_load_game_with_player_factory(tmp_path, save_format):
    file_path = tmp_path / "save.dat"
    save = Save(file_path, save_format)
    game = Game("Chess")
    game.create_player_factory(_chess_template())
    plain = Game("Plain")
    save.save(game)
    save.save(plain)
    save.flush()

    loaded = {g.ID: g for g in Save(file_path, save_format).load(Game)}
    assert loaded[plain.ID].player_factory is None
    restored = loaded[game.ID].player_factory
    assert restored is not None
    assert restored.to_dict() == game.player_factory.to_dict()
    assert restored.game_id == game.ID


def test_saving_options_or_factories_directly_is_not_supported(tmp_path):
    from multiplayer import OptionType
    from multiplayer.game import Option

    save = Save(tmp_path / "save.json", SaveFormat.JSON)
    game = Game("Chess")
    game.create_player_factory(_chess_template())
    with pytest.raises(SaveError):
        save.save(Option("x", OptionType.TEXT))
    with pytest.raises(SaveError):
        save.save(game.player_factory)


def test_older_save_file_without_templates(tmp_path):
    from multiplayer.game import PlayerFactoryTemplate

    file_path = tmp_path / "old.json"
    game_id = str(uuid.uuid4())
    file_path.write_text(json.dumps({
        "Player": {}, "User": {}, "GameGroup": {},
        "Game": {game_id: {"id": game_id, "name": "Old", "game_state": "pending"}},
    }), encoding="utf-8")
    save = Save(file_path, SaveFormat.JSON)
    assert save.load(PlayerFactoryTemplate) == []
    assert save.load(Game)[0].player_factory is None


def test_inconsistent_saved_template_raises_save_error(tmp_path):
    from multiplayer.game import PlayerFactoryTemplate

    file_path = tmp_path / "bad.json"
    file_path.write_text(json.dumps({
        "Player": {}, "User": {}, "Game": {}, "GameGroup": {},
        "PlayerFactoryTemplate": {"t": {"template_id": "t", "name": "Bad", "options": [
            {"name": "x", "type": "UNKNOWN", "target": "STATIC"}
        ]}},
    }), encoding="utf-8")
    with pytest.raises(SaveError):
        Save(file_path, SaveFormat.JSON).load(PlayerFactoryTemplate)
