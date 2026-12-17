/* Runs the Start-tab bridge tools (bridge-tools.js, start.js) in a fake browser: the job poller with its states and
   stops, the payload, the form-touched flag that holds back the auto-refresh, and a saved driver that no longer fits.
   Run: node tests/static/test_bridge_tools.js */
'use strict';
const path = require('path');
const assert = require('assert');
const { browser, load } = require('./fakedom');

const STATIC = path.join(__dirname, '..', '..', 'app', 'static');
const tests = [];
const test = (name, fn) => tests.push([name, fn]);

// a fake browser with bridge-tools.js loaded and a job route that answers from a list of states
function setup(states = []) {
  const b = browser();
  load(b, path.join(STATIC, 'bridge-tools.js'));
  b.jobId = 'job-1';
  b.routes['POST /api/bridge/job'] = () => ({ json: { id: b.jobId } });
  let i = 0;
  b.routes['GET /api/bridge/job'] = () => {
    const s = states[Math.min(i, states.length - 1)];
    i += 1;
    if (s instanceof Error) throw s;
    return typeof s === 'number' ? { status: s, json: {} } : { json: s };
  };
  b.polls = () => b.calls.filter(c => c.method === 'GET' && c.url.startsWith('/api/bridge/job')).length;
  return b;
}
const WACHT = { staat: 'wacht', soort: 'test', resultaat: null };
const BEZIG = { staat: 'bezig', soort: 'test', resultaat: null };
const KLAAR = { staat: 'klaar', soort: 'test', resultaat: { ok: true, lezing: { soc: 64, w: 350 }, ms: 120 } };

function tools(b, o = {}) {
  const BT = b.window.BridgeTools;
  const g = BT.gereedschap({
    slot: 'accus', rol: 'battery', naam: 'accu-1', driver: 'mijn_accu', d: { eigen: true, zoeken: true },
    lees: () => ({ driver: 'mijn_accu', settings: { host: '192.0.2.5', wachtwoord: '***' } }), hostVeld: () => null, ...o,
  });
  const wrap = b.document.createElement('div');
  wrap.append(g);
  b.document.body.append(wrap);
  return { g, wrap, status: g.find('.bt-status')[0], uit: g.find('.bt-uit')[0], knop: tekst => g.byText(tekst).find(e => e.tagName === 'BUTTON') };
}
const start = async (b, x, knop = 'bt.test') => { x.knop(knop).click(); await b.flush(); };

test('a test sends the config name for a battery and a solar inverter, not for the meter', async () => {
  for (const [slot, naam] of [['accus', 'accu-1'], ['zon', 'zon-2'], ['meter', null]]) {
    const b = setup([WACHT]);
    const x = tools(b, { slot, naam });
    await start(b, x);
    const post = b.calls.find(c => c.method === 'POST');
    assert.strictEqual(post.url, '/api/bridge/job');
    assert.strictEqual(post.headers['X-Laadplanner'], '1');
    assert.strictEqual(post.body.soort, 'test');
    assert.strictEqual(post.body.slot, slot);
    assert.deepStrictEqual(post.body.settings, { host: '192.0.2.5', wachtwoord: '***' });
    if (naam) assert.strictEqual(post.body.naam, naam); else assert.ok(!('naam' in post.body));
    b.window.BridgeTools.stop();
  }
});

test('wacht, bezig, klaar: status words, one poll a second, then the reading with the sign line', async () => {
  const b = setup([WACHT, BEZIG, KLAAR]);
  const x = tools(b);
  await start(b, x);
  assert.strictEqual(x.status.textContent, 'bt.wachten');
  assert.strictEqual(b.polls(), 1);
  await b.advance(999);
  assert.strictEqual(b.polls(), 1);
  await b.advance(1);
  assert.strictEqual(x.status.textContent, 'bt.bezig');
  await b.advance(1000);
  assert.strictEqual(x.status.textContent, 'bt.klaar');
  assert.ok(x.uit.textContent.includes('+350 W'));
  assert.ok(x.uit.textContent.includes('bt.teken.accu_laadt'));
  await b.advance(5000);
  assert.strictEqual(b.polls(), 3);   // stopped
});

test('a failed reading shows the error as text, not as a done state', async () => {
  const b = setup([{ staat: 'klaar', soort: 'test', resultaat: { ok: false, fout: '<b>kapot</b>' } }]);
  const x = tools(b);
  await start(b, x);
  assert.strictEqual(x.status.textContent, '');
  const alert = x.uit.find('p')[0];
  assert.strictEqual(alert.getAttribute('role'), 'alert');
  assert.ok(alert.textContent.includes('<b>kapot</b>'));
  assert.strictEqual(x.uit.find('b').length, 0);
});

