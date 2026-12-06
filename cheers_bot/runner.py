import logging
import time

from .hearthstone import PowerReader, Tail, log_files, source_id
from .storage import load, save
from .twitch import OPEN_STATUSES, TwitchError

LOG = logging.getLogger(__name__)
START_WINDOW = 20
RECOVERY_GRACE = 180
IDLE_TIMEOUT = 900


class Predictions:
    def __init__(self, path, twitch, settings):
        self.path = path
        self.twitch = twitch
        self.settings = settings
        self.state = load(path, {"matches": {}})
        self.matches = self.state["matches"]
        self.next_request = 0

    def persist(self):
        save(self.path, self.state)

    @property
    def pending(self):
        return next((record for record in self.matches.values()
                     if record["status"] in {"owned", "sending"}), None)

    def start(self, match, tail):
        if match.id in self.matches:
            return
        if self.pending:
            self.matches[match.id] = {"status": "skipped"}
            self.persist()
            LOG.info("Матч %s пропущен: предыдущий прогноз ещё обрабатывается", match.id[:12])
            return
        latest = self.twitch.predictions()
        if any(item["status"] in OPEN_STATUSES for item in latest):
            self.matches[match.id] = {"status": "skipped"}
            self.persist()
            LOG.info("Матч %s пропущен: на канале уже идёт прогноз", match.id[:12])
            return
        if time.monotonic() - match.observed_at > START_WINDOW:
            return
        record = {
            "status": "sending", "match_id": match.id,
            "broadcaster_id": self.twitch.broadcaster,
            "path": str(tail.path), "source": tail.source, "offset": match.offset,
            "last_activity": time.time(),
        }
        self.matches[match.id] = record
        # Commit before the POST. Sending again could create a second prediction.
        self.persist()
        try:
            prediction = self.twitch.create(self.settings)
        except TwitchError as error:
            if error.status in {401, 429}:
                del self.matches[match.id]
                self.persist()
            elif error.status in {400, 403, 404, 409, 422}:
                record["status"] = "skipped"
                self.persist()
            raise
        record.update(status="owned", prediction_id=prediction["id"])
        by_title = {outcome["title"]: outcome["id"] for outcome in prediction["outcomes"]}
        record["outcome_ids"] = {
            key: by_title.get(self.settings["outcomes"][key]) for key in ("win", "loss")
        }
        if not all(record["outcome_ids"].values()):
            record["result"] = "cancel"
        self.persist()
        LOG.info("Матч %s: открыт прогноз %s", match.id[:12], record["prediction_id"])

    def observe(self, match, fresh):
        record = self.pending
        if not record or record["match_id"] != match.id or record.get("result"):
            return
        result = match.result()
        if result:
            record["result"] = result
            LOG.info("Матч %s: подтверждён результат %s", match.id[:12], result)
            self.persist()
        elif match.disconnected or match.finished or match.has_terminal_state:
            self.interrupt(record)
        elif fresh:
            now = time.time()
            if "interrupted" in record or now - record["last_activity"] >= 5:
                record.pop("interrupted", None)
                record["last_activity"] = now
                self.persist()

    def interrupt(self, record):
        if "interrupted" not in record and not record.get("result"):
            record["interrupted"] = time.time()
            self.persist()

    def expire(self):
        record = self.pending
        if not record or record.get("result"):
            return
        now = time.time()
        if (now - record.get("interrupted", now) >= RECOVERY_GRACE
                or now - record["last_activity"] >= IDLE_TIMEOUT):
            record["result"] = "cancel"
            self.persist()
            LOG.info("Матч %s: подтверждённый итог не получен, отменяем прогноз",
                     record["match_id"][:12])

    def sync(self):
        record = self.pending
        if not record or (record.get("synced") and not record.get("result")):
            return
        if record["broadcaster_id"] != self.twitch.broadcaster:
            raise ValueError("Для восстановления прогноза подключите Twitch-канал, который его создал")
        if record["status"] == "sending":
            latest = self.twitch.predictions()
            current = next((item["id"] for item in latest if item["status"] in OPEN_STATUSES), None)
            LOG.warning("Twitch не подтвердил ID созданного прогноза для матча %s. "
                        "Проверьте панель Twitch вручную. Текущий прогноз: %s",
                        record["match_id"][:12], current or "нет")
            record["status"] = "uncertain"
        else:
            prediction_id = record["prediction_id"]
            predictions = self.twitch.predictions(prediction_id)
            current = next((item for item in predictions if item["id"] == prediction_id), None)
            if current is None or current["status"] not in OPEN_STATUSES:
                record["status"] = "closed"
                LOG.info("Прогноз %s: состояние Twitch %s", prediction_id,
                         current["status"] if current else "не найден")
            elif record.get("result"):
                outcome = record["outcome_ids"].get(record["result"])
                self.twitch.end(prediction_id, outcome)
                record["status"] = "closed"
                LOG.info("Прогноз %s: %s", prediction_id, record["result"])
            else:
                record["synced"] = True
        self.persist()


