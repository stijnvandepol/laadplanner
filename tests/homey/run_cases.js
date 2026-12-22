// Runs the shared safety cases (tests/cases/safety/*.json) against homey/Accu-Uitvoerder.js with fake devices.
// The same files are run against app/bridge/safety.py by tests/test_bridge_safety.py. Commands only, not report texts.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const { runLink } = require('./harness');

const DIR = path.join(__dirname, '../cases/safety');
const IDS = ['homey-id-venus1', 'homey-id-venus2'];   // accu-1 and accu-2, as in test_uitvoerder.js

// Homey notification text -> the stable code safety.py gives the same report
const REPORT_CODES = [['stuurt geen data meer', 'silent'], ['laadt niet terwijl', 'not_charging'], ['levert niet aan het huis', 'not_delivering'], ['geen meterwaarde', 'meter_missing']];
const reportCode = text => { const m = REPORT_CODES.find(([part]) => text.includes(part)); return m ? m[1] : 'unknown: ' + text; };

async function runCase(c) {
  const i = c.input;
  const nowMs = Date.parse(i.quarter.slice(0, 13) + ':00:00Z') + i.now_minute * 60000 + 12000;
  const devices = {
    'homey-id-p1': { measure_power: i.net_w, 'measure_current.l1': i.phases_a[0], 'measure_current.l2': i.phases_a[1], 'measure_current.l3': i.phases_a[2] },
  };
  const store = { laadplan_actie: {} };
  i.batteries.forEach((b, n) => {
    devices[IDS[n]] = { measure_battery: b.soc, measure_power_ongrid: b.w, measure_temperature: b.temp, last_message_received: b.silent_s };
    if (b.previous) store.laadplan_actie[b.name] = b.previous;
  });
  const batteries = '[' + i.batteries.map((b, n) => `{ name: '${b.name}', id: '${IDS[n]}', driver: 'marstek_venus', min: ${b.min_pct}, maxW: ${b.max_w}, autoMethod: '${b.method}', phase: ${b.phase || 0} }`).join(', ') + ']';
  const answer = {
    v: 1, gemaakt: new Date(nowMs).toISOString(), strategie: 'test',
    opdrachten: i.answer.opdrachten.map(o => ({ ...o, geldig_tot: new Date(nowMs + 17 * 60000).toISOString(), reden: 'test' })),
    plan: i.answer.plan || [[i.quarter, 'VASTHOUDEN', 0, 45, 0.3, i.net_w || 0, 0]],
    adviezen: [],
  };
  const r = await runLink({ devices, store, nowMs, batteries, mainFuseA: i.main_fuse_a || 25, fetch: async () => ({ ok: true, status: 200, json: async () => answer }) });
  const byId = Object.fromEntries(IDS.map((id, n) => [id.replace('homey-id-', ''), n]));
  const commands = r.cards.filter(x => x.id.includes('marstek')).map(x => {
    const [device, card] = x.id.split(':');
    const b = i.batteries[byId[device.replace('homey-id-', '')]];
    const stored = r.store.laadplan_actie[b.name];
    if (card === 'marstek_auto_mode') return { name: b.name, action: stored, kind: 'native_auto', power_w: 0 };
    return { name: b.name, action: stored, kind: 'power', power_w: x.args.power === 0 ? 0 : -x.args.power };
  });
  commands.sort((a, b) => a.name.localeCompare(b.name));
  const notices = r.cards.filter(x => x.id.includes('notification')).map(x => x.args.text);
  return { commands, reports: notices.map(reportCode).sort() };
}

if (require.main === module) (async () => {
  let failed = 0, ran = 0, skipped = 0;
  for (const file of fs.readdirSync(DIR).filter(f => f.endsWith('.json')).sort()) {
    const c = JSON.parse(fs.readFileSync(path.join(DIR, file), 'utf8'));
    if (c.homey === false) { skipped++; console.log('skip ' + file); continue; }
    try {
      const got = await runCase(c);
      assert.deepStrictEqual(got.commands, [...c.expect.commands].sort((a, b) => a.name.localeCompare(b.name)));
      if (c.expect.reports) assert.deepStrictEqual(got.reports, [...c.expect.reports].sort(), 'reports');
      ran++; console.log('ok   ' + file);
    } catch (e) { failed++; console.log('FAIL ' + file + ' (' + c.name + ')\n     ' + e.message.split('\n').join('\n     ')); }
  }
  console.log(`${ran} passed, ${failed} failed, ${skipped} skipped`);
  process.exit(failed || !ran ? 1 : 0);
})();

module.exports = { runCase };
