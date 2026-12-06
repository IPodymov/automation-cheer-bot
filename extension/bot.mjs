import { listLogs, Tail } from "./power.mjs";
import { sleep } from "./twitch.mjs";

const open = prediction => ["ACTIVE", "LOCKED"].includes(prediction?.status);

export async function runBot({ directory, settings, twitch, signal, log, ready }) {
  const { pendingPrediction: saved } = await chrome.storage.local.get("pendingPrediction");
  let pending = saved;
  const persist = () => chrome.storage.local.set({ pendingPrediction: pending ?? null });
  if (pending && pending.channel !== twitch.user.user_id) {
    throw new Error("Подключите канал, который создал незавершённый прогноз.");
  }

  const initial = await listLogs(directory);
  const tails = new Map();
  for (const entry of initial) {
    const offset = pending?.path === entry.path && pending.id ? pending.offset : entry.file.size;
    const tail = new Tail(entry, settings.battleTag, offset);
    tail.history = entry.file.size;
    tail.anchor = await tail.readAnchor(entry.file);
    tails.set(entry.path, tail);
  }

  ready();
  let nextRequest = 0;
  let latestPath;
  while (!signal.aborted) {
    try {
      const entries = await listLogs(directory);
      const newest = entries.reduce((latest, entry) =>
        !latest || entry.file.lastModified > latest.file.lastModified ? entry : latest, undefined);
      if (newest && newest.path !== latestPath) {
        log(`Читаю ${newest.path}`);
        latestPath = newest.path;
      }
      let candidate;
      let changed = false;
      for (const entry of entries) {
        if (entry !== newest && entry.path !== pending?.path) continue;
        let tail = tails.get(entry.path);
        if (!tail || !await tail.handle.isSameEntry(entry.handle)) {
          tail = new Tail(entry, settings.battleTag, 0);
          tail.history = 0;
          tails.set(entry.path, tail);
        }
        const offset = tail.offset;
        await tail.read(entry.file, (match, reader) => {
          if (!match.ranked || match.spectator) return;
          const { result, interrupted } = reader.outcome(match);
          if (pending?.path === entry.path && pending.stamp === match.stamp && !pending.result) {
            if (result) {
              pending.result = result;
              changed = true;
            } else if (interrupted && !pending.interrupted) {
              pending.interrupted = Date.now();
              changed = true;
            } else if (!interrupted && entry.file.size > offset && Date.now() - pending.seen > 5000) {
              pending.seen = Date.now();
              delete pending.interrupted;
              changed = true;
            }
          }
        }, entry === newest);
        const match = tail.reader.match;
        if (entry === newest && match?.live && match.offset >= tail.history && match.ranked &&
            !match.spectator && !match.attempted && !tail.reader.outcome(match).interrupted) {
          candidate = { entry, match };
        }
      }

      if (pending?.id && !pending.result) {
        const tracked = tails.get(pending.path)?.reader.match;
        if (!pending.interrupted && (newest?.path !== pending.path ||
            (tracked && tracked.stamp !== pending.stamp))) {
          pending.interrupted = Date.now();
          changed = true;
        }
        if (Date.now() - pending.seen >= 900000 ||
            (pending.interrupted && Date.now() - pending.interrupted >= 180000)) {
          pending.result = "cancel";
          changed = true;
        }
      }
      if (changed) await persist();
      if (signal.aborted) break;

      if (Date.now() >= nextRequest) {
        if (pending && (!pending.checked || pending.result || !pending.id)) {
          if (!pending.id) {
            const [current] = await twitch.helix("GET");
            log(open(current) ? `Twitch не подтвердил создание. Проверьте прогноз ${current.id} в панели автора.`
              : "Twitch не подтвердил создание прогноза.");
            pending = null;
            await persist();
          } else {
            const [current] = await twitch.helix("GET", pending.id);
            let settled = !open(current);
            if (!settled && pending.result && !signal.aborted) {
              const winner = pending.outcomes[pending.result];
              await twitch.helix("PATCH", null, {
                id: pending.id, status: winner ? "RESOLVED" : "CANCELED",
                ...(winner && { winning_outcome_id: winner }),
              });
              settled = true;
              log(winner ? "Прогноз завершён." : "Прогноз отменён.");
            }
            if (settled) {
              pending = null;
              await persist();
            } else pending.checked = true;
          }
        }
        if (candidate && !pending && !signal.aborted) {
          const { entry, match } = candidate;
          if (Date.now() - match.observed < 20000) {
            const [current] = await twitch.helix("GET");
            if (signal.aborted) break;
            match.attempted = true;
            if (open(current)) {
              log("Матч пропущен. На канале уже есть открытый прогноз.");
            } else if (Date.now() - match.observed < 20000) {
              pending = {
                channel: twitch.user.user_id, path: entry.path, stamp: match.stamp,
                offset: match.offset, seen: Date.now(),
              };
              await persist();
              if (signal.aborted) {
                pending = null;
                await persist();
                break;
              }
              try {
                const [created] = await twitch.helix("POST", null, {
                  title: settings.title,
                  outcomes: [{ title: settings.win }, { title: settings.loss }],
                  prediction_window: settings.window,
                });
                pending.id = created.id;
                pending.outcomes = {
                  win: created.outcomes.find(item => item.title === settings.win)?.id,
                  loss: created.outcomes.find(item => item.title === settings.loss)?.id,
                };
                if (!pending.outcomes.win || !pending.outcomes.loss) pending.result = "cancel";
                await persist();
                log("Прогноз открыт.");
              } catch (error) {
                if ([400, 401, 403, 404, 409, 422, 429].includes(error.status)) {
                  pending = null;
                  await persist();
                }
                throw error;
              }
            }
          }
        }
      }
    } catch (error) {
      if (error.name === "NotAllowedError" || error.name === "SecurityError") throw error;
      log(error.message);
      nextRequest = Date.now() + 5000;
      await sleep(5000, signal);
    }
    await sleep(750, signal);
  }
}
