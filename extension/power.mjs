const terminal = new Set(["WON", "LOST", "TIED"]);

export class PowerLog {
  constructor(battleTag) {
    this.battleTag = battleTag.toLowerCase();
    this.spectating = false;
  }

  feed(line, offset, live) {
    if (/=+.*(?:Start Spectator|Begin Spectating)/.test(line)) this.spectating = true;
    if (/=+.*End Spectator/.test(line)) this.spectating = false;
    const event = line.match(/^[DWE] (\d\d:\d\d:\d\d\.\d+) GameState\.(\w+)\(\) - (.*)$/);
    if (!event) return;
    const [, stamp, method, raw] = event;
    const body = raw.trim();
    if (body === "CREATE_GAME" && this.match?.stamp !== stamp) {
      this.match = {
        stamp, offset, live, observed: Date.now(), players: new Map(),
        names: new Map(), choices: new Map(), states: new Map(), spectator: this.spectating,
      };
    }
    const match = this.match;
    if (!match) return;
    match.spectator ||= this.spectating;
    const gameType = body.match(/^GameType=(\w+)/);
    if (gameType) match.ranked = gameType[1] === "GT_RANKED";
    const player = body.match(/^Player EntityID=(\d+) PlayerID=(\d+)/);
    if (player) match.players.set(player[1], player[2]);
    const name = body.match(/^PlayerID=(\d+), PlayerName=(.+)$/);
    if (name) match.names.set(name[1], name[2].trim().toLowerCase());
    if (method === "DebugPrintEntityChoices") {
      const offer = body.match(/^id=(\d+) .*ChoiceType=(\w+)/);
      if (offer) match.choice = offer[2] === "MULLIGAN" ? offer[1] : undefined;
      const owner = body.match(/^Entities\[\d+\]=.*\bplayer=([12])\]/);
      if (owner && match.choice) match.choices.set(match.choice, owner[1]);
    } else if (method === "DebugPrintEntitiesChosen") {
      const selection = body.match(/^id=(\d+) Player=(.+) EntitiesCount=\d+$/);
      const owner = selection && match.choices.get(selection[1]);
      if (owner) match.names.set(owner, selection[2].toLowerCase());
    }
    if (method !== "DebugPrintPower") return;
    if (/^SHOW_ENTITY.*\bCardID=\w/.test(body)) {
      match.revealed = {};
    } else if (match.revealed && /^tag=/.test(body)) {
      const tag = body.match(/^tag=(\w+) value=(\w+)/);
      if (tag) match.revealed[tag[1]] = tag[2];
      if (!match.friendly && match.revealed.ZONE === "HAND" && match.revealed.CONTROLLER) {
        match.friendly = match.revealed.CONTROLLER;
      }
    } else {
      match.revealed = undefined;
    }
    const change = body.match(/^TAG_CHANGE Entity=(.+) tag=(\w+) value=(\w+)/);
    if (!change) return;
    const [, entity, tag, value] = change;
    if (tag === "PLAYSTATE") {
      const entityId = entity.match(/\bid=(\d+)/)?.[1] ?? entity;
      const id = match.players.get(entityId);
      const name = (entity.match(/\bentityName=(.*?) id=/)?.[1] ?? entity).toLowerCase();
      match.states.set(id ? `#${id}` : name, value);
    }
    if (["GameEntity", "1"].includes(entity) &&
        ((tag === "STEP" && value === "FINAL_GAMEOVER") || (tag === "STATE" && value === "COMPLETE"))) {
      match.finished = true;
    }
  }

  outcome(match) {
    const ids = [...new Set(match.players.values())];
    const states = ids.map(id => {
      const name = match.names.get(id);
      const named = name && ids.every(other => other === id || match.names.get(other) !== name)
        ? match.states.get(name) : undefined;
      const numeric = match.states.get(`#${id}`);
      return numeric && numeric !== "PLAYING" ? numeric : named ?? numeric;
    });
    const interrupted = match.finished || states.some(state => terminal.has(state) || state === "DISCONNECTED");
    if (states.includes("TIED")) return { result: "cancel", interrupted };
    const byName = ids.filter(id => this.battleTag && match.names.get(id) === this.battleTag);
    const index = ids.indexOf(byName.length === 1 ? byName[0] : match.friendly);
    if (ids.length !== 2 || index < 0) return { interrupted };
    const [local, other] = [states[index], states[1 - index]];
    const lost = state => state === "LOST" || (match.finished && state === "CONCEDED");
    const win = local === "WON" || lost(other);
    const loss = other === "WON" || lost(local);
    return { interrupted, result: win && loss ? "cancel" : win ? "win" : loss ? "loss" : undefined };
  }
}

export async function listLogs(directory, prefix = "") {
  const logs = [];
  for await (const entry of directory.values()) {
    const path = prefix + entry.name;
    if (entry.kind === "directory") {
      logs.push(...await listLogs(entry, path + "/"));
    } else if (entry.name.toLowerCase() === "power.log") {
      try {
        logs.push({ path, handle: entry, file: await entry.getFile() });
      } catch (error) {
        if (error.name !== "NotFoundError") throw error;
      }
    }
  }
  return logs;
}

export class Tail {
  constructor(log, battleTag, offset) {
    this.handle = log.handle;
    this.path = log.path;
    this.reader = new PowerLog(battleTag);
    this.offset = offset;
    this.anchor = "";
    this.decoder = new TextDecoder();
  }

  async read(file, visit, live) {
    if (file.size < this.offset || (this.anchor && this.anchor !== await this.readAnchor(file))) {
      this.offset = file.size;
      this.history = file.size;
      this.anchor = await this.readAnchor(file);
      this.reader = new PowerLog(this.reader.battleTag);
      return;
    }
    const limit = 256 * 1024;
    while (this.offset < file.size) {
      const bytes = new Uint8Array(await file.slice(this.offset, this.offset + limit).arrayBuffer());
      const end = bytes.lastIndexOf(10);
      if (end < 0) {
        if (bytes.length === limit) this.offset += bytes.length;
        else break;
      } else {
        let start = 0;
        for (let index = 0; index <= end; index++) {
          if (bytes[index] !== 10) continue;
          const previous = this.reader.match;
          this.reader.feed(this.decoder.decode(bytes.subarray(start, index)).trimEnd(), this.offset + start, live);
          if (previous && previous !== this.reader.match) visit(previous, this.reader);
          start = index + 1;
        }
        this.offset += end + 1;
      }
      this.anchor = await this.readAnchor(file);
    }
    if (this.reader.match) visit(this.reader.match, this.reader);
  }

  readAnchor(file) {
    return file.slice(Math.max(0, this.offset - 128), this.offset).text();
  }
}
