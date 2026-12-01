'use strict';

// Render capture/inject.template.js for driver.js.
//
// The template is a plain script evaluated at document start in the page, so the
// values have to be inlined as literals. They are substituted through
// JSON.stringify (minus the surrounding quotes) rather than by naive string
// concat, so a quote or backslash in an instance name cannot break the script or
// inject code.

const fs = require('fs');
const path = require('path');

const TEMPLATE = path.join(__dirname, 'inject.template.js');

function literal(value) {
  // JSON.stringify gives a valid JS string literal; the template already has the
  // quotes around each placeholder, so drop them here.
  return JSON.stringify(String(value)).slice(1, -1);
}

function render(env) {
  const template = fs.readFileSync(TEMPLATE, 'utf8');
  const pageFrom = Number.isFinite(Number(env.pageFrom)) ? Math.trunc(Number(env.pageFrom)) : 0;
  const values = {
    __INSTANCE__: env.instance || 'default',
    __GENERATION__: env.generation || 'g0',
    __CLIENT_VERSION__: env.clientVersion || 'unknown',
    __COLLECTOR__: env.collector || 'http://127.0.0.1:8766',
    __PAGE_FROM__: pageFrom,
  };
  let out = template;
  for (const key of Object.keys(values)) {
    const raw = values[key];
    // __PAGE_FROM__ sits bare in the source; the rest sit inside quotes.
    const replacement = key === '__PAGE_FROM__' ? String(raw) : literal(raw);
    out = out.split(key).join(replacement);
  }
  const leftover = out.match(/__[A-Z_]+__/g);
  if (leftover) {
    throw new Error('unsubstituted placeholder(s): ' + leftover.join(', '));
  }
  return out;
}

module.exports = { render, literal, TEMPLATE };
