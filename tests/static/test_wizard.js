/* Runs the installation wizard (wizard.js with start.js and bridge-tools.js) in a fake browser with a small fake server.
   Run: node tests/static/test_wizard.js */
'use strict';
const path = require('path');
const fs = require('fs');
const assert = require('assert');
const { browser, load } = require('./fakedom');

const APP = path.join(__dirname, '..', '..', 'app');
const PRESETS = JSON.parse(fs.readFileSync(path.join(APP, 'presets', 'accus.json'), 'utf8')).accus;
const LEVERANCIERS = JSON.parse(fs.readFileSync(path.join(APP, 'presets', 'leveranciers.json'), 'utf8'));
const tests = [];
const test = (name, fn) => tests.push([name, fn]);
const HOST = { key: 'host', label: 'Address', kind: 'text', default: null, required: true };

// what a new container answers (the reference household until something is saved)
const PROFIEL = {
  batteries: [{ name: 'accu-2', min_pct: 12, capacity_kwh: 5.12, max_w: 2500, controlled: true }, { name: 'accu-1', min_pct: 30, capacity_kwh: 5.12, max_w: 2500, controlled: true }],
  main_fuse_a: 25, pv_kwp: 0, roof_azimuth: -30, roof_tilt: 30, price_source: 'frank', price_markup: 0.02, price_energy_tax: 0.11,
  fixed_price: 0.27, fixed_price_night: 0, fixed_feed_in: 0.05,
};

async function open(o = {}) {
  const b = browser();
  b.window.location = { port: '8095', hash: '' };
  b.server = { wizard: { stap: 'welkom', route: null, accu: null, klaar: false, ...o.wizard }, bevestigd: Boolean(o.bevestigd), profiel: o.profiel || PROFIEL,
    kan: o.kan !== false, proef: !o.echt, controles: [], bridge: { config: null, bridge_gezien: null }, apparaten: [], saved: [], strategie: null };
  const s = b.server;
  const view = () => ({ tonen: !s.wizard.klaar, stap: s.wizard.stap, route: s.wizard.route, accu: s.wizard.accu, accus: PRESETS, bevestigd: s.bevestigd, proef: s.proef, kan_wijzigen: s.kan });
  Object.assign(b.routes, {
    'GET /api/wizard': () => ({ json: view() }),
    'POST /api/wizard': body => { Object.assign(s.wizard, body); return { json: view() }; },
    'GET /api/instellingen': () => ({ json: { profiel: s.profiel, voorbeelden: [], leveranciers: LEVERANCIERS, velden: { max_accus: 8, keuzes: { price_source: { opties: { frank: '', dayahead_x: '', vast: '' } } } } } }),
    'POST /api/instellingen': body => { if (o.weiger) return { status: 400, json: { fout: o.weiger } }; s.saved.push(body.profiel); s.profiel = { ...s.profiel, ...body.profiel }; s.bevestigd = true; return { json: {} }; },
    'POST /api/sturing': body => { if ('sturen' in body) s.proef = body.sturen === false; else s.strategie = body.strategie; return { json: {} }; },
    'GET /api/sturing': () => ({ json: { kan_wijzigen: s.kan, sturen: false } }),
    'GET /api/status': () => ({ json: { controles: s.controles } }),
    'GET /api/v1/koppeling': () => ({ json: { url: 'http://192.168.1.20:8095', token: 'tok123' } }),
    'GET /api/v1/ontdek': () => ({ json: { apparaten: s.apparaten, keuze: null, accus: ['accu-1', 'accu-2'] } }),
    'GET /api/bridge': () => ({ json: { ...s.bridge, fouten: [], accus: s.profiel.batteries.map(x => x.name),
      drivers: { homewizard_p1: { rol: 'meter', velden: [HOST] }, marstek_ct: { rol: 'meter', zoeken: true, velden: [HOST] }, marstek_udp: { rol: 'battery', zoeken: true, velden: [HOST] } } } }),
    'POST /api/v1/bridge': body => { s.bridge.config = body; return { json: {} }; },
  });
  for (const f of ['bridge-tools.js', 'start.js', 'wizard.js']) load(b, path.join(APP, 'static', f), { location: b.window.location });
  b.sectie = b.document.createElement('section');
  for (const id of ['start-stappen', 'start-sub']) b.sectie.append(Object.assign(b.document.createElement('div'), { id }));
  b.document.body.append(b.sectie);
  await b.window.Start.laad();
  await b.flush();
  b.tekst = () => b.document.getElementById('start-stappen').textContent;
  b.knop = naam => b.document.body.byText(naam).find(e => e.tagName === 'BUTTON');
  b.klik = async naam => { const k = b.knop(naam); assert.ok(k, 'no button ' + naam + ' in ' + b.tekst().slice(0, 300)); if (!k.disabled) k.click(); await b.flush(); };
  b.kies = async waarde => { const r = b.document.body.all().find(e => e.tagName === 'INPUT' && e.type === 'radio' && e.value === waarde); r.checked = true; r.dispatch('change'); await b.flush(); };
  b.veld = label => b.document.body.find('.wiz-veld').filter(e => e.textContent.startsWith(label)).map(e => e.all().find(x => ['INPUT', 'SELECT'].includes(x.tagName)));
  b.zet = async (e, v) => { e.value = v; e.dispatch(e.tagName === 'SELECT' ? 'change' : 'input'); await b.flush(); };
  b.fout = () => b.document.body.find('.bridge-fout').filter(e => e.getAttribute('role') === 'alert').map(e => e.textContent).join('');
  return b;
}
const totContract = async (b, route = 'homey') => {
  await b.klik('wiz.beginnen'); await b.kies(route); await b.klik('wiz.verder'); await b.klik('wiz.verder'); await b.klik('wiz.verder');
};

