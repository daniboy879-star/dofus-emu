'use strict';

// Tests for the capture hook renderer and the driver's injection order.
//
// Run: node capture/test_inject.js

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const { render, literal } = require('./inject.js');

const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}

check('no placeholders survive rendering', () => {
  const src = render({ instance: 'default', generation: 'g1', clientVersion: '1.2.3',
                       collector: 'http://127.0.0.1:8766', pageFrom: '7' });
  const leftover = src.match(/__[A-Z_]+__/g);
  assert.strictEqual(leftover, null, `leftover ${leftover}`);
});

check('values are inlined', () => {
  const src = render({ instance: 'inst', generation: 'g9', clientVersion: '9.8.7',
                       collector: 'http://127.0.0.1:9999', pageFrom: '12' });
  for (const needle of ['inst', 'g9', '9.8.7', 'http://127.0.0.1:9999']) {
    assert.ok(src.includes(needle), `missing ${needle}`);
  }
  assert.ok(/var pageSeq = 12;/.test(src), 'pageFrom not inlined as a bare number');
});

check('quotes and newlines in an instance name cannot break out', () => {
  const evil = "a'); throw new Error('pwn'); //\n";
  const src = render({ instance: evil, generation: 'g', clientVersion: 'v',
                       collector: 'http://127.0.0.1:1', pageFrom: '0' });
  // Parses as JS, and the injected statement is not reachable code.
  assert.doesNotThrow(() => new Function(src), 'rendered hook is not valid JS');
  assert.ok(src.includes(literal(evil)), 'escaped instance name not present');
  assert.ok(src.includes('\\n'), 'newline in the instance name was not escaped');
});

check('pageFrom falls back to 0 for non-numbers', () => {
  const src = render({ instance: 'i', generation: 'g', clientVersion: 'v',
                       collector: 'http://127.0.0.1:1', pageFrom: 'nope' });
  assert.ok(/var pageSeq = 0;/.test(src), 'non-numeric pageFrom was not clamped');
});

check('close() is hooked and the close record carries the initiator', () => {
  const src = fs.readFileSync(path.join(__dirname, 'inject.template.js'), 'utf8');
  assert.ok(/NativeWebSocket\.prototype\.close\s*=/.test(src), 'close() is not hooked');
  assert.ok(/client_close:\s*!!ws\.__captureClientClose/.test(src),
            'socket_close record does not carry client_close');
});

check('driver injects before navigating', () => {
  const src = fs.readFileSync(path.join(__dirname, 'driver.js'), 'utf8');
  const add = src.indexOf('addScriptToEvaluateOnNewDocument');
  const nav = src.indexOf("Page.navigate'");
  assert.ok(add !== -1, 'driver never installs the hook');
  assert.ok(nav !== -1, 'driver never navigates');
  assert.ok(add < nav, 'hook is installed after Page.navigate');
  assert.ok(/renderInject\(/.test(src), 'driver does not render the hook template');
  assert.ok(/hook never installed/.test(src), 'driver does not verify the hook came up');
});

if (failures.length) {
  console.log(`inject: ${failures.length} failure(s)`);
  for (const f of failures) console.log(`FAIL: ${f}`);
  process.exit(1);
}
console.log('inject: PASS');
