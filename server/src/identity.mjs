// Verifiable local identity for the testbed server. No production fingerprints.
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { currentPolicy } from './policy.mjs';

export const BUILD = '1.75.0';

export function msgidsSha256(path = new URL('../../msgids.json', import.meta.url)) {
  try {
    const raw = readFileSync(path, 'utf8');
    const doc = JSON.parse(raw);
    const blob = JSON.stringify(doc.byName, Object.keys(doc.byName).sort(), 0);
    // re-canonicalise sorted to match how msgids.json was produced
    const sorted = {};
    for (const k of Object.keys(doc.byName).sort()) sorted[k] = doc.byName[k];
    const h = createHash('sha256').update(JSON.stringify(sorted)).digest('hex');
    return { sha256: doc.sha256 || h, recomputed: h, count: doc.count };
  } catch (e) {
    return { error: String(e) };
  }
}

export function identity({ storeFile, startedAt }) {
  const m = msgidsSha256();
  return {
    build: BUILD,
    policy: currentPolicy(),
    pid: process.pid,
    started_at: startedAt,
    msgids_sha256: m.sha256 || null,
    msgids_count: m.count ?? null,
    msgids_recomputed: m.recomputed ?? null,
    id_model: 'wire_name',
    numeric_ids: false,
    // M0 contract consumed by harness.js:
    loopback_only: true,
    peer_verified_local: true,     // server asserts it binds 127.0.0.1 only
    not_production: true,          // never an Ankama host
    store_file: storeFile,
  };
}