test('a battery that never ran on real hardware says so', async () => {
  const b = await open();
  await b.klik('wiz.beginnen'); await b.kies('bridge'); await b.klik('wiz.verder');
  const label = id => b.document.body.all().find(e => e.tagName === 'LABEL' && e.all().some(x => x.tagName === 'INPUT' && x.value === id)).textContent;
  for (const p of PRESETS) assert.strictEqual(label(p.id).includes('wiz.niet_getest'), !p.getest, p.id);
});

test('a battery without a socket mode starts on its own circuit, and bigger expansions add up', async () => {
  const b = await open();
  const W = b.window.Wizard;
  const sessy = PRESETS.find(p => p.id === 'sessy');
  assert.strictEqual(W.metAantal([], 1, sessy)[0].max_w, sessy.vermogens.groep);
  assert.strictEqual(W.metModel([{ name: 'accu-1', min_pct: 12, capacity_kwh: 5.12, max_w: 800 }], sessy)[0].max_w, sessy.vermogens.groep);
  assert.deepStrictEqual(W.capaciteiten(PRESETS.find(p => p.id === 'zendure-2400-plus')).slice(0, 3), [2.4, 5.28, 8.16]);
  await b.klik('wiz.beginnen'); await b.kies('homey'); await b.klik('wiz.verder');
  await b.kies('sessy');
  const opties = b.veld('wiz.aansluiting')[0].all().filter(e => e.tagName === 'OPTION').map(e => e.value);
  assert.deepStrictEqual(opties, [String(sessy.vermogens.groep)]);
  assert.ok(b.tekst().includes('wiz.homey_andere_accu'));   // the Homey script only knows Marstek for sure
  await b.kies('marstek-venus-e');
  assert.ok(!b.tekst().includes('wiz.homey_andere_accu'));
});

test('below 13% is refused for a battery that does not guard 12% itself', async () => {
  const b = await open();
  await b.klik('wiz.beginnen'); await b.kies('bridge'); await b.klik('wiz.verder');
  await b.kies('sessy');
  await b.zet(b.veld('wiz.reserve')[0], '10');
  await b.klik('wiz.verder');
  assert.ok(b.fout().startsWith('wiz.reserve_te_laag'), b.fout());
  await b.zet(b.veld('wiz.reserve')[0], '13');
  await b.klik('wiz.verder');
  assert.strictEqual(b.fout(), '');
});

