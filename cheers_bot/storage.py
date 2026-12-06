import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager, closing
from pathlib import Path

DEFAULT_PREDICTION = {
    "title": "Выиграю эту партию?",
    "outcomes": {"win": "Да", "loss": "Нет"},
    "window": 60,
}


def load(path, default=None):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8-sig"))
    return default


def save(path, value):
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            with stream:
                json.dump(value, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def exclusive(data_dir):
    data_dir.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(data_dir / "instance.db", timeout=0)) as connection:
        try:
            connection.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as error:
            raise ValueError("Каталог данных уже используется или недоступен") from error
        yield


def validate_prediction(prediction):
    title, outcomes, window = (
        prediction["title"], prediction["outcomes"], prediction["window"]
    )
    if not isinstance(title, str) or not title.strip() or len(title) > 45:
        raise ValueError("Вопрос должен содержать от 1 до 45 символов")
    labels = [outcomes[key] for key in ("win", "loss")]
    if any(not isinstance(label, str) or not label.strip() or len(label) > 25
           for label in labels):
        raise ValueError("Подписи должны содержать от 1 до 25 символов")
    if labels[0].strip().casefold() == labels[1].strip().casefold():
        raise ValueError("Подписи вариантов должны различаться")
    if type(window) is not int or not 1 <= window <= 1800:
        raise ValueError("Окно должно составлять от 1 до 1800 секунд")
    return prediction