test('verlopen means the bridge did not answer; verlopen without a kind means the job is lost', async () => {
  let b = setup([WACHT, { staat: 'verlopen', soort: 'test', resultaat: null }]);
  let x = tools(b);
  await start(b, x);
  await b.advance(1000);
  assert.strictEqual(x.status.textContent, 'bt.reageert_niet');
  b = setup([{ staat: 'verlopen', soort: null, resultaat: null }]);
  x = tools(b);
  await start(b, x);
  assert.strictEqual(x.status.textContent, 'bt.taak_kwijt');
});

test('a job that expired after the bridge picked it up blames the device, not the bridge', async () => {
  let b = setup([WACHT, BEZIG, { staat: 'verlopen', soort: 'test', resultaat: null, opgehaald: true }]);
  let x = tools(b);
  await start(b, x);
  await b.advance(2000);
  assert.strictEqual(x.status.textContent, 'bt.apparaat_stil');
  // the server's flag alone is enough (the page never saw it busy)
  b = setup([WACHT, { staat: 'verlopen', soort: 'test', resultaat: null, opgehaald: true }]);
  x = tools(b);
  await start(b, x);
  await b.advance(1000);
  assert.strictEqual(x.status.textContent, 'bt.apparaat_stil');
});

test('a job picked up late is not cut off by the 60 s pickup limit of the page', async () => {
  const states = [...Array(59).fill(WACHT), ...Array(40).fill(BEZIG), KLAAR];
  const b = setup(states);
  const x = tools(b);
  await start(b, x);
  await b.advance(70000);
  assert.strictEqual(x.status.textContent, 'bt.bezig');   // 11 s busy after 59 s waiting: still waiting for it
  await b.advance(30000);
  assert.strictEqual(x.status.textContent, 'bt.klaar');
  // busy for longer than the server allows: the page stops by itself and blames the device
  const c = setup([BEZIG]);
  const y = tools(c);
  await start(c, y);
  await c.advance(49000);
  assert.strictEqual(y.status.textContent, 'bt.bezig');
  await c.advance(1000);
  assert.strictEqual(y.status.textContent, 'bt.apparaat_stil');
});

test('after 60 s of waiting the page says the bridge does not answer and stops polling', async () => {
  const b = setup([WACHT]);
  const x = tools(b);
  await start(b, x);
  await b.advance(59000);
  assert.strictEqual(x.status.textContent, 'bt.wachten');
  await b.advance(1000);
  assert.strictEqual(x.status.textContent, 'bt.reageert_niet');
  const n = b.polls();
  await b.advance(10000);
  assert.strictEqual(b.polls(), n);
  assert.ok(n >= 60 && n <= 62, n);
});

test('a new test elsewhere replaces the running one, which stops and says so', async () => {
  const b = setup([WACHT]);
  const a = tools(b), c = tools(b, { naam: 'accu-2' });
  await start(b, a);
  await b.advance(2000);
  b.jobId = 'job-2';
  await start(b, c);
  assert.strictEqual(a.status.textContent, 'bt.vervangen');
  const urls = () => b.calls.filter(x => x.method === 'GET').map(x => x.url);
  const before = urls().filter(u => u.endsWith('job-1')).length;
  await b.advance(5000);
  assert.strictEqual(urls().filter(u => u.endsWith('job-1')).length, before);
  assert.ok(urls().filter(u => u.endsWith('job-2')).length >= 5);
});

test('polling stops when the tab is hidden or the step is redrawn', async () => {
  for (const weg of [x => { x.wrap.hidden = true; }, x => x.wrap.remove()]) {
    const b = setup([WACHT]);
    const x = tools(b);
    await start(b, x);
    weg(x);
    const n = b.polls();
    await b.advance(5000);
    assert.strictEqual(b.polls(), n);
  }
});

