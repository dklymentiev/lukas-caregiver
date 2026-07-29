// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 Dmytro Klymentiev and contributors
//
// Acceptance criteria for task #2980, the page half.
//
// WHY THIS RUNS THE REAL PAGE AND NOT A COPY OF IT: the failure was not in the idea of
// the burst, it was in the exact code the phone was handed. The camera block is cut out
// of index.html as shipped and executed against stubbed browser objects, so a fix that
// exists only in a test file cannot pass.
//
// Usage:  node camera_burst_test.js <path-or-url-of-index.html>
//   INDEX=https://staging.lukas.chat/  node camera_burst_test.js

const fs = require('fs');
const vm = require('vm');

const target = process.argv[2] || process.env.INDEX || '/opt/lukas-staging/voice/frontend/index.html';

let fails = 0;
function rec(id, ok, detail) {
  if (!ok) fails++;
  console.log(`${ok ? 'PASS' : 'FAIL'}\t${id}\t${detail || ''}`);
}

async function loadPage() {
  if (/^https?:\/\//.test(target)) {
    const res = await fetch(target);
    if (!res.ok) throw new Error(`fetching ${target}: ${res.status}`);
    return await res.text();
  }
  return fs.readFileSync(target, 'utf8');
}

function cutCameraBlock(html) {
  const start = html.indexOf('var camStream = null;');
  if (start < 0) throw new Error('camera block not found: "var camStream = null;"');
  const fnAt = html.indexOf('function takeCameraBurst(opts) {', start);
  if (fnAt < 0) throw new Error('takeCameraBurst not found');
  const end = html.indexOf('\n}\n', fnAt);
  if (end < 0) throw new Error('takeCameraBurst has no closing brace at column 0');
  return html.slice(start, end + 3);
}