test('an own battery of 5.2 kWh is not renamed to a brand on a second visit', async () => {
  const own = { ...PROFIEL, batteries: [{ name: 'accu-1', min_pct: 20, capacity_kwh: 5.2, max_w: 3000, controlled: true }] };
  const b = await open({ bevestigd: true, profiel: own });
  assert.strictEqual(b.window.Wizard.beginAntwoorden({ accus: PRESETS, bevestigd: true, accu: null }, { profiel: own }).model, 'anders');
});

test('plug-in batteries add their power as well as their capacity', async () => {
  const b = await open();
  await b.klik('wiz.beginnen'); await b.kies('bridge'); await b.klik('wiz.verder');
  await b.kies('homewizard');
  await b.zet(b.veld('wiz.modules')[0], '5.38');
  assert.strictEqual(b.veld('wiz.aantal')[0].disabled, true);   // they are one battery together
  const vermogen = b.veld('wiz.aansluiting')[0];
  assert.deepStrictEqual(vermogen.all().filter(e => e.tagName === 'OPTION').map(e => e.value), ['1600']);
  await b.klik('wiz.verder'); await b.klik('wiz.verder'); await b.klik('wiz.opslaan');
  assert.strictEqual(b.server.saved[0].batteries[0].max_w, 1600);
});

test('two Marstek batteries with the least possible clicks', async () => {
  const b = await open();
  await b.klik('wiz.beginnen');
  await b.kies('homey');
  await b.klik('wiz.verder');
  assert.strictEqual(b.document.body.find('.wiz-accu').length, 1);
  await b.zet(b.veld('wiz.aantal')[0], '2');
  assert.strictEqual(b.document.body.find('.wiz-accu').length, 2);
  await b.klik('wiz.verder');
  await b.klik('wiz.verder');
  assert.strictEqual(b.server.saved.length, 0);     // nothing is saved before the contract
  await b.klik('wiz.opslaan');
  const p = b.server.saved[0];
  assert.deepStrictEqual(p.batteries, ['accu-1', 'accu-2'].map(name => ({ name, min_pct: 12, capacity_kwh: 5.12, max_w: 800, phase: 0, controlled: true })));   // 2500 W only when asked for
  assert.strictEqual(p.hardware_min_pct, 12);
  assert.strictEqual(p.main_fuse_a, 25);
  assert.strictEqual(p.price_source, 'frank');
  assert.strictEqual(b.server.strategie, 'maximale_besparing');
  assert.strictEqual(b.server.wizard.accu, 'marstek-venus-e');
  assert.strictEqual(b.server.wizard.stap, 'verbinden');
  assert.ok(b.tekst().includes('start.script_kop'));
  assert.ok(!b.tekst().includes('start.bridge_kop'));
});

test('an own circuit gives 2500 W and a reserve is kept per battery', async () => {
  const b = await open();
  await b.klik('wiz.beginnen'); await b.kies('bridge'); await b.klik('wiz.verder');
  await b.zet(b.veld('wiz.aantal')[0], '2');
  await b.zet(b.veld('wiz.aansluiting')[0], '2500');
  await b.zet(b.veld('wiz.reserve')[0], '30');
  await b.zet(b.veld('wiz.fase')[1], '3');
  await b.klik('wiz.verder'); await b.klik('wiz.verder'); await b.klik('wiz.opslaan');
  assert.deepStrictEqual(b.server.saved[0].batteries.map(x => [x.max_w, x.min_pct, x.phase]), [[2500, 30, 0], [800, 12, 3]]);
});

test('no link chosen, or an empty field: the wizard says so and stays', async () => {
  const b = await open();
  await b.klik('wiz.beginnen');
  await b.klik('wiz.verder');
  assert.strictEqual(b.fout(), 'wiz.kies_route');
  await b.kies('homey'); await b.klik('wiz.verder');
  await b.zet(b.veld('wiz.reserve')[0], '');
  await b.klik('wiz.verder');
  assert.ok(b.fout().startsWith('wiz.vul_alles'));
  assert.strictEqual(b.server.wizard.stap, 'accus');
});

