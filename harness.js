// ============================================================================
// DOFUS Touch protocol harness — STEP 2
// CDP-driven: hooks WebSocket frames, provides send() and snapshot(),
// logs every frame to decoded/ transcripts.
// ============================================================================

const fs = require("fs");
const path = require("path");
const { execSync } = require("child_process");

const ROOT = path.resolve(__dirname);
const DECODED_DIR = path.join(ROOT, "decoded");
const MSGIDS_PATH = path.join(ROOT, "msgids.json");

fs.mkdirSync(DECODED_DIR, { recursive: true });

// ---- message name <-> id table (from msgids.json; no numeric IDs on wire) ----
let MSGIDS = {};
try {
  MSGIDS = JSON.parse(fs.readFileSync(MSGIDS_PATH, "utf8"));
} catch (e) {
  console.warn("[harness] could not load msgids.json:", e.message);
}

// ---- CDP endpoint ----
let CDP_PAGE_URL = null;

function cdpFindPageTarget() {
  const list = execSync("curl -s http://127.0.0.1:9222/json/list", {
    encoding: "utf8",
  }).trim();
  const targets = JSON.parse(list);
  for (const t of targets) {
    if (t.type === "page" && /standalone\.html/.test(t.url || "")) {
      return t.webSocketDebuggerUrl;
    }
  }
  return null;
}

class CDP {
  constructor(url) {
    this.url = url;
    this.ws = null;
    this.nextId = 1;
    this.pending = new Map();
    this.events = [];
    this._readerStarted = false;
  }

  async connect() {
    const WebSocket = require("ws");
    this.ws = new WebSocket(this.url);
    await new Promise((res, rej) => {
      this.ws.on("open", res);
      this.ws.on("error", rej);
    });
    this.ws.on("message", (data) => {
      const obj = JSON.parse(data.toString());
      if (obj.id !== undefined && this.pending.has(obj.id)) {
        const fut = this.pending.get(obj.id);
        this.pending.delete(obj.id);
        fut.resolve(obj);
      } else {
        this.events.push(obj);
      }
    });
  }

  send(method, params = {}, timeout = 15000) {
    return new Promise((resolve, reject) => {
      const id = this.nextId++;
      this.ws.send(
        JSON.stringify({ id, method, params })
      );
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`CDP timeout: ${method}`));
      }, timeout);
      this.pending.set(id, { resolve, reject, timer });
    });
  }

  async enableDomains() {
    await this.send("Network.enable");
    await this.send("Page.enable");
    await this.send("Runtime.enable");
  }

  getEvents(filter) {
    if (filter) {
      return this.events.filter((e) => e.method === filter);
    }
    return [...this.events];
  }

  clearEvents() {
    this.events = [];
  }

  async eval(expr, returnByValue = true, awaitPromise = false) {
    const resp = await this.send("Runtime.evaluate", {
      expression: expr,
      returnByValue,
      awaitPromise,
    });
    const result = resp.result || resp;
    if (result.result && result.result.value !== undefined) {
      return result.result.value;
    }
    return result.value;
  }
}

// ---- transcript logging ----
class Transcript {
  constructor(testName) {
    this.testName = testName;
    this.rows = [];
    this.start = Date.now();
    this.file = path.join(
      DECODED_DIR,
      `${testName}_${Date.now()}.jsonl`
    );
    this.ws = null;
  }

  setWS(url) {
    this.ws = url;
  }

  record(dir, name, payload, seq) {
    const row = {
      t: Date.now() - this.start,
      dir, // "->" or "<-"
      name,
      payload,
      seq,
      ws: this.ws,
    };
    this.rows.push(row);
    fs.appendFileSync(
      this.file,
      JSON.stringify(row) + "\n"
    );
  }

  summary() {
    const sent = this.rows.filter((r) => r.dir === "->").length;
    const recv = this.rows.filter((r) => r.dir === "<-").length;
    return `{test:${this.testName} sent:${sent} recv:${recv} file:${this.file}}`;
  }
}

let currentTranscript = null;

// ---- send(name, payload) — inject a message into the WS ----
async function send(name, payload = {}, cdp) {
  if (!cdp || !cdp.ws) {
    throw new Error("[harness.send] no CDP connection");
  }

  const frame = {
    call: "sendMessage",
    data: {
      type: name,
      data: payload,
    },
  };

  const frameStr = JSON.stringify(frame);

  // Inject via the page's own dofus.sendMessage (preferred — goes through
  // the client's send path, including any signing/sequencing)
  const js = `
    (() => {
      try {
        window.dofus.sendMessage(${JSON.stringify(name)}, ${JSON.stringify(payload)});
        return "ok via dofus.sendMessage";
      } catch(e) {
        return "ERR: " + String(e);
      }
    })()
  `;

  try {
    const result = await cdp.eval(js, true, false);
    if (currentTranscript) {
      currentTranscript.record("->", name, payload, null);
    }
    console.log(`[harness.send] ${name} => ${result}`);
    return result;
  } catch (e) {
    console.error(`[harness.send] ${name} failed:`, e.message);
    throw e;
  }
}

