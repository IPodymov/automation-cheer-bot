import hashlib
import logging
import os
from pathlib import Path
import time

from hearthstone.enums import GameTag, GameType, PlayState, State, Step
from hslog.exceptions import ParsingError
from hslog.export import FriendlyPlayerExporter
from hslog.packets import CreateGame, TagChange
from hslog.parser import LogParser
from hslog.tokens import POWERLOG_LINE_RE, TIMESTAMP_RE

LOG = logging.getLogger(__name__)
TERMINAL = {PlayState.WON, PlayState.LOST, PlayState.TIED}


class Match:
    def __init__(self, source, offset, timestamp, live, battle_tag):
        fingerprint = f"{source}\n{timestamp}"
        self.id = hashlib.sha256(fingerprint.encode()).hexdigest()
        self.offset = offset
        self.timestamp = timestamp
        self.live = live
        self.battle_tag = battle_tag.casefold()
        self.observed_at = time.monotonic()
        self.parser = LogParser()
        self.states = []
        self.finished = False
        self.friendly = None
        self.started = False

    @property
    def tree(self):
        return self.parser.games[0]

    @property
    def ranked(self):
        return (
                self.parser.game_meta.get("GameType") == GameType.GT_RANKED
                and not self.tree.spectator_mode
        )

    def feed(self, line):
        packet = self.parser.read_line(line)
        if not isinstance(packet, TagChange):
            return
        if packet.tag == GameTag.PLAYSTATE:
            self.states.append((packet.entity, packet.value))
        elif packet.entity == 1 and (
                (packet.tag == GameTag.STEP and packet.value == Step.FINAL_GAMEOVER)
                or (packet.tag == GameTag.STATE and packet.value == State.COMPLETE)
        ):
            self.finished = True

    @property
    def has_terminal_state(self):
        return any(state in TERMINAL for _, state in self.states)

    def player_states(self):
        game = next((packet for packet in self.tree if isinstance(packet, CreateGame)), None)
        if not game or len(game.players) != 2:
            return {}, set()
        by_entity = {player.entity.entity_id: player.player_id for player in game.players}
        by_player = {}
        for entity, state in self.states:
            player_id = by_entity.get(entity) if isinstance(entity, int) else getattr(
                entity, "player_id", None
            ) or by_entity.get(getattr(entity, "entity_id", None))
            if player_id in by_entity.values():
                by_player[player_id] = state
        return by_player, set(by_entity.values())

    def result(self):
        if not self.finished and not self.has_terminal_state:
            return None
        # Resolve references after parsing, since hslog can learn names later.
        by_player, players = self.player_states()
        if PlayState.TIED in by_player.values():
            return "cancel"
        if self.friendly is None:
            try:
                self.friendly = FriendlyPlayerExporter(self.tree).export()
            except (TypeError, ValueError, KeyError):
                pass
        if self.friendly is None and self.battle_tag:
            game = next((packet for packet in self.tree if isinstance(packet, CreateGame)), None)
            if game:
                matching_players = [player.player_id for player in game.players
                                    if (player.entity.name or "").casefold() == self.battle_tag]
                if len(matching_players) == 1:
                    self.friendly = matching_players[0]
        if self.friendly not in players:
            return None
        local = by_player.get(self.friendly)
        opponent = next((state for player, state in by_player.items()
                         if player != self.friendly), None)
        loss_states = {PlayState.LOST}
        if self.finished:
            loss_states.add(PlayState.CONCEDED)
        win = local == PlayState.WON or opponent in loss_states
        loss = opponent == PlayState.WON or local in loss_states
        if win and loss:
            return "cancel"
        if win or loss:
            return "win" if win else "loss"
        return None

    @property
    def disconnected(self):
        if not any(state == PlayState.DISCONNECTED for _, state in self.states):
            return False
        by_player, _ = self.player_states()
        return PlayState.DISCONNECTED in by_player.values()


class PowerReader:
    def __init__(self, source, battle_tag=""):
        self.source = source
        self.battle_tag = battle_tag
        self.match = None
        self.spectating = None

    def feed(self, line, offset, live):
        match = TIMESTAMP_RE.match(line)
        if not match:
            return
        timestamp, body = match.group(2, 3)
        method = POWERLOG_LINE_RE.match(body)
        if method and not method.group(1).startswith("GameState."):
            return
        if method and method.group(1) == "GameState.DebugPrintPower" and (
                method.group(2).strip() == "CREATE_GAME"
        ):
            if self.match and self.match.timestamp == timestamp:
                return
            self.match = Match(self.source, offset, timestamp, live, self.battle_tag)
            if self.spectating:
                self.match.parser.read_line(self.spectating)
        elif body.startswith("=================="):
            if "Start Spectator" in body or "Begin Spectating" in body:
                self.spectating = line
            elif "End Spectator" in body:
                self.spectating = None
        if self.match is None:
            return
        try:
            self.match.feed(line)
        except (ParsingError, ValueError, AssertionError, NotImplementedError, KeyError) as error:
            LOG.debug("Строка Power.log пропущена (%s), байт %s", type(error).__name__, offset)
        return True


def source_id(path, stat):
    birth = getattr(stat, "st_birthtime", 0)
    return f"{stat.st_dev}:{stat.st_ino}:{birth}:{'' if stat.st_ino else path}"


def log_files(root):
    paths = [root] if root.name.lower() == "power.log" else root.glob("**/Power.log")
    found = {}
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            continue
        if path.is_file():
            found[path] = stat
    return found


class Tail:
    def __init__(self, path, source, offset=0, historical_end=0, battle_tag=""):
        self.path = Path(path)
        self.source = source
        self.offset = offset
        self.historical_end = historical_end
        self.battle_tag = battle_tag
        self.reader = PowerReader(source, battle_tag)
        self.anchor = b""

    def rewind(self, size):
        self.reader = PowerReader(self.source, self.battle_tag)
        self.offset = 0
        self.anchor = b""
        self.historical_end = size

    def read(self, stat):
        if source_id(self.path, stat) != self.source or stat.st_size < self.offset:
            return
        with self.path.open("rb") as stream:
            if source_id(self.path, os.fstat(stream.fileno())) != self.source:
                return
            if self.anchor:
                stream.seek(self.offset - len(self.anchor))
                if stream.read(len(self.anchor)) != self.anchor:
                    # An in-place rewrite may contain old events. Treat its prefix as history.
                    self.rewind(stat.st_size)
            stream.seek(self.offset)
            while self.offset < stat.st_size:
                line = stream.readline()
                if not line.endswith(b"\n"):
                    break
                offset = self.offset
                self.offset = stream.tell()
                self.anchor = line[-128:]
                yield offset, line.decode("utf-8-sig", errors="replace").rstrip("\r\n")
