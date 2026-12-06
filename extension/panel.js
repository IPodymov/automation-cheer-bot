import { runBot } from "./bot.mjs";
import { Twitch } from "./twitch.mjs";

const form = document.querySelector("#settings");
const fields = document.querySelector("#fields");
const status = document.querySelector("#status");
const device = document.querySelector("#device");
const code = document.querySelector("#code");
const events = document.querySelector("#events");
const authorize = document.querySelector("#authorize");
const start = document.querySelector("#start");
const stop = document.querySelector("#stop");
const choose = document.querySelector("#choose");
const folder = document.querySelector("#folder");
let directory;
let operation;

function log(text) {
  const item = document.createElement("li");
  item.textContent = text;
  events.prepend(item);
  if (events.children.length > 50) events.lastElementChild.remove();
}

function controls(busy, cancellable = false) {
  fields.disabled = busy;
  authorize.disabled = busy;
  start.disabled = busy;
  stop.disabled = !cancellable;
}

const database = new Promise((resolve, reject) => {
  const request = indexedDB.open("cheers-local", 1);
  request.onupgradeneeded = () => request.result.createObjectStore("files");
  request.onsuccess = () => resolve(request.result);
  request.onerror = () => reject(request.error);
});

async function savedFolder(handle) {
  const db = await database;
  return new Promise((resolve, reject) => {
    const transaction = db.transaction("files", handle ? "readwrite" : "readonly");
    const store = transaction.objectStore("files");
    const request = handle ? store.put(handle, "logs") : store.get("logs");
    transaction.oncomplete = () => resolve(request.result);
    transaction.onabort = () => reject(transaction.error);
  });
}

function settings() {
  const values = Object.fromEntries(new FormData(form));
  for (const name of ["clientId", "battleTag", "title", "win", "loss"]) values[name] = values[name].trim();
  values.window = Number(values.window);
  if (!values.clientId || !values.title || !values.win || !values.loss ||
      values.win.toLowerCase() === values.loss.toLowerCase()) {
    throw new Error("Укажите Client ID, вопрос и две разные подписи.");
  }
  return values;
}

async function act(message, task, cancellable = false) {
  if (operation) return;
  const controller = new AbortController();
  operation = controller;
  controls(true, cancellable);
  status.textContent = message;
  try {
    await navigator.locks.request("cheers-session", { ifAvailable: true }, async lock => {
      if (!lock) throw new Error("Закройте другую панель расширения или остановите бот в ней.");
      await task(controller.signal);
    });
  } catch (error) {
    status.textContent = error.message;
    log(error.message);
  } finally {
    device.hidden = true;
    operation = undefined;
    controls(false);
  }
}

function validatedSettings() {
  if (!form.reportValidity()) return;
  try {
    return settings();
  } catch (error) {
    status.textContent = error.message;
  }
}

choose.addEventListener("click", async () => {
  choose.disabled = true;
  try {
    const selected = await showDirectoryPicker({ id: "hearthstone-logs", mode: "read" });
    await savedFolder(selected);
    directory = selected;
    folder.textContent = directory.name;
  } catch (error) {
    if (error.name !== "AbortError") log(error.message);
  } finally {
    choose.disabled = false;
  }
});
form.addEventListener("submit", event => {
  event.preventDefault();
  const values = validatedSettings();
  if (values) act("Сохраняю настройки…", async () => {
    await chrome.storage.local.set({ settings: values });
    status.textContent = "Настройки сохранены.";
  });
});
authorize.addEventListener("click", () => {
  const values = validatedSettings();
  if (values) act("Авторизация Twitch…", async signal => {
    await chrome.storage.local.set({ settings: values });
    const twitch = new Twitch(values.clientId);
    await twitch.authorize(userCode => {
      code.textContent = userCode;
      device.hidden = false;
    }, signal);
    status.textContent = signal.aborted ? "Авторизация остановлена." : `Подключён канал ${twitch.user.login}.`;
  }, true);
});
start.addEventListener("click", async () => {
  const values = validatedSettings();
  if (!values) return;
  if (!directory) {
    status.textContent = "Выберите папку Logs.";
    return;
  }
  // Request the directory permission while the Start click still grants user activation.
  let permission;
  try {
    permission = directory.requestPermission({ mode: "read" });
  } catch (error) {
    status.textContent = error.message;
    return;
  }
  await act("Запуск бота…", async signal => {
    if (await permission !== "granted") throw new Error("Разрешите чтение папки Logs.");
    if (signal.aborted) return;
    await chrome.storage.local.set({ settings: values });
    const twitch = new Twitch(values.clientId);
    await twitch.connect();
    if (!signal.aborted) await runBot({
      directory, settings: values, twitch, signal, log,
      ready: () => { status.textContent = `Бот запущен · ${twitch.user.login}`; },
    });
    status.textContent = "Бот остановлен.";
  }, true);
});
stop.addEventListener("click", () => {
  status.textContent = "Остановка…";
  stop.disabled = true;
  operation?.abort();
});

try {
  const { settings: values } = await chrome.storage.local.get({
    settings: { clientId: "", battleTag: "", title: "Выиграю эту партию?", win: "Да", loss: "Нет", window: 60 },
  });
  for (const [name, value] of Object.entries(values)) form.elements.namedItem(name).value = value;
  directory = await savedFolder();
  if (directory) folder.textContent = directory.name;
  status.textContent = "Бот остановлен.";
  controls(false);
} catch (error) {
  status.textContent = error.message;
}