def newest(files):
    return max(files, key=lambda path: getattr(files[path], "st_birthtime", 0)
               or files[path].st_mtime, default=None)


def run(root, predictions, battle_tag="", stop=None):
    initial = log_files(root)
    history = {source_id(path, stat): stat.st_size for path, stat in initial.items()}
    active = None
    recovery = None
    pending = predictions.pending
    if pending and pending["status"] == "owned":
        pending.pop("synced", None)
        path = next((path for path, stat in initial.items()
                     if source_id(path, stat) == pending["source"]), pending["path"])
        existing_size = history.get(pending["source"], 0)
        recovery = Tail(path, pending["source"], pending["offset"], existing_size, battle_tag)
    LOG.info("Слежу за Power.log в %s", root)
    while stop is None or not stop.is_set():
        files = log_files(root)
        path = newest(files)
        if path is not None:
            stat = files[path]
            source = source_id(path, stat)
            if active is None or (active.path, active.source) != (path, source):
                if active and active.path in files:
                    old_stat = files[active.path]
                    if source_id(active.path, old_stat) == active.source:
                        history[active.source] = old_stat.st_size
                if active and predictions.pending and active.source == predictions.pending["source"]:
                    recovery = active
                if recovery and recovery.source == source:
                    active, recovery = recovery, None
                    active.path = path
                else:
                    active = Tail(path, source, historical_end=history.get(source, 0),
                                  battle_tag=battle_tag)
                LOG.info("Читаю %s", path)

        candidate = None
        for tail in (recovery, active):
            if tail is None:
                continue
            stat = files.get(tail.path)
            if stat is None and tail is recovery:
                try:
                    stat = tail.path.stat()
                except OSError:
                    pass
            pending = predictions.pending
            tracked = pending and pending["source"] == tail.source
            if stat is None or source_id(tail.path, stat) != tail.source:
                if tracked:
                    predictions.interrupt(pending)
                continue
            if stat.st_size < tail.offset:
                if tracked:
                    predictions.interrupt(pending)
                tail.rewind(stat.st_size)
            observed = None
            fresh = False
            try:
                for offset, line in tail.read(stat):
                    before = tail.reader.match
                    live = tail is active and offset >= tail.historical_end
                    accepted = tail.reader.feed(line, offset, live)
                    match = tail.reader.match
                    if match is None:
                        continue
                    if match is not before:
                        if observed and observed.ranked:
                            predictions.observe(observed, fresh)
                        if tracked and match.id != pending["match_id"]:
                            predictions.interrupt(pending)
                        fresh = False
                    if accepted:
                        observed = match
                        fresh |= offset >= tail.historical_end
            except OSError as error:
                LOG.debug("Файл журнала временно недоступен: %s", error)
            if observed and observed.ranked:
                predictions.observe(observed, fresh)
            match = tail.reader.match
            if (tail is active and match and match.live and match.ranked
                    and not match.finished and not match.disconnected and not match.has_terminal_state
                    and time.monotonic() - match.observed_at <= START_WINDOW):
                candidate = match

        pending = predictions.pending
        if pending and (active is None or active.source != pending["source"]):
            predictions.interrupt(pending)
        predictions.expire()
        now = time.monotonic()
        if now >= predictions.next_request:
            try:
                if predictions.twitch.validated_at is None or (
                    now - predictions.twitch.validated_at >= 3600
                ):
                    predictions.twitch.validate()
                predictions.sync()
                if candidate:
                    predictions.start(candidate, active)
            except TwitchError as error:
                LOG.warning("Twitch: %s", error)
                predictions.next_request = now + 5
        if recovery and not predictions.pending:
            recovery = None
        if stop is None:
            time.sleep(0.5)
        else:
            stop.wait(0.5)


def replay(path, settings, battle_tag=""):
    reader = PowerReader(str(path), battle_tag)
    completed = set()
    with path.open("rb") as stream:
        while line := stream.readline():
            before = reader.match
            reader.feed(line.decode("utf-8-sig", errors="replace").rstrip("\r\n"), 0, True)
            match = reader.match
            if before is not match and before and before.started and before.id not in completed:
                print(f"{match.timestamp}  {before.id[:12]}  Отмена: в журнале нет итога")
                completed.add(before.id)
            if not match or not match.ranked or match.id in completed:
                continue
            timestamp = line.split(maxsplit=2)[1].decode("ascii")
            if not match.started:
                title = settings["title"]
                labels = settings["outcomes"]
                print(f"{timestamp}  {match.id[:12]}  Открыть «{title}» "
                      f"[{labels['win']} / {labels['loss']}], {settings['window']} с")
                match.started = True
            if result := match.result():
                label = settings["outcomes"].get(result)
                action = f"Выбрать «{label}» ({result})" if label else "Отменить, вернуть баллы"
                print(f"{timestamp}  {match.id[:12]}  {action}")
                completed.add(match.id)
    if reader.match and reader.match.started and reader.match.id not in completed:
        print(f"Конец файла  {reader.match.id[:12]}  Отмена: в журнале нет итога")