// ---- snapshot() — read inventory, kamas, bank, HDV, achievements ----
async function snapshot(cdp) {
  if (!cdp || !cdp.ws) {
    throw new Error("[harness.snapshot] no CDP connection");
  }

  const js = `
    (() => {
      const out = {};
      try {
        if (window.gui && window.gui.playerData) {
          const p = window.gui.playerData;
          out.kamas = p.kamas;
          out.level = p.level;
          out.experience = p.experience;
          out.nickname = p.loginName;
          out.id = p.id;
        }
        if (window.gui && window.gui.inventoryManager) {
          const inv = window.gui.inventoryManager;
          out.inventory = [];
          // MAIN inventory
          const main = inv.getInventory ? inv.getInventory(1) : null;
          if (main && main.items) {
            for (const item of main.items) {
              out.inventory.push({
                uid: item.objectUID,
                gid: item.objectGID,
                qty: item.quantity,
                pos: item.position,
              });
            }
          }
        }
        if (window.gui && window.gui.quests) {
          out.questCount = window.gui.quests.getAllQuests
            ? window.gui.quests.getAllQuests().length
            : null;
        }
        if (window.gui && window.gui.achievements) {
          out.achievementCount = window.gui.achievements.getAllAchievements
            ? window.gui.achievements.getAllAchievements().length
            : null;
        }
        out.connected = window.gui ? window.gui.isConnected : null;
        out.connectionState = window.dofus ? window.dofus.connectionManager ? "attached" : "no-cx" : "no-dofus";
        return out;
      } catch(e) {
        return { ERR: String(e) };
      }
    })()
  `;

  const result = await cdp.eval(js, true, false);
  if (currentTranscript) {
    currentTranscript.record("->", "snapshot", result, null);
  }
  console.log("[harness.snapshot]", JSON.stringify(result));
  return result;
}

// ---- start transcript capture ----
async function startCapture(testName, cdp) {
  currentTranscript = new Transcript(testName);

  // Hook WebSocket frame events
  cdp.clearEvents();
  const sentEvents = cdp.getEvents("Network.webSocketFrameSent");
  const recvEvents = cdp.getEvents("Network.webSocketFrameReceived");

  // Process existing events (catch-up)
  for (const e of sentEvents) {
    processFrame(cdp, e, "->");
  }
  for (const e of recvEvents) {
    processFrame(cdp, e, "<-");
  }

  console.log(`[harness] capture started for ${testName}`);
  return currentTranscript;
}

function processFrame(cdp, event, dir) {
  try {
    const params = event.params || {};
    const response = params.response || {};
    const payload = response.payloadData;
    if (!payload || typeof payload !== "string") return;

    // Skip Primus control frames
    if (payload === "primus::server::close" || payload === "primus::server::ping") return;

    let msgName = null;
    let msgPayload = null;
    let seq = null;

    try {
      const parsed = JSON.parse(payload);
      // Outbound Primus format: {call: "sendMessage", data: {type: "Name", data: {...}}}
      if (parsed.call === "sendMessage" && parsed.data && parsed.data.type) {
        msgName = parsed.data.type;
        msgPayload = parsed.data.data;
      }
      // Inbound game format: {_messageType: "Name", ...fields}
      else if (parsed._messageType) {
        msgName = parsed._messageType;
        msgPayload = parsed;
      }
      // Inbound sequence wrapper
      else if (parsed._messageType === "messageSequence" && parsed.sequence) {
        msgName = "messageSequence";
        msgPayload = parsed.sequence;
      }
    } catch (e) {
      // Non-JSON frame
      msgName = "raw";
      msgPayload = payload;
    }

    if (currentTranscript) {
      currentTranscript.record(dir, msgName, msgPayload, seq);
    }

    // Console log for important messages
    if (msgName && !["BasicPingMessage", "BasicPongMessage", "BasicTimeMessage"].includes(msgName)) {
      console.log(`[harness.frame] ${dir} ${msgName} ${JSON.stringify(msgPayload).slice(0, 200)}`);
    }
  } catch (e) {
    // ignore frame processing errors
  }
}

// ---- verify harness with BasicPingMessage ----
async function verifyHarness(cdp) {
  console.log("[harness.verify] sending BasicPingMessage...");
  await send("BasicPingMessage", { quiet: true }, cdp);
  // Wait briefly for BasicPongMessage
  await new Promise((r) => setTimeout(r, 2000));
  const pongEvents = cdp.getEvents("Network.webSocketFrameReceived").filter((e) => {
    try {
      const p = JSON.parse((e.params.response || {}).payloadData || "");
      return p._messageType === "BasicPongMessage";
    } catch (err) {
      return false;
    }
  });
  if (pongEvents.length > 0) {
    console.log("[harness.verify] PASS: BasicPongMessage received");
    return true;
  }
  console.log("[harness.verify] FAIL: no BasicPongMessage");
  return false;
}

module.exports = {
  ROOT,
  DECODED_DIR,
  MSGIDS,
  CDP,
  cdpFindPageTarget,
  Transcript,
  send,
  snapshot,
  startCapture,
  processFrame,
  verifyHarness,
  currentTranscript: () => currentTranscript,
};
