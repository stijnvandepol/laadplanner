// Tests of homey/Accu-Uitvoerder.js with a fake Homey and a fake container.
const assert = require('assert');
const { runLink } = require('./harness');

const V1 = 'homey-id-venus1', V2 = 'homey-id-venus2', P1 = 'homey-id-p1';
const NOW = Date.parse('2026-12-09T09:31:12Z');
const QUARTER = '2026-12-09T09:30';
const UNTIL = '2026-12-09T09:47:00Z';

const devices = ({ soc = [50, 50], temp = 4, amps = [1, 1, 1], net = 800, w = [0, 0] } = {}) => ({
  [V1]: { measure_battery: soc[0], measure_temperature: temp, measure_power_ongrid: w[0], last_message_received: 10, 'meter_power.imported': 30.1 },
  [V2]: { measure_battery: soc[1], measure_temperature: temp, measure_power_ongrid: w[1], last_message_received: 10 },
  [P1]: { measure_power: net, 'measure_current.l1': amps[0], 'measure_current.l2': amps[1], 'measure_current.l3': amps[2], 'meter_power.consumed': 21400.5 },
  'homey-id-pv-garage': { measure_power: 240 },
});
const command = (naam, actie, vermogen_w = 0) => ({ naam, actie, vermogen_w, geldig_tot: UNTIL, reden: 'test' });
const answer = (opdrachten, extra = {}) => ({
  v: 1, gemaakt: '2026-12-09T09:31:00Z', strategie: 'maximale_besparing', opdrachten, adviezen: [],
  plan: [[QUARTER, 'LADEN', 2500, 40, 0.28, 600, 0, Object.fromEntries(opdrachten.map(o => [o.naam, o.actie]))], ['2026-12-09T09:45', 'VASTHOUDEN', 0, 45, 0.3, 600, 0]],
  ...extra,
});
const ok = body => async () => ({ ok: true, status: 200, json: async () => body });
const down = async () => { throw new Error('ECONNREFUSED'); };
const cardsOf = r => r.cards.filter(c => c.id.includes('marstek')).map(c => c.id.split(':')[0].replace('homey-id-', '') + ' ' + c.id.split(':')[1].replace('marstek_', '') + (c.args.power != null ? ' ' + c.args.power : ''));
const notices = r => r.cards.filter(c => c.id.includes('notification')).map(c => c.args.text);

