const oauth = "https://id.twitch.tv/oauth2";
const endpoint = "https://api.twitch.tv/helix/predictions";
const scope = "channel:manage:predictions";

export function sleep(ms, signal) {
  return new Promise(resolve => {
    function finish() {
      clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    }
    const timer = setTimeout(finish, ms);
    signal.addEventListener("abort", finish, { once: true });
    if (signal.aborted) finish();
  });
}

async function request(url, options = {}) {
  const response = await fetch(url, {
    ...options, credentials: "omit", redirect: "error", signal: AbortSignal.timeout(8000),
  });
  const body = await response.json();
  if (!response.ok) {
    const message = url.startsWith(oauth) ? `Ошибка авторизации Twitch (${response.status})` : body.message;
    throw Object.assign(new Error(message || "Ошибка Twitch"), { status: response.status, code: body.message });
  }
  return body;
}

export class Twitch {
  constructor(clientId) {
    this.clientId = clientId;
  }

  post(path, values) {
    return request(oauth + path, {
      method: "POST",
      body: new URLSearchParams({ client_id: this.clientId, ...values }),
    });
  }

  async authorize(showCode, signal) {
    const device = await this.post("/device", { scopes: scope });
    if (signal.aborted) return;
    showCode(device.user_code);
    const deadline = Date.now() + device.expires_in * 1000;
    let interval = device.interval * 1000;
    while (Date.now() < deadline) {
      await sleep(Math.min(interval, deadline - Date.now()), signal);
      if (signal.aborted) return;
      if (Date.now() >= deadline) break;
      try {
        this.token = await this.post("/token", {
          device_code: device.device_code, scopes: scope,
          grant_type: "urn:ietf:params:oauth:grant-type:device_code",
        });
        await this.validate();
        await this.store();
        return;
      } catch (error) {
        if (error.code === "slow_down") interval += 5000;
        else if (error.code !== "authorization_pending") throw error;
      }
    }
    throw new Error("Срок действия кода Twitch истёк.");
  }

  store() {
    return chrome.storage.local.set({ twitchToken: { clientId: this.clientId, token: this.token } });
  }

  async connect() {
    const { twitchToken } = await chrome.storage.local.get("twitchToken");
    if (twitchToken?.clientId !== this.clientId) throw new Error("Сначала подключите Twitch.");
    this.token = twitchToken.token;
    await this.validate();
  }

  async validate() {
    const check = () => request(oauth + "/validate", {
      headers: { Authorization: "OAuth " + this.token.access_token },
    });
    let identity;
    try {
      identity = await check();
    } catch (error) {
      if (error.status !== 401) throw error;
      this.token = await this.post("/token", {
        grant_type: "refresh_token", refresh_token: this.token.refresh_token,
      });
      await this.store();
      identity = await check();
    }
    if (identity.client_id !== this.clientId || !identity.scopes.includes(scope) ||
        (this.user && identity.user_id !== this.user.user_id)) {
      throw new Error("Подключите Twitch повторно с правом управления прогнозами.");
    }
    this.user = identity;
    this.validatedAt = Date.now();
  }

  async helix(method, id, fields) {
    if (!this.validatedAt || Date.now() - this.validatedAt >= 3600000) await this.validate();
    const broadcaster_id = this.user.user_id;
    const query = new URLSearchParams({ broadcaster_id, first: "1" });
    if (id) query.set("id", id);
    try {
      const { data } = await request(method === "GET" ? endpoint + "?" + query : endpoint, {
        method,
        headers: {
          "Client-Id": this.clientId, Authorization: "Bearer " + this.token.access_token,
          ...(fields && { "Content-Type": "application/json" }),
        },
        body: fields && JSON.stringify({ broadcaster_id, ...fields }),
      });
      return data;
    } catch (error) {
      if (error.status === 401) this.validatedAt = 0;
      throw error;
    }
  }
}
