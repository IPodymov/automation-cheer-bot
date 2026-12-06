import time
import webbrowser

import requests

from .storage import load, save

OAUTH = "https://id.twitch.tv/oauth2"
PREDICTIONS = "https://api.twitch.tv/helix/predictions"
SCOPE = "channel:manage:predictions"
OPEN_STATUSES = {"ACTIVE", "LOCKED"}


class TwitchError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def request(method, url, **kwargs):
    try:
        response = requests.request(method, url, timeout=(3, 5), allow_redirects=False, **kwargs)
    except requests.RequestException as error:
        raise TwitchError(None, "Нет ответа от Twitch") from error
    try:
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError()
    except ValueError as error:
        raise TwitchError(None, "Неожиданный ответ Twitch") from error
    if not 200 <= response.status_code < 300:
        message = data.get("message", "Ошибка Twitch")
        # Print server messages only for Helix; OAuth errors can contain credentials.
        if url.startswith(OAUTH) and message not in {"authorization_pending", "slow_down"}:
            message = "Ошибка OAuth Twitch"
        raise TwitchError(response.status_code, message)
    return data


class Twitch:
    def __init__(self, client_id, token_path):
        self.client_id = client_id
        self.token_path = token_path
        self.token = load(token_path, {})
        self.broadcaster = None
        self.login = None
        self.validated_at = None

    def authorize(self, on_code=None, stop=None):
        params = {"client_id": self.client_id, "scopes": SCOPE}
        device = request("POST", OAUTH + "/device", data=params)
        if on_code is None:
            print(f"Откройте {device['verification_uri']} и введите код {device['user_code']}.")
            webbrowser.open(device["verification_uri"])
        else:
            on_code(device["user_code"])
        deadline = time.monotonic() + device["expires_in"]
        interval = device["interval"]
        while time.monotonic() < deadline:
            delay = min(interval, max(0, deadline - time.monotonic()))
            if stop is None:
                time.sleep(delay)
            elif stop.wait(delay):
                return
            if time.monotonic() >= deadline:
                break
            try:
                self.token = request("POST", OAUTH + "/token", data={
                    **params,
                    "device_code": device["device_code"],
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                })
            except TwitchError as error:
                if str(error) == "slow_down":
                    interval += 5
                elif str(error) != "authorization_pending" and error.status is not None:
                    raise
            else:
                self.validate()
                save(self.token_path, self.token)
                return
        raise TwitchError(None, "Код OAuth истёк. Повторите настройку.")

    def refresh(self):
        try:
            token = request("POST", OAUTH + "/token", data={
                "client_id": self.client_id,
                "grant_type": "refresh_token",
                "refresh_token": self.token["refresh_token"],
            })
        except TwitchError as error:
            if error.status in {400, 401, 403}:
                raise TwitchError(error.status, "Повторите подключение командой setup --reauth") from error
            raise
        self.token = token
        save(self.token_path, token)

    def validate(self):
        def fetch():
            return request("GET", OAUTH + "/validate", headers={
                "Authorization": "OAuth " + self.token["access_token"],
            })

        try:
            identity = fetch()
        except TwitchError as error:
            if error.status != 401:
                raise
            self.refresh()
            identity = fetch()
        if identity["client_id"] != self.client_id or SCOPE not in identity.get("scopes", []):
            raise TwitchError(403, "Токен не подходит. Выполните setup --reauth")
        user_id = identity["user_id"]
        if self.broadcaster is not None and user_id != self.broadcaster:
            raise TwitchError(403, "Пользователь Twitch изменился")
        self.broadcaster = user_id
        self.login = identity["login"]
        self.validated_at = time.monotonic()

    def helix(self, method, **kwargs):
        if self.validated_at is None or time.monotonic() - self.validated_at >= 3600:
            self.validate()
        try:
            return request(method, PREDICTIONS, headers={
                "Client-Id": self.client_id,
                "Authorization": "Bearer " + self.token["access_token"],
            }, **kwargs)["data"]
        except TwitchError as error:
            if error.status == 401:
                self.validated_at = None
            raise

    def predictions(self, prediction_id=None):
        params = {"broadcaster_id": self.broadcaster, "first": 1}
        if prediction_id:
            params["id"] = prediction_id
        return self.helix("GET", params=params)

    def create(self, settings):
        return self.helix("POST", json={
            "broadcaster_id": self.broadcaster,
            "title": settings["title"],
            "outcomes": [{"title": settings["outcomes"][key]} for key in ("win", "loss")],
            "prediction_window": settings["window"],
        })[0]

    def end(self, prediction_id, outcome_id):
        body = {
            "broadcaster_id": self.broadcaster,
            "id": prediction_id,
            "status": "RESOLVED" if outcome_id else "CANCELED",
        }
        if outcome_id:
            body["winning_outcome_id"] = outcome_id
        self.helix("PATCH", json=body)
