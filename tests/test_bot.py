import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cheers_bot.hearthstone import PowerReader, Tail, source_id
from cheers_bot.runner import Predictions, run
from cheers_bot.storage import DEFAULT_PREDICTION
from cheers_bot.twitch import TwitchError


def opening(second=1, mode="GT_RANKED"):
    stamp = f"12:00:{second:02d}.0000000"
    lines = [
        "CREATE_GAME",
        "GameEntity EntityID=1",
        "Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=100]",
        "Player EntityID=3 PlayerID=2 GameAccountId=[hi=1 lo=200]",
        "SHOW_ENTITY - Updating Entity=4 CardID=CS2_029",
        "tag=CONTROLLER value=1",
        "tag=ZONE value=HAND",
    ]
    return "".join(f"D {stamp} GameState.DebugPrintPower() - {line}\n" for line in lines) + (
        f"D {stamp} GameState.DebugPrintGame() - GameType={mode}\n"
    )


def event(entity, tag, value, method="GameState"):
    return f"D 12:01:00.0000000 {method}.DebugPrintPower() - TAG_CHANGE Entity={entity} tag={tag} value={value}\n"


def append(path, content):
    with path.open("a", encoding="utf-8") as stream:
        stream.write(content)


class FakeTwitch:
    broadcaster = "channel"

    def __init__(self):
        self.validated_at = time.monotonic()
        self.current = None
        self.created = 0
        self.ended = []
        self.lose_create = False
        self.lose_end = False

    def predictions(self, prediction_id=None):
        if self.current and (not prediction_id or prediction_id == self.current["id"]):
            return [self.current]
        return []

    def create(self, settings):
        self.created += 1
        self.current = {
            "id": str(self.created), "status": "ACTIVE",
            "outcomes": [{"id": key, "title": title}
                         for key, title in reversed(list(settings["outcomes"].items()))],
        }
        if self.lose_create:
            raise TwitchError(None, "timeout")
        return self.current

    def end(self, prediction_id, outcome_id):
        self.ended.append((prediction_id, outcome_id))
        self.current["status"] = "RESOLVED" if outcome_id else "CANCELED"
        if self.lose_end:
            raise TwitchError(None, "timeout")


class BotTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "Power.log"
        self.state = self.root / "state.json"
        self.twitch = FakeTwitch()

    def loop(self, *steps):
        actions = iter(steps)

        def step(_):
            action = next(actions, None)
            if action is None:
                raise KeyboardInterrupt
            action()

        with patch("cheers_bot.runner.time.sleep", side_effect=step):
            with self.assertRaises(KeyboardInterrupt):
                run(self.root, Predictions(self.state, self.twitch, DEFAULT_PREDICTION))

    def test_existing_match_ignored_then_new_match_and_duplicate(self):
        self.path.write_text(opening(), encoding="utf-8")

        def start_new():
            self.assertEqual(self.twitch.created, 0)
            append(self.path, opening(2) + opening(2))

        def win():
            self.assertEqual(self.twitch.created, 1)
            append(self.path, event(2, "PLAYSTATE", "LOST", "PowerTaskList"))
            append(self.path, event(3, "PLAYSTATE", "CONCEDED"))
            append(self.path, event(2, "PLAYSTATE", "WON"))

        self.loop(start_new, win)
        self.assertEqual(self.twitch.ended, [("1", "win")])

    def test_restart_recovers_outcome_and_reconciles_lost_patch(self):
        self.path.touch()
        self.loop(lambda: append(self.path, opening()))
        self.assertEqual(self.twitch.created, 1)
        append(self.path, event(2, "PLAYSTATE", "DISCONNECTED"))
        append(self.path, event(2, "PLAYSTATE", "LOST"))
        self.twitch.lose_end = True
        self.loop()
        self.loop()
        self.assertEqual(self.twitch.created, 1)
        self.assertEqual(self.twitch.ended, [("1", "loss")])

    def test_unknown_create_is_never_repeated_or_settled(self):
        self.path.touch()
        self.twitch.lose_create = True
        self.loop(lambda: append(self.path, opening()))
        append(self.path, event(2, "PLAYSTATE", "WON"))
        self.loop()
        self.assertEqual(self.twitch.created, 1)
        self.assertEqual(self.twitch.ended, [])

    def test_foreign_prediction_skips_match(self):
        self.path.touch()
        self.twitch.current = {"id": "manual", "status": "LOCKED"}
        self.loop(lambda: append(self.path, opening()))
        self.assertEqual(self.twitch.created, 0)
        self.assertEqual(self.twitch.ended, [])

    def test_rotated_log_and_delayed_result_in_original_file(self):
        old = self.root / "old" / "Power.log"
        old.parent.mkdir()
        old.touch()

        def rotate():
            self.path.write_text(opening(2, "GT_CASUAL"), encoding="utf-8")

        self.loop(lambda: append(old, opening()), rotate,
                  lambda: append(old, event(2, "PLAYSTATE", "TIED")))
        self.assertEqual(self.twitch.ended, [("1", None)])

    def test_replaced_log_at_same_path_starts_new_prediction(self):
        self.path.write_text(opening(), encoding="utf-8")

        def replace_log():
            replacement = self.root / "replacement.log"
            replacement.write_text(opening(2), encoding="utf-8")
            replacement.replace(self.path)

        self.loop(replace_log, lambda: append(self.path, event(2, "PLAYSTATE", "WON")))
        self.assertEqual(self.twitch.created, 1)
        self.assertEqual(self.twitch.ended, [("1", "win")])

    def test_missing_result_cancels_only_after_grace(self):
        self.path.touch()
        predictions = Predictions(self.state, self.twitch, DEFAULT_PREDICTION)
        stat = self.path.stat()
        tail = Tail(self.path, source_id(self.path, stat))
        reader = PowerReader(tail.source)
        for line in opening().splitlines():
            reader.feed(line, 0, True)
        predictions.start(reader.match, tail)
        reader.feed(event(2, "PLAYSTATE", "DISCONNECTED").strip(), 0, True)
        predictions.observe(reader.match, True)
        predictions.expire()
        predictions.sync()
        self.assertEqual(self.twitch.ended, [])
        with patch("cheers_bot.runner.time.time", return_value=time.time() + 181):
            predictions.expire()
        predictions.sync()
        self.assertEqual(self.twitch.ended, [("1", None)])

    def test_concession_requires_authoritative_end(self):
        for entity, expected in [(2, "loss"), (3, "win")]:
            with self.subTest(entity=entity):
                reader = PowerReader("test")
                for line in opening().splitlines():
                    reader.feed(line, 0, True)
                reader.feed(event(entity, "PLAYSTATE", "CONCEDED").strip(), 0, True)
                self.assertIsNone(reader.match.result())
                reader.feed(event("GameEntity", "STEP", "FINAL_GAMEOVER").strip(), 0, True)
                self.assertEqual(reader.match.result(), expected)

    def test_battle_tag_identifies_early_concession_before_cards_are_shown(self):
        reader = PowerReader("test", "Streamer#1234")
        for line in opening().splitlines():
            if not any(fragment in line for fragment in ("SHOW_ENTITY", "tag=")):
                reader.feed(line, 0, True)
        reader.feed("D 12:00:01.0000000 GameState.DebugPrintGame() - "
                    "PlayerID=1, PlayerName=Streamer#1234", 0, True)
        reader.feed(event(2, "PLAYSTATE", "CONCEDED").strip(), 0, True)
        reader.feed(event("GameEntity", "STEP", "FINAL_GAMEOVER").strip(), 0, True)
        self.assertEqual(reader.match.result(), "loss")


if __name__ == "__main__":
    unittest.main()