test('poll failures are not blamed on the bridge', async () => {
  const cases = [
    [[401], 1, 'bt.dashboard_login'],
    [[404], 1, 'bt.taak_kwijt'],
    [[500, 500, 500], 3, 'bt.dashboard_stil'],
    [[new TypeError('network'), new TypeError('network'), new TypeError('network')], 3, 'bt.dashboard_stil'],
  ];
  for (const [states, polls, text] of cases) {
    const b = setup(states);
    const x = tools(b);
    await start(b, x);
    await b.advance(10000);
    assert.strictEqual(x.status.textContent, text, text);
    assert.strictEqual(b.polls(), polls, text);
  }
  // two failures and then an answer: the count starts again
  const b = setup([500, 500, WACHT, 500, 500, KLAAR]);
  const x = tools(b);
  await start(b, x);
  await b.advance(5000);
  assert.strictEqual(x.status.textContent, 'bt.klaar');
});

test('a refused start shows the server text; the retype-password refusal in plain words', async () => {
  const b = setup([WACHT]);
  b.routes['POST /api/bridge/job'] = () => ({ status: 400, json: { fout: 'Vul het wachtwoord opnieuw in: een instelling van dit apparaat is gewijzigd' } });
  const x = tools(b);
  await start(b, x);
  assert.strictEqual(x.uit.textContent, 'bt.wachtwoord_opnieuw');
  assert.strictEqual(x.uit.find('p')[0].getAttribute('role'), 'alert');
  b.routes['POST /api/bridge/job'] = () => ({ status: 400, json: { fout: 'Test: onbekende driver' } });
  await start(b, x);
  assert.ok(x.uit.textContent.startsWith('bt.niet_gestart'));
  assert.ok(x.uit.textContent.includes('Test: onbekende driver'));
  assert.strictEqual(b.polls(), 0);
});

test('changed form values clear a test result but keep a search list', async () => {
  const b = setup([KLAAR]);
  const x = tools(b);
  await start(b, x);
  assert.ok(x.uit.textContent.includes('bt.gelezen'));
  x.g.wis();
  assert.strictEqual(x.uit.textContent, '');
  assert.strictEqual(x.status.textContent, '');
  const zoek = setup([{ staat: 'klaar', soort: 'zoek', resultaat: { ok: true, gevonden: [{ naam: 'v', host: '192.0.2.40', info: '' }] } }]);
  const y = tools(zoek);
  await start(zoek, y, 'bt.zoek');
  assert.ok(y.uit.textContent.includes('192.0.2.40'));
  y.g.wis();
  assert.ok(y.uit.textContent.includes('192.0.2.40'));
});

// ---------- start.js in the fake browser ----------
async function startTab(config, velden) {
  const b = setup([KLAAR]);
  load(b, path.join(STATIC, 'start.js'));
  for (const id of ['start-stappen', 'start-sub']) b.document.body.append(Object.assign(b.document.createElement('div'), { id }));
  const meter = { rol: 'meter', verified: false, eigen: false, zoeken: false, velden: [{ key: 'host', label: 'Host', kind: 'text', default: null, required: true }] };
  const accu = { rol: 'battery', verified: false, eigen: true, zoeken: false, velden: velden || [{ key: 'host', label: 'Host', kind: 'text', default: null, required: true }] };
  Object.assign(b.routes, {
    'GET /api/sturing': () => ({ json: { kan_wijzigen: true, sturen: false } }),
    'GET /api/status': () => ({ json: { controles: [] } }),
    'GET /api/instellingen': () => ({ json: { voorbeelden: [], profiel: { batteries: [] }, velden: { max_accus: 2 } } }),
    'GET /api/v1/koppeling': () => ({ status: 403, json: {} }),
    'GET /api/bridge': () => ({ json: { config, drivers: { homewizard_p1: meter, mijn_accu: accu }, accus: ['accu-1'], fouten: [], bridge_gezien: null } }),
    'POST /api/v1/bridge': body => { b.saved = body; return { status: 400, json: { fout: 'nee' } }; },
  });
  await b.window.Start.laad();
  await b.flush();
  return b;
}

test('the auto-refresh skips Start only while its bridge form is touched', async () => {
  const b = await startTab(null);
  const S = b.window.Start;
  assert.strictEqual(S.magVerversen('start'), true);
  assert.strictEqual(S.magVerversen('instellingen'), false);
  b.document.getElementById('br-meter-driver').dispatch('input');
  assert.strictEqual(S.bezet(), true);
  assert.strictEqual(S.magVerversen('start'), false);
  assert.strictEqual(S.magVerversen('nu'), true);
  await S.laad();
  assert.strictEqual(S.magVerversen('start'), true);
});