test('another battery: own figures, and the planner guards the reserve itself', async () => {
  const b = await open();
  await b.klik('wiz.beginnen'); await b.kies('homey'); await b.klik('wiz.verder');
  await b.kies('anders');
  await b.zet(b.veld('wiz.capaciteit')[0], '9.6');
  await b.zet(b.veld('wiz.vermogen')[0], '4000');
  await b.klik('wiz.verder'); await b.klik('wiz.verder'); await b.klik('wiz.opslaan');
  const p = b.server.saved[0];
  assert.deepStrictEqual([p.batteries[0].capacity_kwh, p.batteries[0].max_w, p.hardware_min_pct], [9.6, 4000, 0]);
  assert.strictEqual(b.server.wizard.accu, null);
});

test('a battery with modules: the capacity is a choice, and it comes back', async () => {
  const b = await open();
  await b.klik('wiz.beginnen'); await b.kies('bridge'); await b.klik('wiz.verder');
  assert.strictEqual(b.veld('wiz.modules').length, 0);
  await b.kies('marstek-venus-a');
  assert.ok(b.tekst().includes('wiz.let_op.eigen_zon'));
  await b.zet(b.veld('wiz.modules')[0], '6.36');
  await b.zet(b.veld('wiz.aansluiting')[0], '1200');
  await b.klik('wiz.verder'); await b.klik('wiz.verder'); await b.klik('wiz.opslaan');
  assert.deepStrictEqual(b.server.saved[0].batteries.map(x => [x.capacity_kwh, x.max_w]), [[6.36, 1200]]);
  const W = b.window.Wizard, d = { profiel: { ...PROFIEL, batteries: [{ name: 'accu-1', capacity_kwh: 6.36 }] } };
  assert.strictEqual(W.beginAntwoorden({ bevestigd: true, accus: PRESETS, accu: 'marstek-venus-a' }, d).model, 'marstek-venus-a');
  assert.strictEqual(W.beginAntwoorden({ bevestigd: true, accus: PRESETS }, d).model, 'anders');   // not guessed
  assert.strictEqual(W.metModel([{ capacity_kwh: 5.12, max_w: 800 }], PRESETS.find(p => p.id === 'marstek-venus-d'))[0].capacity_kwh, 2.56);
  // two kinds with the same capacity: what was chosen before
  d.profiel.batteries[0].capacity_kwh = 5.12;
  assert.strictEqual(W.beginAntwoorden({ bevestigd: true, accus: PRESETS, accu: 'marstek-venus-e2' }, d).model, 'marstek-venus-e2');
});

test('house: no panels is not "unknown", and back keeps the answers', async () => {
  const b = await open();
  await b.klik('wiz.beginnen'); await b.kies('homey'); await b.klik('wiz.verder'); await b.klik('wiz.verder');
  await b.zet(b.veld('wiz.zekering')[0], '35');
  await b.zet(b.veld('wiz.kwp')[0], '4.1');
  await b.klik('wiz.verder'); await b.klik('wiz.terug_knop');
  assert.strictEqual(b.veld('wiz.zekering')[0].value, '35');
  assert.strictEqual(b.veld('wiz.kwp')[0].value, '4.1');
  await b.kies('nee');
  await b.klik('wiz.verder'); await b.klik('wiz.opslaan');
  const p = b.server.saved[0];
  assert.deepStrictEqual([p.main_fuse_a, p.pv_kwp, 'roof_azimuth' in p], [35, 0.01, false]);
});

test('contract: a supplier fills in its fee, a flat tariff only stores the sun', async () => {
  let b = await open();
  await totContract(b);
  await b.kies('dynamisch');
  await b.zet(b.veld('wiz.leverancier')[0], 'zonneplan');
  await b.klik('wiz.opslaan');
  assert.deepStrictEqual([b.server.saved[0].price_source, b.server.saved[0].price_markup, b.server.saved[0].price_energy_tax], ['dayahead_x', 0.0165, 0.11]);
  for (const [nacht, strategie] of [['', 'eigen_verbruik_zon'], ['0.21', 'maximale_besparing']]) {
    b = await open();
    await totContract(b);
    await b.kies('vast');
    await b.zet(b.veld('wiz.vast')[0], '0.29');
    await b.zet(b.veld('wiz.vast_nacht')[0], nacht);
    await b.klik('wiz.opslaan');
    assert.deepStrictEqual([b.server.saved[0].price_source, b.server.saved[0].fixed_price, b.server.saved[0].fixed_price_night], ['vast', 0.29, Number(nacht)]);
    assert.strictEqual(b.server.strategie, strategie);
  }
});

