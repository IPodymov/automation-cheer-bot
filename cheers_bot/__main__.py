import argparse
import logging
import os
from pathlib import Path

from .runner import Predictions, replay, run
from .storage import DEFAULT_PREDICTION, exclusive, load, save, validate_prediction
from .twitch import Twitch, TwitchError


def ask(label, default=""):
    suffix = f" [{default}]" if default else ""
    return input(f"{label}{suffix}: ").strip() or default


def setup(data_dir, config, reauth):
    client_id = ask("Client ID публичного приложения Twitch", config.get("client_id", ""))
    if not client_id:
        raise ValueError("Укажите Client ID")
    logs_path = ask("Путь к папке Logs или Power.log", config.get("logs_path", "")).strip('"')
    if not logs_path:
        raise ValueError("Укажите путь к журналам Hearthstone")
    battle_tag = ask("BattleTag стримера (необязательно, «-» для сброса)",
                     config.get("battle_tag", ""))
    current = config.get("prediction", DEFAULT_PREDICTION)
    prediction = validate_prediction({
        "title": ask("Вопрос", current["title"]),
        "outcomes": {
            "win": ask("Подпись варианта для победы", current["outcomes"]["win"]),
            "loss": ask("Подпись варианта для поражения", current["outcomes"]["loss"]),
        },
        "window": int(ask("Время приёма прогнозов в секундах", str(current["window"]))),
    })
    config = {"client_id": client_id, "logs_path": logs_path, "prediction": prediction,
              "battle_tag": "" if battle_tag == "-" else battle_tag}
    save(data_dir / "config.json", config)
    twitch = Twitch(client_id, data_dir / "oauth.json")
    if twitch.token and not reauth:
        try:
            twitch.validate()
        except TwitchError as error:
            if error.status not in {400, 401, 403}:
                raise
            twitch.authorize()
    else:
        twitch.authorize()
    print(f"Подключён канал {twitch.login}. Настройки сохранены.")
    return config, twitch


def main():
    parser = argparse.ArgumentParser(description="Прогнозы Twitch для рейтингового Hearthstone")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="Следить за матчами и управлять прогнозами")
    settings = sub.add_parser("setup", help="Изменить настройки и подключить Twitch")
    settings.add_argument("--reauth", action="store_true")
    offline = sub.add_parser("replay", help="Проверить сохранённый Power.log без Twitch")
    offline.add_argument("path", type=Path)
    offline.add_argument("--config", type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    data_dir = args.data_dir.resolve()
    try:
        if args.command == "replay":
            config = load(args.config or data_dir / "config.json", {})
            replay(args.path, validate_prediction(config.get("prediction", DEFAULT_PREDICTION)),
                   config.get("battle_tag", ""))
            return 0
        with exclusive(data_dir):
            config = load(data_dir / "config.json", {})
            if args.command == "setup":
                setup(data_dir, config, args.reauth)
                return 0
            token_path = data_dir / "oauth.json"
            if not config or not token_path.exists():
                config, twitch = setup(data_dir, config, False)
            else:
                twitch = Twitch(config["client_id"], token_path)
            prediction = validate_prediction(config["prediction"])
            root = Path(os.path.expandvars(config["logs_path"])).expanduser().resolve()
            if root.name.lower() != "power.log" and not root.is_dir():
                raise ValueError(f"Папка журналов не найдена: {root}")
            run(root, Predictions(data_dir / "state.json", twitch, prediction),
                config.get("battle_tag", ""))
    except KeyboardInterrupt:
        print("Бот остановлен.")
    except (ValueError, KeyError, OSError, EOFError, TwitchError) as error:
        logging.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
