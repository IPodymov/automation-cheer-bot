import assert from "node:assert/strict";
import { test } from "node:test";
import { PowerLog, Tail } from "../extension/power.mjs";

const stamp = "12:00:01.0000000";
const lines = [
  "CREATE_GAME",
  "Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=100]",
  "Player EntityID=3 PlayerID=2 GameAccountId=[hi=1 lo=200]",
  "PlayerID=1, PlayerName=Streamer#1234",
  "GameType=GT_RANKED",
];
const line = (body, method = "GameState") => `D ${stamp} ${method}.DebugPrintPower() - ${body}\n`;

test("ranked log ignores PowerTaskList and resolves a named concession only at game end", () => {
  const reader = new PowerLog("Streamer#1234");
  for (const body of lines) reader.feed(line(body).trimEnd(), 0, true);
  assert.equal(reader.match.ranked, true);
  reader.feed(line("TAG_CHANGE Entity=2 tag=PLAYSTATE value=WON", "PowerTaskList").trimEnd(), 0, true);
  reader.feed(line("TAG_CHANGE Entity=Streamer#1234 tag=PLAYSTATE value=CONCEDED").trimEnd(), 0, true);
  assert.equal(reader.outcome(reader.match).result, undefined);
  reader.feed(line("TAG_CHANGE Entity=GameEntity tag=STEP value=FINAL_GAMEOVER").trimEnd(), 0, true);
  assert.equal(reader.outcome(reader.match).result, "loss");
});

test("tail skips history and consumes complete appended lines only", async () => {
  const old = lines.map(body => line(body)).join("");
  const opening = old.replaceAll(stamp, "12:02:01.0000000");
  const file = new Blob([old]);
  const tail = new Tail({ path: "Power.log" }, "", file.size);
  tail.anchor = await tail.readAnchor(file);
  const win = [
    "SHOW_ENTITY - Updating Entity=4 CardID=CS2_029",
    "tag=CONTROLLER value=1",
    "tag=ZONE value=HAND",
    "TAG_CHANGE Entity=[entityName=Player id=2] tag=PLAYSTATE value=WON",
  ].map(body => line(body)).join("");
  const visit = () => {};
  await tail.read(new Blob([old, opening, win.slice(0, -1)]), visit, true);
  assert.equal(tail.reader.outcome(tail.reader.match).result, undefined);
  await tail.read(new Blob([old, opening, win]), visit, true);
  assert.equal(tail.reader.match.offset, file.size);
  assert.equal(tail.reader.outcome(tail.reader.match).result, "win");
});

test("bot creates and resolves a prediction from live appended records", async () => {
  const { runBot } = await import("../extension/bot.mjs");
  const controller = new AbortController();
  const stored = {};
  globalThis.chrome = { storage: { local: {
    get: async key => ({ [key]: structuredClone(stored[key]) }),
    set: async items => Object.assign(stored, structuredClone(items)),
  } } };
  let text = "";
  const predictions = [];
  let current;
  const handle = {
    kind: "file", name: "Power.log",
    async getFile() { return new Blob([text]); },
    async isSameEntry(other) { return this === other; },
  };
  const directory = { async *values() { yield handle; } };
  const twitch = {
    user: { user_id: "streamer" },
    async helix(method, id, fields) {
      if (method === "GET") return current ? [current] : [];
      if (method === "POST") {
        current = { id: "forecast", status: "ACTIVE", outcomes: [
          { title: "Да", id: "yes" }, { title: "Нет", id: "no" },
        ] };
        text += line("TAG_CHANGE Entity=2 tag=PLAYSTATE value=WON");
        predictions.push(fields);
        return [current];
      }
      predictions.push(fields);
      controller.abort();
      return [];
    },
  };
  const timer = setTimeout(() => controller.abort(), 4000);
  try {
    await runBot({
      directory, settings: { battleTag: "Streamer#1234", title: "Победа?", win: "Да", loss: "Нет", window: 60 },
      twitch, signal: controller.signal, log() {},
      ready() { text = lines.map(body => line(body)).join(""); },
    });
    assert.equal(predictions.length, 2);
    assert.deepEqual(predictions[1], { id: "forecast", status: "RESOLVED", winning_outcome_id: "yes" });
    assert.equal(stored.pendingPrediction, null);
  } finally {
    clearTimeout(timer);
    delete globalThis.chrome;
  }
});