test('a refused profile shows the reason and stays on the step', async () => {
  const b = await open({ weiger: 'accu-1: Reserve (%): moet tussen 0 en 90 liggen' });
  await totContract(b);
  await b.klik('wiz.opslaan');
  assert.ok(b.fout().includes('moet tussen 0 en 90'));
  assert.strictEqual(b.server.wizard.stap, 'contract');
});

test('bridge: the lines for .env, then it goes on by itself with Marstek and P1 preselected', async () => {
  const b = await open({ wizard: { stap: 'verbinden', route: 'bridge', accu: 'marstek-venus-e' }, bevestigd: true });
  assert.ok(b.tekst().includes('wiz.bridge_wacht'));
  await b.klik('start.bridge_toon_token');
  let regels = b.document.body.find('.bridge-regels')[0].textContent;
  assert.strictEqual(regels, 'COMPOSE_PROFILES=bridge\nBRIDGE_NETWORK=host\nBRIDGE_URL=http://127.0.0.1:8095\nBRIDGE_TOKEN=tok123\nBRIDGE_LIVE=0');
  const linux = b.document.body.all().find(e => e.type === 'radio' && e.value === 'linux');
  linux.checked = false;
  await b.kies('desktop');
  regels = b.document.body.find('.bridge-regels')[0].textContent;
  assert.strictEqual(regels, 'COMPOSE_PROFILES=bridge\nBRIDGE_TOKEN=tok123\nBRIDGE_LIVE=0');
  await b.advance(5000);
  assert.ok(b.document.body.find('.bridge-regels')[0].textContent.includes('tok123'));   // waiting does not wipe the screen
  b.server.bridge.bridge_gezien = new b.DateNow().toISOString();
  await b.advance(5000);
  assert.ok(b.tekst().includes('wiz.bridge_gezien'));
  assert.strictEqual(b.document.getElementById('br-meter-driver').value, 'marstek_ct');
  assert.strictEqual(b.document.getElementById('br-accu-0-driver').value, 'marstek_udp');
  assert.strictEqual(b.document.getElementById('br-accu-1-driver').value, 'marstek_udp');
  await b.klik('wiz.verder');
  assert.strictEqual(b.fout(), 'wiz.bridge_eerst_opslaan');
  for (const [id, host] of [['br-meter', '192.0.2.1'], ['br-accu-0', '192.0.2.2'], ['br-accu-1', '192.0.2.3']]) b.document.getElementById(id + '-host').value = host;
  await b.klik('start.bridge_opslaan');
  assert.deepStrictEqual(b.server.bridge.config.accus.map(x => [x.naam, x.driver, x.settings.host]), [['accu-2', 'marstek_udp', '192.0.2.2'], ['accu-1', 'marstek_udp', '192.0.2.3']]);
  await b.klik('wiz.verder');
  assert.strictEqual(b.server.wizard.stap, 'controle');
});

test('homey: the devices appear by themselves once the script reported them', async () => {
  const b = await open({ wizard: { stap: 'verbinden', route: 'homey' }, bevestigd: true });
  assert.ok(b.tekst().includes('start.apparaten_leeg'));
  b.server.apparaten = [{ id: 'm', naam: 'P1', klasse: 'sensor', capabilities: ['measure_power'], gok: { rol: 'meter' } }];
  await b.advance(5000);
  assert.ok(b.tekst().includes('P1'));
  assert.ok(!b.tekst().includes('start.apparaten_leeg'));
});