const normal = answer([command('accu-1', 'LADEN', 2500), command('accu-2', 'AUTO')]);
const tests = {
  async 'sends a protocol v1 request with logical names'() {
    const r = await runLink({ devices: devices(), fetch: ok(normal), nowMs: NOW });
    const b = r.request.body;
    assert.strictEqual(r.request.url, 'http://container/api/v1/stap');
    assert.strictEqual(r.request.headers.Authorization, 'Bearer test');
    assert.deepStrictEqual([b.v, b.kwartier, b.koppeling, b.historie], [1, QUARTER, 'homeyscript 1.4', null]);
    assert.deepStrictEqual(b.meting.meter, { net_w: 800, afname_kwh: 21400.5, teruglevering_kwh: null, fasen_a: [1, 1, 1] });
    assert.deepStrictEqual(b.meting.zon, [{ naam: 'zon-garage', w: 240 }, { naam: 'zon-huis', w: null }]);
    assert.deepStrictEqual(b.meting.accus.map(a => a.naam), ['accu-1', 'accu-2']);
    assert.strictEqual(b.meting.accus[0].geladen_kwh, 30.1);
    assert.strictEqual(JSON.stringify(b).includes('homey-id'), false, 'no Homey ids leave Homey');
  },
  async 'a script on trial says so'() {
    const r = await runLink({ devices: devices(), fetch: ok(normal), nowMs: NOW, live: false });
    assert.strictEqual(r.request.body.proef, true);
  },
  async 'executes the commands'() {
    const r = await runLink({ devices: devices(), fetch: ok(normal), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode -2500', 'venus2 passive_mode 720']);
    assert.deepStrictEqual(r.store.laadplan_actie, { 'accu-1': 'LADEN', 'accu-2': 'AUTO' });
    assert.strictEqual(r.store.laadplan.regels.length, 2);
    assert.strictEqual(r.store.laadplan.actie, 'LADEN');
  },
  async 'keeps advice that is still valid for other scripts'() {
    const preheat = { soort: 'voorverwarmen', apparaat: 'verwarming', graden: 1, tot: UNTIL, reden: 'test' };
    const old = { ...preheat, tot: '2026-12-09T09:30:00Z' };
    let r = await runLink({ devices: devices(), fetch: ok({ ...normal, adviezen: [preheat, old, null, 'x'] }), nowMs: NOW });
    assert.deepStrictEqual(r.store.laadplan_adviezen, [preheat]);
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode -2500', 'venus2 passive_mode 720'], 'advice never changes the commands');
    r = await runLink({ devices: devices(), fetch: down, nowMs: NOW, store: { laadplan_adviezen: [preheat] } });
    assert.deepStrictEqual(r.store.laadplan_adviezen, [], 'no container: no advice left behind');
  },
  async 'second driver: a battery with Homey target power'() {
    const S = 'homey-id-sessy';
    const batteries = "[{ name: 'accu-1', id: 'homey-id-sessy', driver: 'homey_target_power', min: 20, maxW: 1700 }]";
    const home = (soc, mode = { target_power_mode: 'homey' }) => ({ ...devices(), [S]: { measure_battery: soc, measure_power: -300, 'meter_power.charged': 12.5, 'meter_power.discharged': 9, ...mode } });
    const sets = r => r.sets.map(x => x.deviceId.replace('homey-id-', '') + ' ' + x.capabilityId + ' ' + x.value);
    let r = await runLink({ devices: home(50), fetch: ok(answer([command('accu-1', 'LADEN', 2500)])), nowMs: NOW, batteries });
    assert.deepStrictEqual(r.request.body.meting.accus, [{ naam: 'accu-1', soc: 50, w: -300, noodstroom_w: null, temp: null, stil_s: null, geladen_kwh: 12.5, ontladen_kwh: 9, laatste_opdracht: null }]);
    assert.deepStrictEqual(sets(r), ['sessy target_power_mode homey', 'sessy target_power 1700'], 'charging is positive, capped at maxW');
    assert.deepStrictEqual(r.cards.filter(c => c.id.includes('marstek')), []);
    r = await runLink({ devices: home(50), fetch: ok(answer([command('accu-1', 'ONTLADEN', 800)])), nowMs: NOW, batteries });
    assert.deepStrictEqual(sets(r), ['sessy target_power_mode homey', 'sessy target_power -800'], 'discharging is negative');
    r = await runLink({ devices: home(50), fetch: ok(answer([command('accu-1', 'VASTHOUDEN')])), nowMs: NOW, batteries });
    assert.deepStrictEqual(sets(r), ['sessy target_power_mode homey', 'sessy target_power 0']);
    r = await runLink({ devices: home(50), fetch: ok(answer([command('accu-1', 'AUTO')])), nowMs: NOW, batteries, store: { laadplan_actie: { 'accu-1': 'LADEN' } } });
    assert.deepStrictEqual(sets(r), ['sessy target_power_mode device'], 'AUTO hands control back to the battery');
    r = await runLink({ devices: home(19), fetch: ok(answer([command('accu-1', 'ONTLADEN', 800)])), nowMs: NOW, batteries });
    assert.deepStrictEqual(sets(r), ['sessy target_power_mode homey', 'sessy target_power 0'], 'the reserve still wins');
    r = await runLink({ devices: home(50), fetch: down, nowMs: NOW, batteries, store: { laadplan_actie: { 'accu-1': 'LADEN' } } });
    assert.deepStrictEqual(sets(r), ['sessy target_power_mode device'], 'no container and no stored plan: back to its own logic');
    r = await runLink({ devices: home(50), fetch: ok(answer([command('accu-1', 'LADEN', 2500)])), nowMs: NOW, batteries, failing: [S] });
    assert.ok(r.summary.includes('accu-1 MISLUKT'));
    // the app names its own mode differently: set per battery
    const named = batteries.replace('maxW: 1700', "maxW: 1700, autoMode: 'self_use'");
    r = await runLink({ devices: home(50), fetch: ok(answer([command('accu-1', 'AUTO')])), nowMs: NOW, batteries: named, store: { laadplan_actie: { 'accu-1': 'LADEN' } } });
    assert.deepStrictEqual(sets(r), ['sessy target_power_mode self_use']);
    // no mode capability at all: Homey always decides, and AUTO can only mean stand still
    r = await runLink({ devices: home(50, {}), fetch: ok(answer([command('accu-1', 'LADEN', 1000)])), nowMs: NOW, batteries });
    assert.deepStrictEqual(sets(r), ['sessy target_power 1000']);
    r = await runLink({ devices: home(50, {}), fetch: ok(answer([command('accu-1', 'AUTO')])), nowMs: NOW, batteries, store: { laadplan_actie: { 'accu-1': 'LADEN' } } });
    assert.deepStrictEqual(sets(r), ['sessy target_power 0']);
    assert.ok(notices(r).some(t => t.includes('geen eigen regeling')));
    r = await runLink({ devices: home(50), fetch: ok(answer([command('accu-1', 'LADEN', 2500)])), nowMs: NOW, batteries, live: false });
    assert.deepStrictEqual(sets(r), [], 'trial mode touches nothing');
  },
  async 'sends the history once an hour'() {
    const r = await runLink({ devices: devices(), fetch: ok(normal), nowMs: Date.parse('2026-12-09T09:05:00Z'), store: { accu_log: [[1]] } });
    assert.deepStrictEqual(r.request.body.historie, { accu_log: [[1]] });
  },
  async 'fuse: charges with what is left, or holds'() {
    let r = await runLink({ devices: devices({ amps: [15, 1, 1] }), fetch: ok(normal), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r)[0], 'venus1 passive_mode -1700');
    r = await runLink({ devices: devices({ amps: [22, 1, 1] }), fetch: ok(normal), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r)[0], 'venus1 passive_mode 0');
  },
  async 'too cold: holds instead of charging'() {
    const r = await runLink({ devices: devices({ temp: 0.5 }), fetch: ok(normal), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r)[0], 'venus1 passive_mode 0');
  },
  async 'reserve: does not discharge below the minimum'() {
    const r = await runLink({ devices: devices({ soc: [30, 50] }), fetch: ok(answer([command('accu-1', 'AUTO'), command('accu-2', 'ONTLADEN', 2500)])), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 0', 'venus2 passive_mode 2500']);
  },
  async 'unknown action becomes AUTO, power is capped'() {
    const r = await runLink({ devices: devices(), fetch: ok(answer([command('accu-1', 'BOEM', 99999), command('accu-2', 'LADEN', 99999)])), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 720', 'venus2 passive_mode -2500']);
  },
  async 'AUTO is not repeated within the hour'() {
    const r = await runLink({ devices: devices(), fetch: ok(answer([command('accu-1', 'AUTO'), command('accu-2', 'AUTO')])), nowMs: NOW, store: { laadplan_actie: { 'accu-1': 'AUTO', [V2]: 'LADEN' } } });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 360', 'venus2 passive_mode 360'], 'following the house is renewed every step');
    assert.deepStrictEqual(r.store.laadplan_actie, { 'accu-1': 'AUTO', 'accu-2': 'AUTO' });
  },
  async 'container down: uses the stored plan'() {
    const cache = { t: NOW - 15 * 60000, antwoord: answer([command('accu-1', 'LADEN', 2500)], { plan: [[QUARTER, 'VASTHOUDEN', 0, 45, 0.3, 600, 0]] }) };
    const r = await runLink({ devices: devices(), fetch: down, nowMs: NOW, store: { uitvoerder_cache: cache } });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 0', 'venus2 passive_mode 0']);
    assert.ok(notices(r)[0].includes('verder met het bewaarde plan'));
  },
  async 'container down and the stored plan too old: the batteries follow the house'() {
    const cache = { t: NOW - 3 * 3600000, antwoord: answer([], { plan: [[QUARTER, 'LADEN', 0, 45, 0.3, 600, 0]] }) };
    const r = await runLink({ devices: devices(), fetch: down, nowMs: NOW, store: { uitvoerder_cache: cache } });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 360', 'venus2 passive_mode 360']);
    assert.ok(notices(r)[0].includes("accu's op AUTO"));
  },
  async 'error code, wrong version or expired commands: falls back'() {
    const expired = answer([{ ...command('accu-1', 'LADEN', 2500), geldig_tot: '2026-12-09T09:00:00Z' }]);
    for (const fetch of [async () => ({ ok: false, status: 503 }), ok({ ...normal, v: 2 }), ok({ hallo: 1 }), ok(expired)]) {
      const r = await runLink({ devices: devices(), fetch, nowMs: NOW });
      assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 360', 'venus2 passive_mode 360']);
      assert.strictEqual(r.store.uitvoerder_cache, undefined);
    }
  },
  async 'no container configured: the batteries follow the house without a notification'() {
    const r = await runLink({ url: '', devices: devices(), fetch: down, nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 360', 'venus2 passive_mode 360']);
    assert.deepStrictEqual(notices(r), []);
    assert.strictEqual(r.request, null);
  },
  async 'one battery failing does not stop the other'() {
    const r = await runLink({ devices: devices(), fetch: ok(normal), nowMs: NOW, failing: [V1] });
    assert.deepStrictEqual(cardsOf(r), ['venus2 passive_mode 720']);
    assert.ok(r.summary.includes('accu-1 MISLUKT') && r.summary.includes('accu-2 AUTO'));
    assert.ok(notices(r).some(t => t.includes('accu-1 aansturen mislukt')));
  },
  async 'trial run: asks and checks, but commands and changes nothing'() {
    const r = await runLink({ devices: devices({ temp: 0.5 }), fetch: ok(normal), nowMs: NOW, live: false, store: { laadplan_actie: { [V1]: 'AUTO' } } });
    assert.deepStrictEqual(r.cards, []);
    assert.deepStrictEqual(r.store, { laadplan_actie: { [V1]: 'AUTO' } });
    assert.ok(r.summary.includes('PROEF') && r.summary.includes('accu-1 VASTHOUDEN (te koud'));
    assert.strictEqual(r.request.url, 'http://container/api/v1/stap');
  },
  async 'the container can ask for a trial run with sturen: false, a missing field changes nothing'() {
    const off = await runLink({ devices: devices(), fetch: ok({ ...normal, sturen: false }), nowMs: NOW });
    assert.deepStrictEqual(off.cards, []);
    assert.deepStrictEqual(Object.keys(off.store), ['uitvoerder_cache', 'uitvoerder_proef']);   // the plan and the trial are kept, nothing is commanded
    assert.ok(off.summary.includes('PROEF') && off.summary.includes('niet sturen'));
    const on = await runLink({ devices: devices(), fetch: ok({ ...normal, sturen: true }), nowMs: NOW });
    assert.ok(cardsOf(on).length > 0 && on.summary.includes('LIVE'));
    assert.ok(cardsOf(await runLink({ devices: devices(), fetch: ok(normal), nowMs: NOW })).length > 0);
  },
  async 'discovery mode sends names and capabilities, commands nothing and asks for no plan'() {
    const r = await runLink({ devices: devices(), fetch: ok({}), nowMs: NOW, args: ['ontdek'] });
    assert.strictEqual(r.request.url, 'http://container/api/v1/ontdek');
    assert.strictEqual(r.request.body.apparaten.length, Object.keys(devices()).length);
    assert.deepStrictEqual(Object.keys(r.request.body.apparaten[0]).sort(), ['capabilities', 'driver', 'id', 'klasse', 'naam']);
    assert.deepStrictEqual(r.cards, []);
    assert.deepStrictEqual(r.store, {});
    assert.ok(r.summary.startsWith('Ontdekken: '));
  },
  async 'the script in the repo is a trial without a container'() {
    const source = require('fs').readFileSync(require('path').join(__dirname, '../../homey/Accu-Uitvoerder.js'), 'utf8');
    assert.ok(source.includes('const LIVE = false;') && source.includes("const CONTAINER_URL = '';"));
  },
  async 'a battery at the hardware minimum does not deliver, the other one takes the demand'() {
    const r = await runLink({ devices: devices({ soc: [50, 12] }), fetch: ok(answer([command('accu-1', 'AUTO'), command('accu-2', 'AUTO')])), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 720', 'venus2 passive_mode 0']);
  },
  async 'following the house decides by the meter, the plan only blocks a reserve when it expects demand'() {
    const surplus = answer([command('accu-1', 'AUTO'), command('accu-2', 'AUTO')]);
    surplus.plan[0][5] = -300;   // the plan expects a surplus this quarter: no reserve hold ...
    const r = await runLink({ devices: devices({ soc: [30, 50], net: 800 }), fetch: ok(surplus), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 0', 'venus2 passive_mode 720'], '... but the meter asks for delivery and venus1 is at its reserve');
  },
  // ----- AUTO as "follow the house" on a Marstek (the battery's own AUTO does not work on firmware 148)
  async 'follow the house: 3 kW demand over 2 batteries, 90% of it, and over 1 battery capped at its maximum'() {
    const both = answer([command('accu-1', 'AUTO'), command('accu-2', 'AUTO')]);
    let r = await runLink({ devices: devices({ net: 3000 }), fetch: ok(both), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 1350', 'venus2 passive_mode 1350']);
    assert.ok(!cardsOf(r).some(c => c.includes('auto_mode')), 'the battery\'s own AUTO is not used');
    assert.deepStrictEqual(r.store.laadplan_actie, { 'accu-1': 'AUTO', 'accu-2': 'AUTO' });
    const one = "[{ name: 'accu-1', id: 'homey-id-venus1', driver: 'marstek_venus', min: 30 }]";
    r = await runLink({ devices: devices({ net: 3000 }), fetch: ok(answer([command('accu-1', 'AUTO')])), nowMs: NOW, batteries: one });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 2500']);
    r = await runLink({ devices: devices({ net: 1000 }), fetch: ok(answer([command('accu-1', 'AUTO')])), nowMs: NOW, batteries: one });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 900']);
  },
  async 'follow the house: the demand is the meter minus what the batteries are doing now'() {
    const both = answer([command('accu-1', 'AUTO'), command('accu-2', 'AUTO')]);
    const r = await runLink({ devices: devices({ net: 3000, w: [-1000, 0] }), fetch: ok(both), nowMs: NOW });   // venus1 already delivers 1000 W
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 1800', 'venus2 passive_mode 1800']);
  },
  async 'follow the house: a small demand stays at 0 W'() {
    const r = await runLink({ devices: devices({ net: 150 }), fetch: ok(answer([command('accu-1', 'AUTO'), command('accu-2', 'AUTO')])), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 0', 'venus2 passive_mode 0']);   // 2 x 67 W is under 100 W
  },
  async 'follow the house: a battery at its reserve stays out, close above it delivers 500 W at most'() {
    const both = answer([command('accu-1', 'AUTO'), command('accu-2', 'AUTO')]);
    let r = await runLink({ devices: devices({ soc: [30, 50], net: 3000 }), fetch: ok(both), nowMs: NOW });   // venus1 reserve is 30
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 0', 'venus2 passive_mode 2500']);
    r = await runLink({ devices: devices({ soc: [33, 50], net: 3000 }), fetch: ok(both), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 500', 'venus2 passive_mode 1350']);
  },
  async 'follow the house: solar surplus is stored, a full battery stays out, the fuse limits it'() {
    const both = answer([command('accu-1', 'AUTO'), command('accu-2', 'AUTO')]);
    let r = await runLink({ devices: devices({ net: -1000 }), fetch: ok(both), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode -500', 'venus2 passive_mode -500']);
    r = await runLink({ devices: devices({ soc: [100, 50], net: -1000 }), fetch: ok(both), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 0', 'venus2 passive_mode -1000']);
    r = await runLink({ devices: devices({ net: -1000, amps: [24, 5, 5] }), fetch: ok(both), nowMs: NOW });   // 24 A is above the fuse limit of 22.5 A
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 0', 'venus2 passive_mode 0']);
  },
  async 'follow the house: without a meter value the batteries hold at 0 W and it is reported'() {
    const r = await runLink({ devices: devices({ net: null }), fetch: ok(answer([command('accu-1', 'AUTO'), command('accu-2', 'AUTO')])), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 0', 'venus2 passive_mode 0']);
    assert.ok(notices(r).some(t => t.includes('geen meterwaarde')));
    assert.deepStrictEqual(r.store.laadplan_actie, { 'accu-1': 'VASTHOUDEN', 'accu-2': 'VASTHOUDEN' });
  },
  async 'fuse unknown: without a current on any phase it does not charge from the grid'() {
    let r = await runLink({ devices: devices({ amps: [null, null, null] }), fetch: ok(normal), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r)[0], 'venus1 passive_mode 0');
    assert.ok(notices(r).some(t => t.includes('zekering onbekend')));
    assert.strictEqual(r.store.laadplan_actie['accu-1'], 'VASTHOUDEN');
    const noMeter = devices();
    delete noMeter[P1];
    r = await runLink({ devices: noMeter, fetch: ok(normal), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r)[0], 'venus1 passive_mode 0', 'the meter is gone');
    r = await runLink({ devices: devices({ amps: [null, null, null] }), fetch: down, nowMs: NOW, store: { uitvoerder_cache: { t: NOW - 60000, antwoord: normal } } });
    assert.deepStrictEqual(cardsOf(r)[0], 'venus1 passive_mode 0', 'also with the plan from the cache');
    r = await runLink({ devices: devices({ amps: [3, null, null] }), fetch: ok(normal), nowMs: NOW });
    assert.deepStrictEqual(cardsOf(r)[0], 'venus1 passive_mode -2500', 'one phase with a current is a fuse that can be checked');
  },
  async 'a meter that stands still while the batteries change counts as no meter'() {
    const both = answer([command('accu-1', 'AUTO'), command('accu-2', 'AUTO')]);
    const store = {};
    let r = await runLink({ devices: devices({ net: 1000 }), fetch: ok(both), nowMs: NOW, store });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 450', 'venus2 passive_mode 450']);
    // a quarter later the batteries deliver, and the meter still says exactly the same
    r = await runLink({ devices: devices({ net: 1000, w: [-450, -450] }), fetch: ok(both), nowMs: NOW + 900000, store });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 0', 'venus2 passive_mode 0']);
    assert.ok(notices(r).some(t => t.includes('de meter geeft steeds dezelfde waarde')));
    assert.deepStrictEqual(r.request.body.meting.meter.net_w, null, 'the container is not given the old figure either');
    // it stays that way while the figures stay the same, and charging from the grid is refused too
    r = await runLink({ devices: devices({ net: 1000 }), fetch: ok(normal), nowMs: NOW + 1800000, store });
    assert.deepStrictEqual(cardsOf(r)[0], 'venus1 passive_mode 0');
    // the meter moves again: back to normal
    r = await runLink({ devices: devices({ net: 1010 }), fetch: ok(both), nowMs: NOW + 2700000, store });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 455', 'venus2 passive_mode 455']);
  },
  async 'a steady meter with steady batteries is not taken for a meter that stands still'() {
    const both = answer([command('accu-1', 'AUTO'), command('accu-2', 'AUTO')]);
    const store = {};
    await runLink({ devices: devices({ net: 150 }), fetch: ok(both), nowMs: NOW, store });
    const r = await runLink({ devices: devices({ net: 150, w: [-90, 60] }), fetch: ok(both), nowMs: NOW + 900000, store });
    assert.ok(!notices(r).some(t => t.includes('dezelfde waarde')));
    assert.strictEqual(r.request.body.meting.meter.net_w, 150);
  },
  async 'a plan with nonsense rows is refused, and one in the cache does not stop the script'() {
    let r = await runLink({ devices: devices({ net: 1000 }), fetch: ok({ ...normal, plan: [null] }), nowMs: NOW });
    assert.ok(r.summary.includes('terugval AUTO'), r.summary);
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 450', 'venus2 passive_mode 450']);
    assert.strictEqual(r.store.uitvoerder_cache, undefined, 'it is not kept either');
    r = await runLink({ devices: devices({ net: 1000 }), fetch: down, nowMs: NOW, store: { uitvoerder_cache: { t: NOW - 60000, antwoord: { ...normal, plan: [null, 'x', 5] } } } });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode 450', 'venus2 passive_mode 450'], 'an old script may have stored one');
  },
  async 'back to trial from the dashboard: a battery that keeps its last power is handed back to itself'() {
    const batteries = "[{ name: 'accu-1', id: 'homey-id-other', driver: 'homey_target_power', min: 20 }]";
    const other = () => ({ ...devices(), 'homey-id-other': { measure_battery: 50, measure_power: 2200, target_power: 2200, target_power_mode: 'homey' } });
    const one = answer([command('accu-1', 'LADEN', 2200)]);
    let r = await runLink({ devices: other(), fetch: ok({ ...one, sturen: false }), nowMs: NOW, batteries, store: { laadplan_actie: { 'accu-1': 'LADEN' } } });
    assert.deepStrictEqual(r.sets.map(x => [x.capabilityId, x.value]), [['target_power_mode', 'device']]);
    assert.deepStrictEqual(r.store.laadplan_actie, {}, 'once: the next step has nothing left to hand back');
    r = await runLink({ devices: other(), fetch: ok({ ...one, sturen: false }), nowMs: NOW, batteries, store: r.store });
    assert.deepStrictEqual(r.sets, []);
    r = await runLink({ devices: other(), fetch: ok({ ...one, sturen: false }), nowMs: NOW, batteries, live: false, store: { laadplan_actie: { 'accu-1': 'LADEN' } } });
    assert.deepStrictEqual(r.sets, [], 'a script on trial itself never touches a device');
    r = await runLink({ devices: devices(), fetch: ok({ ...normal, sturen: false }), nowMs: NOW, store: { laadplan_actie: { 'accu-1': 'LADEN' } } });
    assert.deepStrictEqual(r.cards, [], 'a Marstek stops by itself after its 16 minutes');
  },
  async 'on trial from the dashboard, a container that drops away does not make the script live'() {
    let r = await runLink({ devices: devices(), fetch: ok({ ...normal, sturen: false }), nowMs: NOW });
    assert.deepStrictEqual(r.cards, []);
    r = await runLink({ devices: devices({ net: 3000 }), fetch: down, nowMs: NOW + 15 * 60000, store: r.store });
    assert.deepStrictEqual(cardsOf(r), [], 'the saved plan or AUTO is not executed: the last word from the dashboard was trial');
    assert.ok(r.summary.includes('PROEF'));
    r = await runLink({ devices: devices({ net: 3000 }), fetch: down, nowMs: NOW + 5 * 3600000, store: r.store });
    assert.deepStrictEqual(cardsOf(r), [], 'also after the saved plan is too old');
    r = await runLink({ devices: devices({ net: 3000 }), fetch: ok(normal), nowMs: NOW, store: r.store });
    assert.ok(cardsOf(r).length > 0, 'steering on again: commands go out');
    r = await runLink({ devices: devices({ net: 3000 }), fetch: down, nowMs: NOW + 15 * 60000, store: r.store });
    assert.ok(cardsOf(r).length > 0, 'and a container that drops away now falls back as before');
  },
  async 'without a container the remembered trial does not count: the script decides by its own LIVE'() {
    const r = await runLink({ url: '', devices: devices({ net: 3000 }), fetch: down, nowMs: NOW, store: { uitvoerder_proef: true } });
    assert.ok(cardsOf(r).length > 0);
  },
  async 'trial set through a status answer is remembered as well'() {
    const changed = { opdrachten: [command('accu-1', 'LADEN', 2500), command('accu-2', 'LADEN', 2500)], sturen: false };
    let r = await runLink({ devices: devices(), fetch: ok(changed), nowMs: NOW, args: ['status'] });
    r = await runLink({ devices: devices({ net: 3000 }), fetch: down, nowMs: NOW + 15 * 60000, store: r.store });
    assert.deepStrictEqual(cardsOf(r), []);
    r = await runLink({ devices: devices(), fetch: ok({ opdrachten: null, sturen: false }), nowMs: NOW, args: ['status'] });
    r = await runLink({ devices: devices({ net: 3000 }), fetch: down, nowMs: NOW + 15 * 60000, store: r.store });
    assert.deepStrictEqual(cardsOf(r), [], 'also when the status answer held no commands');
  },
  async 'autoMethod native keeps the battery\'s own AUTO'() {
    const batteries = "[{ name: 'accu-1', id: 'homey-id-venus1', driver: 'marstek_venus', min: 30, autoMethod: 'native' }, { name: 'accu-2', id: 'homey-id-venus2', driver: 'marstek_venus', min: 12 }]";
    const r = await runLink({ devices: devices({ net: 3000 }), fetch: ok(answer([command('accu-1', 'AUTO'), command('accu-2', 'AUTO')])), nowMs: NOW, batteries });
    assert.deepStrictEqual(cardsOf(r), ['venus1 auto_mode', 'venus2 passive_mode 2500']);
  },
  async 'warns when a battery on AUTO does not deliver to a house that draws power'() {
    const store = { laadplan_actie: { 'accu-1': 'AUTO' } };
    let r = await runLink({ devices: devices({ net: 800 }), fetch: ok(normal), nowMs: NOW, store: { ...store } });
    assert.ok(notices(r).some(t => t.includes('accu-1 levert niet aan het huis terwijl dat wel de opdracht was')));
    r = await runLink({ devices: devices({ net: 800, w: [-600, 0] }), fetch: ok(normal), nowMs: NOW, store: { ...store } });   // delivering 600 W
    assert.ok(!notices(r).some(t => t.includes('levert niet')));
    r = await runLink({ devices: devices({ net: 300 }), fetch: ok(normal), nowMs: NOW, store: { ...store } });   // the house draws less than 400 W
    assert.ok(!notices(r).some(t => t.includes('levert niet')));
    r = await runLink({ devices: devices({ soc: [33, 50], net: 800 }), fetch: ok(normal), nowMs: NOW, store: { ...store } });   // less than 5% above the reserve
    assert.ok(!notices(r).some(t => t.includes('levert niet')));
  },
  async 'warns when a battery did not charge as commanded'() {
    const r = await runLink({ devices: devices(), fetch: ok(normal), nowMs: NOW, store: { laadplan_actie: { 'accu-1': 'LADEN' } } });
    assert.ok(notices(r).some(t => t.includes('accu-1 laadt niet')));
    assert.strictEqual(r.request.body.meting.accus[0].laatste_opdracht, 'LADEN');
  },
  async 'status: nothing changed, nothing done'() {
    const r = await runLink({ devices: devices(), fetch: ok({ opdrachten: null }), nowMs: NOW, args: ['status'], store: { laadplan_actie: { 'accu-1': 'LADEN' } } });
    assert.strictEqual(r.request.url, 'http://container/api/v1/status');
    assert.deepStrictEqual(Object.keys(r.request.body), ['v', 't', 'koppeling']);
    assert.deepStrictEqual(r.cards, []);
    assert.deepStrictEqual(r.store, { laadplan_actie: { 'accu-1': 'LADEN' } });
    assert.ok(r.summary.includes('geen wijziging'));
  },
  async 'status: new commands are checked and executed, the plan is kept'() {
    const changed = { opdrachten: [command('accu-1', 'LADEN', 2500), command('accu-2', 'LADEN', 2500)] };
    const r = await runLink({ devices: devices({ amps: [15, 1, 1] }), fetch: ok(changed), nowMs: NOW, args: ['status'], store: { laadplan: { regels: [1] } } });
    assert.deepStrictEqual(cardsOf(r), ['venus1 passive_mode -1700', 'venus2 passive_mode 0'], 'they share the room on the fuse');
    assert.deepStrictEqual(r.store.laadplan, { regels: [1] });
    assert.deepStrictEqual(r.store.laadplan_actie, { 'accu-1': 'LADEN', 'accu-2': 'VASTHOUDEN' });
  },
  async 'status: an answer with sturen: false commands nothing'() {
    const changed = { opdrachten: [command('accu-1', 'LADEN', 2500), command('accu-2', 'LADEN', 2500)], sturen: false };
    const r = await runLink({ devices: devices(), fetch: ok(changed), nowMs: NOW, args: ['status'], store: { laadplan_actie: { 'accu-1': 'AUTO' } } });
    assert.deepStrictEqual(r.cards, []);
    assert.deepStrictEqual(r.store, { laadplan_actie: { 'accu-1': 'AUTO' }, uitvoerder_proef: true });
    assert.ok(r.summary.includes('PROEF') && r.summary.includes('niet sturen'));
  },
  async 'status: container down does nothing, the quarter run handles the fallback'() {
    const r = await runLink({ devices: devices(), fetch: down, nowMs: NOW, args: ['status'] });
    assert.deepStrictEqual(r.cards, []);
    assert.ok(r.summary.includes('niet bereikbaar'));
  },
  async 'override from a Homey flow is stored and sent'() {
    let r = await runLink({ devices: devices(), fetch: ok({ opdrachten: null }), nowMs: NOW, args: ['override LADEN 120'] });
    assert.deepStrictEqual(r.store.laadplan_override, { actie: 'LADEN', tot: '2026-12-09T11:31:12.000Z' });
    assert.deepStrictEqual(r.request.body.override, { actie: 'LADEN', tot: '2026-12-09T11:31:12.000Z', bron: 'homey' });
    r = await runLink({ devices: devices(), fetch: ok({ opdrachten: null }), nowMs: NOW + 60000, args: ['status'], store: r.store });
    assert.strictEqual(r.request.body.override.actie, 'LADEN');   // repeated every minute while it lasts
    r = await runLink({ devices: devices(), fetch: ok({ opdrachten: null }), nowMs: NOW + 121 * 60000, args: ['status'], store: r.store });
    assert.strictEqual(r.request.body.override, undefined);        // expired
    r = await runLink({ devices: devices(), fetch: ok({ opdrachten: null }), nowMs: NOW, args: ['override uit'], store: { laadplan_override: { actie: 'LADEN', tot: '2026-12-09T11:31:12.000Z' } } });
    assert.strictEqual(r.store.laadplan_override, null);
    assert.strictEqual(r.request.body.override, undefined);
  },
  async 'override from Homey lasts a day at most'() {
    const r = await runLink({ devices: devices(), fetch: ok({ opdrachten: null }), nowMs: NOW, args: ['override AUTO 99999'] });
    assert.strictEqual(r.store.laadplan_override.tot, '2026-12-10T09:31:12.000Z');
  },
  async 'override: nonsense is refused without contacting anything'() {
    for (const text of ['override ONTLADEN 60', 'override LADEN', 'override LADEN -5', 'override']) {
      const r = await runLink({ devices: devices(), fetch: ok({ opdrachten: null }), nowMs: NOW, args: [text] });
      assert.ok(r.summary.includes('Onbekende override'), text);
      assert.strictEqual(r.request, null);
      assert.deepStrictEqual(r.store, {});
    }
  },
};

(async () => {
  let failed = 0;
  for (const [name, test] of Object.entries(tests)) {
    try { await test(); console.log('ok   ' + name); }
    catch (e) { failed++; console.log('FAIL ' + name + '\n     ' + e.message.split('\n').join('\n     ')); }
  }
  console.log(`${Object.keys(tests).length - failed}/${Object.keys(tests).length} passed`);
  process.exit(failed ? 1 : 0);
})();