test('typing in a row clears its test result', async () => {
  const b = await startTab({ meter: null, zon: [], accus: [{ naam: 'accu-1', driver: 'mijn_accu', settings: { host: 'h' } }] });
  const rij = b.document.getElementById('br-accu-0-driver').closest('.bridge-rij');
  rij.byText('bt.test').find(e => e.tagName === 'BUTTON').click();
  await b.flush();
  const uit = rij.find('.bt-uit')[0];
  assert.ok(uit.textContent.includes('bt.gelezen'));
  assert.strictEqual(b.calls.find(c => c.method === 'POST' && c.url === '/api/bridge/job').body.naam, 'accu-1');
  b.document.getElementById('br-accu-0-host').dispatch('input');
  assert.strictEqual(uit.textContent, '');
});

test('a saved driver of another role is shown as not fitting and kept on save', async () => {
  const b = await startTab({ meter: null, zon: [], accus: [{ naam: 'accu-1', driver: 'homewizard_p1', settings: { host: 'h' } }] });
  const select = b.document.getElementById('br-accu-0-driver');
  assert.strictEqual(select.value, 'homewizard_p1');
  assert.ok(select.options[select.selectedIndex].textContent.startsWith('bt.past_niet '));
  const rij = select.closest('.bridge-rij');
  assert.ok(rij.textContent.includes('bt.past_niet_uitleg'));
  assert.strictEqual(rij.find('.bt-knop').length, 0);
  b.document.body.byText('start.bridge_opslaan').find(e => e.tagName === 'BUTTON').click();
  await b.flush();
  assert.deepStrictEqual(b.saved.accus, [{ naam: 'accu-1', driver: 'homewizard_p1', settings: { host: 'h' } }]);
});

test('a masked number setting round-trips from a password input; a retyped one is sent as a number', async () => {
  const veld = (key, kind) => ({ key, label: key, kind, default: null, required: false });
  const velden = [veld('host', 'text'), veld('pin', 'number'), veld('interval_s', 'number'), veld('api_key', 'password')];
  const opgeslagen = { naam: 'accu-1', driver: 'mijn_accu', settings: { host: 'h', pin: '***', interval_s: 30, api_key: '***' } };
  let b = await startTab({ meter: null, zon: [], accus: [opgeslagen] }, velden);
  const input = key => b.document.getElementById('br-accu-0-' + key);
  assert.strictEqual(input('pin').type, 'password');     // '***' in a number field: kept, so the server restores it
  assert.strictEqual(input('pin').value, '***');
  assert.strictEqual(input('interval_s').type, 'number');
  assert.strictEqual(input('interval_s').value, '30');
  assert.strictEqual(input('api_key').type, 'password');
  const opslaan = () => b.document.body.byText('start.bridge_opslaan').find(e => e.tagName === 'BUTTON').click();
  opslaan();
  await b.flush();
  assert.deepStrictEqual(b.saved.accus[0].settings, { host: 'h', pin: '***', interval_s: 30, api_key: '***' });
  input('pin').value = ' 4321 ';
  opslaan();
  await b.flush();
  assert.strictEqual(b.saved.accus[0].settings.pin, 4321);
});

test('a save refused because a saved password would go to a changed device says so in plain words', async () => {
  const b = await startTab({ meter: null, zon: [], accus: [{ naam: 'accu-1', driver: 'mijn_accu', settings: { host: 'h' } }] });
  const fout = () => b.document.body.find('p').find(p => p.className === 'bridge-fout' && p.getAttribute('role') === 'alert');
  b.routes['POST /api/v1/bridge'] = () => ({ status: 400, json: { fout: 'Vul het wachtwoord opnieuw in: een instelling van dit apparaat is gewijzigd' } });
  b.document.body.byText('start.bridge_opslaan').find(e => e.tagName === 'BUTTON').click();
  await b.flush();
  assert.strictEqual(fout().textContent, 'start.bridge_wachtwoord_opnieuw');
  b.routes['POST /api/v1/bridge'] = () => ({ status: 400, json: { fout: 'Accu accu-1: Host ontbreekt' } });
  b.document.body.byText('start.bridge_opslaan').find(e => e.tagName === 'BUTTON').click();
  await b.flush();
  assert.strictEqual(fout().textContent, 'Accu accu-1: Host ontbreekt');
});

(async () => {
  let ok = 0;
  for (const [name, fn] of tests) {
    try { await fn(); ok += 1; } catch (e) { console.log('FAIL ' + name + '\n  ' + (e && e.stack || e)); }
  }
  console.log(ok + '/' + tests.length + ' passed');
  process.exit(ok === tests.length ? 0 : 1);
})();