test('the check follows the link and stops looking when the tab is hidden or the wizard is done', async () => {
  const b = await open({ wizard: { stap: 'controle', route: 'bridge' }, bevestigd: true });
  b.server.controles = [{ id: 'script', staat: 'fout' }, { id: 'meter', staat: 'wacht' }, { id: 'accu', staat: 'wacht', naam: 'accu-1' }];
  await b.advance(5000);
  assert.ok(b.tekst().includes('wiz.c.link_bridge_nee'));
  b.server.controles = [{ id: 'script', staat: 'ok', link: 'bridge' }, { id: 'meter', staat: 'ok' }, { id: 'accu', staat: 'ok', naam: 'accu-1', soc: 55.4 }, { id: 'bron', staat: 'fout', naam: 'frank' }];
  await b.advance(5000);
  assert.ok(b.tekst().includes('"soc":55'));
  assert.ok(b.tekst().includes('wiz.c.bron_nee'));
  assert.ok(b.tekst().includes('wiz.live.bridge_1'));
  const n = () => b.calls.filter(c => c.url === '/api/status').length;
  b.sectie.hidden = true;
  await b.advance(6000);
  const voor = n();
  await b.advance(30000);
  assert.strictEqual(n(), voor);
  b.sectie.hidden = false;
  await b.klik('wiz.klaar');
  assert.strictEqual(b.server.wizard.klaar, true);
  assert.strictEqual(b.window.location.hash, 'overzicht');
});

test('without a password there is only the explanation', async () => {
  const b = await open({ kan: false, wizard: { stap: 'huis' } });
  assert.ok(b.tekst().includes('start.wachtwoord_nodig'));
  assert.strictEqual(b.knop('wiz.beginnen').disabled, true);
});

test('skip gives the cards, with a button back to the wizard; auto-refresh waits while the wizard is open', async () => {
  const b = await open();
  assert.strictEqual(b.window.Start.magVerversen('start'), false);
  assert.strictEqual(b.window.Start.magVerversen('nu'), true);
  await b.klik('wiz.overslaan');
  assert.ok(b.tekst().includes('start.profiel_kop'));
  assert.strictEqual(b.window.Start.magVerversen('start'), true);
  await b.klik('wiz.start_knop');
  assert.ok(b.tekst().includes('wiz.kop.welkom'));
});

test('an existing installation sees its own settings and keeps its strategy', async () => {
  const profiel = { ...PROFIEL, main_fuse_a: 28, pv_kwp: 5.4, roof_azimuth: -30, batteries: PROFIEL.batteries.map(x => ({ ...x, max_w: 1800 })) };
  const b = await open({ bevestigd: true, profiel, wizard: { route: 'homey' } });
  await b.klik('wiz.beginnen'); await b.klik('wiz.verder');
  assert.deepStrictEqual(b.document.body.find('.wiz-accu').map(e => e.find('legend')[0].textContent), ['accu-1', 'accu-2']);
  assert.strictEqual(b.veld('wiz.aansluiting')[0].value, '1800');
  await b.klik('wiz.verder'); await b.klik('wiz.verder'); await b.klik('wiz.opslaan');
  const p = b.server.saved[0];
  assert.deepStrictEqual(p.batteries.map(x => [x.name, x.min_pct, x.max_w]), [['accu-1', 30, 1800], ['accu-2', 12, 1800]]);
  assert.deepStrictEqual([p.main_fuse_a, p.pv_kwp, p.roof_azimuth], [28, 5.4, -30]);
  assert.strictEqual(b.server.strategie, null);
});

test('a reload halfway goes back to the first answers instead of saving defaults', async () => {
  for (const stap of ['huis', 'contract']) {
    const b = await open({ wizard: { stap, route: 'homey', accu: 'marstek-venus-e' } });
    assert.ok(b.tekst().includes('wiz.kop.accus'), stap);
    await b.klik('wiz.verder');
    assert.ok(b.tekst().includes('wiz.kop.huis'));
  }
});

