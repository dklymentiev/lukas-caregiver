// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 Dmytro Klymentiev and contributors
//
// Task #2982, as a lint over the shipped page. NOT a behavioural test.
//
// WHAT THIS CAN AND CANNOT SAY. The duplicate session came from one connect() that was
// not behind a check on `active`: the microphone permission promise resolved after
// stop() had already run and opened a socket nobody owned. Proving the fix behaviourally
// needs a browser tapping a real orb; what is checked here is the invariant that made it
// possible in the first place, so it cannot come back unnoticed.
//
// Usage: node socket_guard_test.js <path-or-url-of-index.html>

const fs = require('fs');

const target = process.argv[2] || process.env.INDEX || '/opt/lukas-staging/voice/frontend/index.html';
let fails = 0;
function rec(id, ok, detail) {
  if (!ok) fails++;
  console.log(`${ok ? 'PASS' : 'FAIL'}\t${id}\t${detail || ''}`);
}

async function load() {
  if (/^https?:\/\//.test(target)) {
    const res = await fetch(target);
    if (!res.ok) throw new Error(`fetching ${target}: ${res.status}`);
    return await res.text();
  }
  return fs.readFileSync(target, 'utf8');
}

(async () => {
  const html = await load();
  const lines = html.split('\n');

  // Every call to connect() must be conditional on the call still being wanted. The
  // definition line and comments do not count as calls.
  const callSites = [];
  lines.forEach((line, i) => {
    if (!/\bconnect\(\)/.test(line)) return;
    if (/function\s+connect\s*\(/.test(line)) return;
    if (/^\s*\/\//.test(line)) return;
    if (/\.\s*connect\(\)/.test(line)) return;      // audio graph .connect(), not ours
    callSites.push({ n: i + 1, text: line.trim() });
  });
  rec('SOCK-1', callSites.length > 0, `${callSites.length} call sites of connect() found`);

  const unguarded = callSites.filter((c) => !/if\s*\(\s*active\s*\)/.test(c.text));
  rec('SOCK-2', unguarded.length === 0,
      unguarded.length === 0
        ? `all ${callSites.length} guarded by if (active)`
        : `unguarded: ${unguarded.map((c) => `line ${c.n}: ${c.text}`).join(' | ')}`);

  // A new socket must not leave the previous one open and billed.
  const connectBody = html.slice(html.indexOf('function connect() {'),
                                 html.indexOf('function connect() {') + 600);
  rec('SOCK-3', /if\s*\(ws\)\s*\{[^}]*ws\.close\(\)/.test(connectBody),
      'connect() closes any socket still open before opening a new one');

  // The voice-change path must put intentionalClose back, or a later real disconnect
  // never reconnects and the call simply stops.
  const vc = html.indexOf('localStorage.setItem("lukas_voice"');
  const vcBlock = vc >= 0 ? html.slice(vc, vc + 500) : '';
  rec('SOCK-4', /intentionalClose\s*=\s*false/.test(vcBlock),
      vc >= 0 ? 'the voice-change path resets intentionalClose' : 'voice-change path not found');

  console.log(`\nRESULT: ${fails === 0 ? 'PASS' : 'FAIL'} (${fails} failing)`);
  process.exit(fails === 0 ? 0 : 1);
})().catch((e) => { console.error('ERROR', e); process.exit(2); });
