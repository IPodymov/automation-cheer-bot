import json
import queue
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cheers_bot.native import HEADER, Host, read_message
from cheers_bot.storage import DEFAULT_PREDICTION, load, save


class BrowserOutput:
    def __init__(self):
        self.messages = queue.Queue()

    def write(self, frame):
        size, = HEADER.unpack_from(frame)
        body = frame[HEADER.size:]
        assert size == len(body)
        self.messages.put(json.loads(body))

    def flush(self):
        pass

    def kinds_until(self, kind):
        kinds = []
        while not kinds or kinds[-1] != kind:
            kinds.append(self.messages.get(timeout=3)["kind"])
        return kinds


class BrowserHostTest(unittest.TestCase):
    def test_browser_can_save_settings_and_manually_start_and_stop(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            output = BrowserOutput()
            host = Host(data, output)
            config = {
                "client_id": "streamer-app",
                "logs_path": directory,
                "battle_tag": "",
                "prediction": DEFAULT_PREDICTION,
            }
            host.handle({"command": "status"})
            self.assertEqual(output.kinds_until("idle"), ["config", "idle"])
            host.handle({"command": "save", "config": config})
            self.assertEqual(output.kinds_until("idle"), ["busy", "log", "idle"])
            self.assertEqual(load(data / "config.json"), config)
            save(data / "oauth.json", {"access_token": "fixture"})
            with patch("cheers_bot.native.Twitch.validate"), patch(
                "cheers_bot.native.run", side_effect=lambda *args, stop: stop.wait(3)
            ) as run:
                host.handle({"command": "start"})
                self.assertEqual(output.kinds_until("running"), ["busy", "running"])
                host.handle({"command": "stop"})
                self.assertEqual(output.kinds_until("idle"), ["log", "idle"])
                run.assert_called_once()

    def test_empty_input_closes_native_connection(self):
        from io import BytesIO

        self.assertIsNone(read_message(BytesIO()))