test('back from connecting shows what was saved', async () => {
  const b = await open();
  await b.klik('wiz.beginnen'); await b.kies('homey'); await b.klik('wiz.verder');
  await b.zet(b.veld('wiz.aantal')[0], '3');
  await b.klik('wiz.verder'); await b.klik('wiz.verder'); await b.klik('wiz.opslaan');
  await b.klik('wiz.terug_knop');
  assert.ok(b.tekst().includes('wiz.kop.contract'));
  await b.klik('wiz.terug_knop'); await b.klik('wiz.terug_knop');
  assert.strictEqual(b.document.body.find('.wiz-accu').length, 3);
});

test('an installation that is live says so, with a button back to trial', async () => {
  const b = await open({ echt: true, bevestigd: true, wizard: { stap: 'welkom', route: 'homey' } });
  assert.ok(b.tekst().includes('wiz.echt'));
  assert.ok(!b.tekst().includes('wiz.welkom_3'));
  await b.klik('start.zet_proef');
  assert.strictEqual(b.server.proef, true);
  assert.ok(b.tekst().includes('wiz.nu_proef'));
  const c = await open({ echt: true, bevestigd: true, wizard: { stap: 'controle', route: 'homey' } });
  assert.ok(c.tekst().includes('wiz.echt') && !c.tekst().includes('wiz.live_noot'));
});

test('an own profile of another make keeps every value that was not touched', async () => {
  const eigen = { name: 'zolder', min_pct: 15, capacity_kwh: 10, max_w: 4600, phase: 2, controlled: false };
  const b = await open({ bevestigd: true, profiel: { ...PROFIEL, batteries: [eigen] }, wizard: { route: 'homey', accu: 'marstek-venus-e' } });
  await b.klik('wiz.beginnen'); await b.klik('wiz.verder'); await b.klik('wiz.verder'); await b.klik('wiz.verder'); await b.klik('wiz.opslaan');
  assert.deepStrictEqual(b.server.saved[0].batteries, [eigen]);
  assert.ok(!('hardware_min_pct' in b.server.saved[0]));
});

test('a connect screen that fails to load once does not lock the wizard', async () => {
  const b = await open();
  await totContract(b);
  const goed = b.routes['GET /api/status'];
  b.routes['GET /api/status'] = () => { throw new Error('offline'); };
  await b.klik('wiz.opslaan');
  assert.strictEqual(b.fout(), 'wiz.geen_antwoord');
  b.routes['GET /api/status'] = goed;
  await b.klik('wiz.opslaan');
  assert.ok(b.tekst().includes('wiz.kop.verbinden'));
});

test('the old link that still reports is not taken for the new one', () => {
  const b = browser();
  for (const f of ['bridge-tools.js', 'start.js', 'wizard.js']) load(b, path.join(APP, 'static', f));
  const regel = (link, route) => b.window.Wizard.controleRegels([{ id: 'script', staat: 'ok', ...(link ? { link } : {}) }], route)[0][1];
  assert.deepStrictEqual([regel(null, 'bridge'), regel('bridge', 'bridge'), regel(null, 'homey'), regel('bridge', 'homey')], ['wacht', 'ok', 'ok', 'wacht']);
});

test('a double click does not skip a step', async () => {
  const b = await open();
  const k = b.knop('wiz.beginnen');
  k.click(); k.click();
  await b.flush();
  assert.strictEqual(b.server.wizard.stap, 'koppeling');
});

test('a dashboard that does not answer is reported and the button works again', async () => {
  const b = await open();
  const goed = b.routes['POST /api/wizard'];
  b.routes['POST /api/wizard'] = () => { throw new Error('offline'); };
  await b.klik('wiz.beginnen');
  assert.strictEqual(b.fout(), 'wiz.geen_antwoord');
  b.routes['POST /api/wizard'] = goed;
  await b.klik('wiz.beginnen');
  assert.strictEqual(b.server.wizard.stap, 'koppeling');
});

(async () => {
  let ok = 0;
  for (const [name, fn] of tests) {
    try { await fn(); ok += 1; } catch (e) { console.log('FAIL ' + name + '\n  ' + (e && e.stack || e)); }
  }
  console.log(ok + '/' + tests.length + ' passed');
  process.exit(ok === tests.length ? 0 : 1);
})();
