"""Chrome/Edge Native Messaging host for the local streamer controls."""
import argparse
import json
import logging
import os
import struct
import sys
import threading
from pathlib import Path

from .runner import Predictions, run
from .storage import DEFAULT_PREDICTION, exclusive, load, save, validate_prediction
from .twitch import Twitch, TwitchError

HOST_NAME = "com.automation_cheers.bot"
HEADER = struct.Struct("=I")
MAX_REQUEST = 64 * 1024


def read_message(stream):
    header = stream.read(HEADER.size)
    if not header:
        return None
    size, = HEADER.unpack(header)
    if not 0 < size <= MAX_REQUEST:
        raise ValueError("Недопустимый размер сообщения")
    body = stream.read(size)
    if len(body) != size:
        raise ValueError("Неполное сообщение")
    message = json.loads(body)
    if not isinstance(message, dict):
        raise ValueError("Ожидался объект JSON")
    return message


def validate_config(config):
    clean = {key: config[key].strip() for key in ("client_id", "logs_path", "battle_tag")}
    clean["logs_path"] = clean["logs_path"].strip('"').strip()
    if not clean["client_id"] or not clean["logs_path"]:
        raise ValueError("Укажите Twitch Client ID и путь к журналам")
    clean["prediction"] = validate_prediction(config["prediction"])
    return clean


class BrowserLog(logging.Handler):
    def __init__(self, send):
        super().__init__(logging.INFO)
        self.send = send

    def emit(self, record):
        self.send("log", text=self.format(record))


class Host:
    def __init__(self, data_dir, output):
        self.data_dir = data_dir
        self.config_path = data_dir / "config.json"
        self.token_path = data_dir / "oauth.json"
        self.output = output
        self.write_lock = threading.Lock()
        self.worker_lock = threading.Lock()
        self.stop = threading.Event()
        self.worker = None
        self.closed = False

    def send(self, kind, **fields):
        body = json.dumps({"kind": kind, **fields}, ensure_ascii=False).encode("utf-8")
        with self.write_lock:
            if self.closed:
                return
            try:
                self.output.write(HEADER.pack(len(body)) + body)
                self.output.flush()
            except OSError:
                self.closed = True
                self.stop.set()

    def handle(self, message):
        command = message.get("command")
        with self.worker_lock:
            self.dispatch(command, message)

    def dispatch(self, command, message):
        if command == "stop":
            self.stop.set()
            return
        if self.worker is not None:
            self.send("log", text="Дождитесь завершения текущей операции.")
            return
        if command == "status":
            self.send("config", config=load(self.config_path, {"prediction": DEFAULT_PREDICTION}))
            self.send("idle")
            return
        if command not in {"save", "authorize", "start"}:
            raise ValueError("Неизвестная команда")
        self.stop.clear()
        self.send("busy", command=command)
        self.worker = threading.Thread(target=self.execute, args=(command, message), daemon=True)
        self.worker.start()

    def execute(self, command, message):
        try:
            with exclusive(self.data_dir):
                if command == "save":
                    config = validate_config(message["config"])
                    save(self.config_path, config)
                    self.send("log", text="Настройки сохранены.")
                    return

                config = validate_config(load(self.config_path, {}))
                twitch = Twitch(config["client_id"], self.token_path)
                if command == "authorize":
                    twitch.authorize(lambda code: self.send("code", code=code), stop=self.stop)
                    if not self.stop.is_set():
                        self.send("log", text=f"Подключён канал {twitch.login}.")
                    return

                root = Path(os.path.expandvars(config["logs_path"])).expanduser().resolve()
                if not root.is_dir() and not (root.name.lower() == "power.log" and root.is_file()):
                    raise ValueError("Укажите существующую папку Logs или файл Power.log.")
                if not twitch.token:
                    raise ValueError("Сначала подключите Twitch.")
                twitch.validate()
                predictions = Predictions(self.data_dir / "state.json", twitch, config["prediction"])
                if predictions.pending and predictions.pending["broadcaster_id"] != twitch.broadcaster:
                    raise ValueError("Подключите канал, который создал незавершённый прогноз.")
                if not self.stop.is_set():
                    self.send("running", login=twitch.login)
                    run(root, predictions, config["battle_tag"], stop=self.stop)
                    self.send("log", text="Бот остановлен.")
        except (ValueError, KeyError, TypeError, OSError, TwitchError) as error:
            message = str(error)
            if isinstance(error, (KeyError, TypeError)):
                message = "Проверьте настройки и подключение Twitch."
            elif isinstance(error, TwitchError) and error.status in {400, 401, 403}:
                message = f"{error}. Проверьте Client ID и нажмите «Подключить Twitch» снова."
            self.send("error", text=message)
        finally:
            with self.worker_lock:
                self.worker = None
                self.send("idle")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("browser_args", nargs="*")
    args, _ = parser.parse_known_args()
    host = Host(args.data_dir.resolve(), sys.stdout.buffer)
    logger = logging.getLogger("cheers_bot.runner")
    logger.addHandler(BrowserLog(host.send))
    logger.setLevel(logging.INFO)
    try:
        while (message := read_message(sys.stdin.buffer)) is not None:
            host.handle(message)
    except (ValueError, OSError, struct.error) as error:
        host.send("error", text=str(error))
    finally:
        host.stop.set()
        worker = host.worker
        if worker:
            worker.join(timeout=10)


if __name__ == "__main__":
    main()
