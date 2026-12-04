# proto/framing.md — measured wire layout (Dofus Touch 1.75)

## What `proto/wire_read.py` actually reads

It reads the **app's own append-only capture**, not raw network WebSocket bytes:

```
wire/<instance>/index.jsonl        JSONL; first line header; one row per frame
wire/<instance>/server.bin         concatenated binary records (direction=server)
wire/<instance>/client.bin         concatenated binary records (direction=client)
```

**Record layout — CONFIRMED** (`proto/wire_read.py`, `tools/test_export_wire.py`,
`tools/export_wire.py`, and replayed fixtures):

```
+--------+-----------------+------------------------------+
| kind   | length (u32 BE) | payload                      |
| 1 byte | 4 bytes         | `length` bytes               |
+--------+-----------------+------------------------------+
```

- `kind` byte: **`1` = text**, **`2` = binary** (`_record(..., 2 if binary else 1)`
  in `tools/test_export_wire.py`). `wire_read.py` **reads but discards** `kind`;
  decoding uses `index.jsonl`'s `kind` field `"text"` / `"binary"`
  (`proto/decode.py: entry.get("kind")=="binary"`). **The kind byte's own value
  is not re-validated against `index.jsonl`.**
- `length`: big-endian u32 payload length. `read_frame` verifies `len==length`
  and `sha256(payload)==index.sha256`, else skips.
- `index.jsonl` row fields: `seq, direction, kind, offset, length, sha256, ts,
  socket, message, generation`; binary frames base64 with `raw_encoding`.
- `index.jsonl` header `_header:true`, `schema:"wire-index-v1"`,
  `client_version`.
- Ticket hygiene (`tools/export_wire.py`): full WS URL (carries ticket) →
  `session.local.json` only; `index`/`frames` keep redacted URL.

## Payload

- `kind=text`: **UTF-8 JSON**. (`decode.py` `json.loads`, fallback `_text`.)
- `kind=binary`: raw bytes; `decode.py` emits `{_binary,hex,len}`. **No protocol
  message in 1.75 was observed binary; binary path is supported but unexercised.**

## Name location — CONFIRMED

- **Server→client:** `_messageType` inside payload; **`messageSequence` wrapper**
  `{_messageType:"messageSequence", sequence:[ {_messageType:...}, ... ]}`.
- **Client→server Dofus message:** Primus envelope
  `{"call":"sendMessage","data":{"type":"<Name>","data":{...}}}`; name =
  `data.type || data._messageType`; payload = `data.data`.
- **Primus-level (NOT `_messageType` protocol messages):** `connecting`,
  `login` (`{username,token,salt,key}`), `send:login`, `disconnecting`,
  `open`, `pingSession`. These ride alongside protocol messages.
- `__DofusRecorder` / `tools/extract_decoded.py` output is **message-level
  PLAY_LOG**, NOT raw frames; it is not the `wire/` format.

## Transport reality on this host (M1a honesty)

- Transport = **Primus** (`window.Primus` constructor). Primus has its own
  framing; **raw WebSocket bytes are consumed inside Primus before Dofus sees
  `_messageType`.** The `wire/` `kind+u32BE+len+payload` is the **post-parse
  JS-boundary capture** produced by `capture/inject.template.js →
  capture/collector.js → wire/<instance>/`, **not** raw wire bytes off TLS.
- **Documented but ABSENT here:** `capture/inject.template.js`,
  `capture/collector.js` (referenced by `tools/export_wire.py`); `wire/`
  empty. `tools/export_wire.py` reads `wire/<instance>/` and would emit
  `frames.jsonl`, but nothing currently fills `wire/`.
- **This host has no arbitrary-eval directive.** The 8893 bridge exposes fixed
  `debug.inspect` (bounded read) + named tools + my added gated
  `debug.raw_send`/`debug.allow_raw_send`/`debug.connection_info`. The live
  Primus instance is **module-scoped** (not reachable via `debug.inspect`;
  `Primus.prototype` is, instance `socket` isn't).
- **Raw-byte capture below Primus is NOT achievable on the current bridge**
  without adding an in-page hook + reload. M1a needs real captured bytes +
  local login; local login needs M1. **M1a GATE not met.**

## Is `proto/wire_read.py` wrong?

Not about `kind + u32BE + payload` — that part is correct for `wire/`. Its
docstring says name inside payload (correct). Two refinements needed (see
`../notes/next.md` / patch): (a) `read_frame` should return `kind`, (b) don't infer
text/binary solely from `index.jsonl`. It was never wrong about layout; it was
**unproven against real `wire/` because no `wire/` existed**, now satisfied by
`wire/fixtures/` (synthetic) — **not** by real production bytes.

## 1.75 vs the requested handshake order

**1.75 actual (recorded + client + proto), NOT user's list.** See `contract.md`.
No `ProtocolRequired`, no `HelloGameMessage`, no `IdentificationMessage`, no
`CredentialsAcknowledgementMessage`, no `CharacterSelectedForceMessage`,
no `CharactersListMessage` observed. `IdentificationSuccessMessage` is the ack.
`SelectedServerDataMessage` starts a **second game-server connection**; point it
at `127.0.0.1`. salt+key from `HelloConnectMessage` feed client `login`
crypto (`salt`,`key`,`token`); crypto unverified.
