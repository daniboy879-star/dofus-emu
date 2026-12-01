#!/usr/bin/env node
'use strict';

// Extract the message reference from the shipped client bundle.
//
// Measured fact (see notes/client-map.md): this build has no numeric protocol
// registry. Frames cross the Primus socket as JSON objects keyed by the
// human-readable message name. Therefore `id` is the wire name, direction is
// recovered from sendMessage call sites vs .on/.once handlers, and fields are
// recovered from outbound object literals plus property reads.

const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const parser = require('@babel/parser');

const ROOT = path.resolve(__dirname, '..');
const SRC = path.join(ROOT, 'client', 'beautified', 'script.js');
const OUT = path.join(ROOT, 'proto', 'messages.json');
const ENUM_OUT = path.join(ROOT, 'proto', 'enums.json');
const VERSION = process.env.DOFUS_CLIENT_VERSION || 'unknown';

const raw = fs.readFileSync(SRC, 'utf8');
const ast = parser.parse(raw, {
  sourceType: 'script',
  allowReturnOutsideFunction: true,
  allowAwaitOutsideFunction: true,
  errorRecovery: true,
  plugins: []
});

const messages = new Map();
const enums = new Map();

function ensure(name) {
  if (!messages.has(name)) {
    messages.set(name, {
      id: name,
      id_kind: 'wire_name',
      name,
      direction: 'unknown',
      fields: [],
      observed_send_sites: 0,
      observed_handler_sites: 0,
      source: []
    });
  }
  return messages.get(name);
}

function shortLoc(node) {
  if (!node || !node.loc) return null;
  return `client/beautified/script.js:${node.loc.start.line}`;
}

function typeOf(node) {
  if (!node) return 'unknown';
  switch (node.type) {
    case 'NumericLiteral': return Number.isInteger(node.value) ? 'int' : 'double';
    case 'BooleanLiteral': return 'bool';
    case 'StringLiteral': return 'str';
    case 'ArrayExpression': return 'array';
    case 'ObjectExpression': return 'object';
    case 'NullLiteral': return 'null';
    default: return 'unknown';
  }
}

function fieldNames(node) {
  if (!node) return [];
  if (node.type === 'ObjectExpression') {
    return node.properties.filter(p => p.type === 'ObjectProperty' || p.type === 'ObjectMethod').map((p) => {
      const k = p.key;
      const name = k && k.type === 'Identifier' ? k.name : (k && k.value !== undefined ? String(k.value) : null);
      return { name, type: typeOf(p.value ? (p.value.type === 'ObjectMethod' ? null : p.value) : null) };
    }).filter(x => x.name);
  }
  return [];
}

function addFields(m, fields, loc) {
  const byName = new Map(m.fields.map(f => [f.name, f]));
  for (const f of fields) {
    if (!byName.has(f.name)) byName.set(f.name, { name: f.name, types: [], source: loc });
    const cur = byName.get(f.name);
    if (!cur.types.includes(f.type)) cur.types.push(f.type);
  }
  m.fields = Array.from(byName.values());
}

function visitor(node) {
  if (!node || typeof node !== 'object') return;
  if (Array.isArray(node)) { for (const n of node) visitor(n); return; }

  if (node.type === 'CallExpression') {
    const callee = node.callee;
    const prop = callee && callee.property && !callee.computed ? callee.property.name : null;
    const first = node.arguments[0];
    const name = first && first.type === 'StringLiteral' && /^[A-Za-z][A-Za-z0-9_]*Message$/.test(first.value) ? first.value : null;
    if (name && prop === 'sendMessage') {
      const m = ensure(name);
      m.direction = m.direction === 'server' ? 'both' : 'client';
      m.observed_send_sites++;
      addFields(m, fieldNames(node.arguments[1]), shortLoc(node));
      const loc = shortLoc(node);
      if (loc && !m.source.includes(loc)) m.source.push(loc);
    } else if (name && (prop === 'on' || prop === 'once' || prop === 'addListener')) {
      const m = ensure(name);
      m.direction = m.direction === 'client' ? 'both' : 'server';
      m.observed_handler_sites++;
      const loc = shortLoc(node);
      if (loc && !m.source.includes(loc)) m.source.push(loc);
    }
  }

  if (node.type === 'VariableDeclarator' && node.id && node.id.type === 'Identifier' && /Enum|ENUM/.test(node.id.name)) {
    const init = node.init;
    if (init && init.type === 'ObjectExpression') {
      const values = {};
      for (const p of init.properties) {
        if (p.type !== 'ObjectProperty') continue;
        const k = p.key.type === 'Identifier' ? p.key.name : String(p.key.value);
        if (p.value.type === 'NumericLiteral' || p.value.type === 'StringLiteral' || p.value.type === 'BooleanLiteral') values[k] = p.value.value;
      }
      if (Object.keys(values).length) enums.set(node.id.name, { name: node.id.name, values, source: shortLoc(node) });
    }
  }

  for (const key of Object.keys(node)) {
    if (key === 'loc' || key === 'start' || key === 'end' || key === 'leadingComments' || key === 'trailingComments') continue;
    visitor(node[key]);
  }
}

visitor(ast);

const sorted = Array.from(messages.values()).sort((a, b) => a.name.localeCompare(b.name));
const doc = {
  _header: {
    _header: true,
    client_version: VERSION,
    format: 'dofus-touch-messages-v1',
    extracted_at: new Date().toISOString(),
    source: 'client/beautified/script.js',
    source_sha256: crypto.createHash('sha256').update(raw).digest('hex'),
    extractor: 'proto/extract_protocol.js @ ' + require('@babel/parser/package.json').version,
    note: 'No numeric message registry exists in this build; id is the wire message name. Types are observed, not declared.'
  },
  counts: {
    messages: sorted.length,
    client_only: sorted.filter(m => m.direction === 'client').length,
    server_only: sorted.filter(m => m.direction === 'server').length,
    both: sorted.filter(m => m.direction === 'both').length,
    without_fields: sorted.filter(m => m.fields.length === 0).length
  },
  messages: sorted
};
fs.writeFileSync(OUT, JSON.stringify(doc, null, 1) + '\n');

const enumDoc = {
  _header: doc._header,
  note: 'UI/state enums present in the bundle. This build ships no protocol enum table.',
  enums: Array.from(enums.values()).sort((a, b) => a.name.localeCompare(b.name))
};
fs.writeFileSync(ENUM_OUT, JSON.stringify(enumDoc, null, 1) + '\n');
console.log(`[extract] ${doc.counts.messages} messages -> ${OUT}`);
console.log(`[extract] ${enumDoc.enums.length} enums -> ${ENUM_OUT}`);
