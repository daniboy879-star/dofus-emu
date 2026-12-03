// SQLite store + single commit(entity, fn, policy) entry point.
// node:sqlite (Node 26+). Loopback testbed only.
import { DatabaseSync } from 'node:sqlite';
import { currentPolicy } from './policy.mjs';

export class Store {
  constructor(file) {
    this.db = new DatabaseSync(file);
    this.db.exec(`CREATE TABLE IF NOT EXISTS entity(
      kind TEXT NOT NULL,
      id   TEXT NOT NULL,
      json TEXT NOT NULL,
      PRIMARY KEY(kind, id)
    );`);
    this.db.exec(`CREATE TABLE IF NOT EXISTS applied_msg(
      entity TEXT NOT NULL,
      msgid  TEXT NOT NULL,
      PRIMARY KEY(entity, msgid)
    );`);
    // per-entity serialization state
    this._queues = new Map();   // key -> Promise tail (ORDERED)
    this._locks = new Map();    // key -> Promise tail (MUTEX)
  }

  key(kind, id) { return `${kind}:${id}`; }

  read(kind, id) {
    const row = this.db.prepare('SELECT json FROM entity WHERE kind=? AND id=?').get(kind, id);
    return row ? JSON.parse(row.json) : null;
  }

  write(kind, id, obj) {
    this.db.prepare(`INSERT INTO entity(kind,id,json) VALUES(?,?,?)
      ON CONFLICT(kind,id) DO UPDATE SET json=excluded.json`).run(kind, id, JSON.stringify(obj));
    return obj;
  }

  dump() {
    return this.db.prepare('SELECT kind,id,json FROM entity ORDER BY kind,id').all()
      .map((r) => ({ kind: r.kind, id: r.id, json: JSON.parse(r.json) }));
  }

  _alreadyApplied(entity, msgid) {
    if (!msgid) return false;
    return !!this.db.prepare('SELECT 1 FROM applied_msg WHERE entity=? AND msgid=?').get(entity, msgid);
  }
  _markApplied(entity, msgid) {
    if (!msgid) return;
    this.db.prepare('INSERT OR IGNORE INTO applied_msg(entity,msgid) VALUES(?,?)').run(entity, msgid);
  }

  /**
   * @param {[string,string]} entity  [kind, id]
   * @param {(cur:any)=>any|Promise<any>} fn  transform; returns next state
   * @param {string} policy  NAIVE | ORDERED | MUTEX (default: current)
   * @param {string=} msgid  message id for MUTEX idempotency
   */
  async commit(entity, fn, policy = currentPolicy(), msgid = null) {
    const [kind, id] = entity;
    const key = this.key(kind, id);

    if (policy === 'NAIVE') {
      // no lock, no idempotency; read, transform, write. interleave possible.
      const cur = this.read(kind, id);
      const next = await fn(cur);
      return this.write(kind, id, next);
    }

    if (policy === 'ORDERED') {
      const prev = this._queues.get(key) || Promise.resolve();
      const run = prev.catch(() => {}).then(async () => {
        const cur = this.read(kind, id);
        const next = await fn(cur);
        return this.write(kind, id, next);
      });
      this._queues.set(key, run);
      try { return await run; }
      finally { if (this._queues.get(key) === run) this._queues.delete(key); }
    }

    if (policy === 'MUTEX') {
      const prev = this._locks.get(key) || Promise.resolve();
      let release;
      const gate = new Promise((r) => { release = r; });
      this._locks.set(key, prev.catch(() => {}).then(() => gate));
      await prev.catch(() => {});
      try {
        // idempotency key on message id: a replayed message is a no-op.
        if (this._alreadyApplied(key, msgid)) {
          return this.read(kind, id);
        }
        const cur = this.read(kind, id);          // lock held across whole commit
        const next = await fn(cur);
        const written = this.write(kind, id, next);
        this._markApplied(key, msgid);
        return written;
      } finally {
        release();
        // chain cleanup
        const tail = this._locks.get(key);
        if (tail) tail.then(() => { if (this._locks.get(key) === tail) this._locks.delete(key); });
      }
    }

    throw new Error('unknown policy ' + policy);
  }
}
