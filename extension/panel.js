const form = document.querySelector("#settings");
const fields = document.querySelector("#fields");
const status = document.querySelector("#status");
const device = document.querySelector("#device");
const code = document.querySelector("#code");
const events = document.querySelector("#events");
const authorize = document.querySelector("#authorize");
const start = document.querySelector("#start");
const stop = document.querySelector("#stop");
const retry = document.querySelector("#retry");
let port;
let dirty = false;
let operation;

function controls(ready, stoppable = false) {
  fields.disabled = !ready;
  authorize.disabled = !ready || dirty;
  start.disabled = !ready || dirty;
  stop.disabled = !stoppable;
}

function log(text) {
  const item = document.createElement("li");
  item.textContent = text;
  events.prepend(item);
  if (events.children.length > 50) events.lastElementChild.remove();
}

function loadConfig(config) {
  const { prediction } = config;
  const values = {
    clientId: config.client_id ?? "",
    logsPath: config.logs_path ?? "",
    battleTag: config.battle_tag ?? "",
    title: prediction.title,
    win: prediction.outcomes.win,
    loss: prediction.outcomes.loss,
    window: prediction.window,
  };
  if (!dirty) {
    for (const [name, value] of Object.entries(values)) {
      form.elements.namedItem(name).value = value;
    }
  }
}

function receive(message) {
  switch (message.kind) {
    case "config":
      loadConfig(message.config);
      break;
    case "busy":
      operation = message.command;
      break;
    case "running":
      status.textContent = `Бот запущен · ${message.login}`;
      break;
    case "code":
      code.textContent = message.code;
      device.hidden = false;
      break;
    case "error":
      if (operation === "save") dirty = true;
      log(message.text);
      break;
    case "log":
      log(message.text);
      break;
    case "idle":
      operation = undefined;
      device.hidden = true;
      status.textContent = dirty ? "Сохраните изменения перед запуском." : "Бот остановлен";
      controls(true);
      break;
  }
}

function connect() {
  retry.hidden = true;
  port = chrome.runtime.connectNative("com.automation_cheers.bot");
  port.onMessage.addListener(receive);
  port.onDisconnect.addListener(() => {
    const error = chrome.runtime.lastError?.message;
    if (error) log(error);
    port = undefined;
    controls(false);
    device.hidden = true;
    retry.hidden = false;
    status.textContent = "Локальный помощник отключён. Проверьте его установку.";
  });
  port.postMessage({ command: "status" });
}

function send(command, config) {
  controls(false, command === "start" || command === "authorize");
  status.textContent = {
    save: "Сохранение настроек…",
    authorize: "Авторизация Twitch…",
    start: "Запуск бота…",
    stop: "Остановка…",
  }[command];
  port.postMessage({ command, config });
}

form.addEventListener("input", () => {
  dirty = true;
  status.textContent = "Сохраните изменения перед запуском.";
  controls(true);
});
form.addEventListener("submit", (event) => {
  event.preventDefault();
  const values = Object.fromEntries(new FormData(form));
  dirty = false;
  send("save", {
    client_id: values.clientId,
    logs_path: values.logsPath,
    battle_tag: values.battleTag,
    prediction: { title: values.title.trim(), outcomes: {
      win: values.win.trim(), loss: values.loss.trim(),
    }, window: Number(values.window) },
  });
});
authorize.addEventListener("click", () => send("authorize"));
start.addEventListener("click", () => send("start"));
stop.addEventListener("click", () => send("stop"));
retry.addEventListener("click", connect);
connect();
