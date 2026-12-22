// Runs homey/Accu-Uitvoerder.js outside Homey: fake devices, variables, flow cards and clock.
const fs = require('fs');
const path = require('path');

const SCRIPT = fs.readFileSync(path.join(__dirname, '../../homey/Accu-Uitvoerder.js'), 'utf8');
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;

// devices: { id: { capability: value } }; failing: device ids whose flow cards throw; returns { summary, cards, store, request }
// nativeAuto: the batteries use their own AUTO (the old script did), to compare with the old script's cards
// batteries: JavaScript source of another BATTERIES list, to test another driver or household
async function runLink({ url = 'http://container', devices, store = {}, fetch, nowMs = Date.now(), live = true, failing = [], args = [], batteries = null, nativeAuto = false, mainFuseA = 25 }) {
  const code = SCRIPT.replace("const CONTAINER_URL = '';", `const CONTAINER_URL = '${url}';`)
    .replace("const CONTAINER_TOKEN = '';", "const CONTAINER_TOKEN = 'test';")
    .replace('const LIVE = false;', `const LIVE = ${live};`)
    .replace('const MAIN_FUSE_A = 25;', `const MAIN_FUSE_A = ${mainFuseA};`)
    .replace(/const BATTERIES = \[[\s\S]*?\n\];/, m => (batteries ? `const BATTERIES = ${batteries};` : nativeAuto ? m.replace(/driver: 'marstek_venus',/g, "driver: 'marstek_venus', autoMethod: 'native',") : m));
  class FakeDate extends Date {
    constructor(...args) { if (args.length) super(...args); else super(nowMs); }
    static now() { return nowMs; }
  }
  const cards = [], sets = [];
  const asCaps = o => Object.fromEntries(Object.entries(o || {}).map(([k, v]) => [k, { value: v }]));
  const Homey = {
    devices: {
      getDevices: async () => Object.fromEntries(Object.entries(devices).map(([id, caps]) => [id, { id, name: 'Apparaat ' + id, class: 'other', driverId: 'x', capabilities: Object.keys(caps) }])),
      getDevice: async ({ id }) => ({ capabilitiesObj: asCaps(devices[id]) }),
      setCapabilityValue: async o => { if (failing.includes(o.deviceId)) throw new Error('apparaat reageert niet'); sets.push(o); },
    },
    flow: { runFlowCardAction: async a => { if (failing.some(id => a.id.includes(id))) throw new Error('apparaat reageert niet'); cards.push({ id: a.id.replace('homey:device:', ''), args: a.args }); } },
  };
  const global = { get: k => store[k], set: (k, v) => { store[k] = v; } };
  let request = null;
  const spy = async (u, options) => { request = { url: u, body: JSON.parse(options.body), headers: options.headers }; return fetch(u, options); };
  // short waits (retries) pass at once; the long one is the request timeout and must not win the race
  const wait = ms => (ms >= 5000 ? new Promise(resolve => { const t = setTimeout(resolve, ms); t.unref(); }) : Promise.resolve());
  const fn = new AsyncFunction('Homey', 'global', 'fetch', 'console', 'wait', 'Date', 'args', code);
  const summary = await fn(Homey, global, spy, { log: m => { if (process.env.DEBUG) console.log('   log: ' + m); } }, wait, FakeDate, args);
  return { summary, cards, sets, store, request };
}

module.exports = { runLink };