// One sandbox per case: state left over from a previous burst is exactly the bug being
// tested, so it must not leak between cases.
function makeSandbox(opts) {
  const sent = [];
  let gumCalls = 0;
  let liveIntervals = 0;
  const videos = [];

  const sandbox = {
    console,
    Promise,
    JSON,
    Math,
    String,
    setTimeout,
    clearTimeout,
    setInterval: (fn, ms) => { liveIntervals++; const h = setInterval(fn, ms); return h; },
    clearInterval: (h) => { if (h) { liveIntervals--; clearInterval(h); } },
    navigator: {
      mediaDevices: {
        getUserMedia: () => {
          gumCalls++;
          return new Promise((resolve, reject) => {
            setTimeout(() => {
              if (opts.denyCamera) return reject(Object.assign(new Error('denied'), { name: 'NotAllowedError' }));
              resolve({
                getVideoTracks: () => [{ stop() {}, getCapabilities: () => ({}) }],
                getTracks: () => [{ stop() {} }],
              });
            }, opts.gumDelayMs === undefined ? 50 : opts.gumDelayMs);
          });
        },
      },
    },
    document: {
      createElement: (tag) => {
        if (tag === 'video') {
          const v = {
            setAttribute() {},
            muted: false,
            srcObject: null,
            videoWidth: 0,
            videoHeight: 0,
            onloadedmetadata: null,
            play: () => Promise.resolve(),
          };
          videos.push(v);
          // A real element reports its size a moment after play(). "neverSized" is the
          // phone that played and never did, which is what nine looks in a row hit.
          if (!opts.neverSized) {
            setTimeout(() => {
              v.videoWidth = 1280;
              v.videoHeight = 720;
              if (v.onloadedmetadata) v.onloadedmetadata();
            }, opts.sizeDelayMs === undefined ? 30 : opts.sizeDelayMs);
          }
          return v;
        }
        return {
          width: 0, height: 0,
          getContext: () => ({ drawImage() {} }),
          toDataURL: () => 'data:image/jpeg;base64,QUFB',
        };
      },
      addEventListener() {},
    },
    ws: { send: (s) => sent.push(JSON.parse(s)) },
    addDbgEvent: () => {},
  };
  sandbox.window = sandbox;
  const ctx = vm.createContext(sandbox);
  return { ctx, sent, stats: () => ({ gumCalls, liveIntervals }), sandbox };
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const typesOf = (sent) => sent.map((m) => m.type);

async function main() {
  const html = await loadPage();
  const block = cutCameraBlock(html);
  console.log(`# source: ${target} (${block.length} bytes of camera code)\n`);

  // ---- CRIT-1: two overlapping looks share ONE camera, and neither starves the other.
  {
    const { ctx, sent, stats } = makeSandbox({ gumDelayMs: 800 });
    vm.runInContext(block, ctx);
    vm.runInContext('takeCameraBurst({ req: 1 })', ctx);
    await sleep(300);
    vm.runInContext('takeCameraBurst({ req: 2 })', ctx);
    await sleep(4200);
    const s = stats();
    rec('CRIT-1a', s.gumCalls === 1, `getUserMedia called ${s.gumCalls}x (want 1)`);
    const chunks = sent.filter((m) => m.type === 'image_chunk');
    rec('CRIT-1b', chunks.length === 2,
        `${chunks.length} frames sent (want 2: neither burst starved the other)`);
    rec('CRIT-1c', sent.filter((m) => m.type === 'camera_failed').length === 0,
        `camera_failed count ${sent.filter((m) => m.type === 'camera_failed').length} (want 0)`);
    rec('CRIT-1d', chunks.every((m) => m.req === 1 || m.req === 2) &&
                   new Set(chunks.map((m) => m.req)).size === 2,
        `frames carry their own look id: ${JSON.stringify(chunks.map((m) => m.req))}`);
  }

  // ---- CRIT-2: a video that never reports a size fails out loud, and stops ticking.
  {
    const { ctx, sent, stats } = makeSandbox({ neverSized: true });
    vm.runInContext(block, ctx);
    vm.runInContext('takeCameraBurst({ req: 7 })', ctx);
    await sleep(8600);
    const failed = sent.filter((m) => m.type === 'camera_failed');
    rec('CRIT-2a', failed.length === 1,
        `camera_failed sent ${failed.length}x (want 1): ${JSON.stringify(typesOf(sent))}`);
    rec('CRIT-2b', failed.length === 1 && failed[0].req === 7,
        `failure carries the look id (${failed.length ? failed[0].req : 'none'})`);
    rec('CRIT-2c', sent.filter((m) => m.type === 'image_chunk').length === 0,
        'nothing was described from a frame that never existed');
    const before = sent.length;
    await sleep(2000);
    rec('CRIT-2d', sent.length === before && stats().liveIntervals === 0,
        `after giving up: ${stats().liveIntervals} live intervals, ${sent.length - before} further messages (want 0/0)`);
  }

  // ---- CRIT-3: ten failed looks leave nothing ticking. This is the leak that made the
  // page get worse the longer she kept trying.
  {
    const { ctx, sent, stats } = makeSandbox({ neverSized: true });
    vm.runInContext(block, ctx);
    for (let i = 1; i <= 10; i++) vm.runInContext(`takeCameraBurst({ req: ${i} })`, ctx);
    await sleep(9000);
    rec('CRIT-3a', stats().liveIntervals === 0,
        `${stats().liveIntervals} live intervals after ten failed looks (want 0)`);
    rec('CRIT-3b', sent.filter((m) => m.type === 'camera_failed').length === 10,
        `${sent.filter((m) => m.type === 'camera_failed').length} failures reported (want 10: every look answered)`);
  }

  // ---- CRIT-4: the ordinary case still works, once, with its id, and says it is done.
  {
    const { ctx, sent } = makeSandbox({});
    vm.runInContext(block, ctx);
    vm.runInContext('takeCameraBurst({ req: 42 })', ctx);
    await sleep(4000);
    const chunks = sent.filter((m) => m.type === 'image_chunk');
    rec('CRIT-4a', chunks.length === 1 && chunks[0].req === 42,
        `${chunks.length} frame(s), req ${chunks.length ? chunks[0].req : 'none'} (want 1 / 42)`);
    rec('CRIT-4b', sent.some((m) => m.type === 'camera_done'),
        `camera_done sent: ${JSON.stringify(typesOf(sent))}`);
  }

  // ---- CRIT-5: a refused camera is still reported as refused, not as a silent failure.
  {
    const { ctx, sent } = makeSandbox({ denyCamera: true });
    vm.runInContext(block, ctx);
    vm.runInContext('takeCameraBurst({ req: 5 })', ctx);
    await sleep(1500);
    rec('CRIT-5', sent.some((m) => m.type === 'camera_denied'),
        `types: ${JSON.stringify(typesOf(sent))}`);
  }

  console.log(`\nRESULT: ${fails === 0 ? 'PASS' : 'FAIL'} (${fails} failing)`);
  process.exit(fails === 0 ? 0 : 1);
}

main().catch((e) => { console.error('ERROR', e); process.exit(2); });
