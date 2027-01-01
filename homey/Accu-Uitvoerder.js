// =====================================================================
// Accu-Uitvoerder: the Homey link of Laadplanner (protocol v1)
// =====================================================================
// The container plans; this script measures, asks the container what to do, checks the answer against the
// safety rules and executes it. Start it every quarter from a flow (as the Laadplanner script was).
//
// Started with an argument (flow card "run script with argument") it does something else:
//   status              every minute: picks up a change made in the dashboard (strategy, manual override)
//                       within a minute instead of at the next quarter. Optional.
//   ontdek              lists your Homey devices and sends them to the container (names and capabilities only), so the
//                       dashboard can offer them when you set up the meter, solar and batteries. Changes nothing.
//   override LADEN 120  manual override from a Homey flow: LADEN, VASTHOUDEN or AUTO, for so many minutes
//   override uit        ends the override
//
//   1. Measure : meter, batteries and solar, by the logical names in the settings below.
//   2. Ask     : POST /api/v1/stap; the answer holds a command per battery and the plan.
//   3. Check   : the safety rules here always win (fuse, reserve, cold), whatever the container says.
//   4. Execute : through the driver of each battery.
//   Trial      : with LIVE = false it does 1 to 3 and reports what it would do, without touching anything.
//   5. Fallback: container unreachable or an invalid answer -> the plan received last (at most 2 hours old),
//                after that AUTO and a notification.
//
// AUTO on a Marstek Venus ("follow the house"): the battery's own AUTO (marstek_auto_mode) is accepted but not
// carried out over the local API on some firmware (seen on Venus E 3.0, firmware 148: the house drew 1.5-3.9 kW
// from the grid while the battery stood at 99% and delivered 0 W). So AUTO is done here instead, in passive mode,
// which does work: every step the script works out what the house needs (P1 minus what the batteries do now),
// shares it over the batteries on AUTO and sets a fixed power. Set autoMethod: 'native' on a battery in BATTERIES
// to use the battery's own AUTO again (firmware where it does work). Other drivers keep their own AUTO.
// Without a P1 value nothing can be followed: the battery holds at 0 W and a notification says so.
//
// HomeyScript variables
//   laadplan          the plan, same shape as before (the Klimaat-Regelaar reads it)
//   laadplan_actie    last command per battery
//   laadplan_fout     last error or warning (also posted on the timeline)
//   uitvoerder_cache  last answer of the container, for the fallback
//   laadplan_override manual override set from Homey: { actie, tot }
//   laadplan_adviezen advice for other consumers that is valid now, e.g. [{ soort: 'voorverwarmen', graden: 1,
//                     tot, reden }]; empty when there is none. A climate script or flow can read it.
//   accu_log          quarter measurements kept by the script Accu-Logboek; sent once an hour
// =====================================================================

// ---------- settings: fill in for your home ----------
const CONTAINER_URL = '';            // e.g. 'http://192.168.1.20:8095'; empty = always fall back (AUTO)
const CONTAINER_TOKEN = '';          // same as DASHBOARD_TOKEN in the .env of the container
const LIVE = false;                  // false = trial: ask and check, but command nothing and change no variables
let live = LIVE;                      // the container can also ask for a trial run (answer.sturen === false)

// Logical names (as in the household profile of the container) -> Homey devices.
const METER = { id: 'homey-id-p1' };
const SOLAR = [
  { name: 'zon-garage', id: 'homey-id-pv-garage', capability: 'measure_power' },
  { name: 'zon-huis', id: 'homey-id-pv-huis', capability: 'measure_devicecapabilities_number-custom_12.number1' },
];
const BATTERIES = [
  { name: 'accu-1', id: 'homey-id-venus1', driver: 'marstek_venus', min: 30 },   // reserve for the backup output
  { name: 'accu-2', id: 'homey-id-venus2', driver: 'marstek_venus', min: 12 },
];
// Another kind of battery: { name: 'accu-1', id: '...', driver: 'homey_target_power', min: 20, maxW: 2200 }
// phase: 1, 2 or 3 = the phase the battery is connected to. Without it batteries share the room on the busiest phase.
// maxW: the highest power for this battery, for example 800 on a normal socket.
// min is only kept by this script when it is above HARDWARE_MIN_PCT below; set that to what your battery guards itself.

// safety (always applies, also when the container says otherwise)
const MAIN_FUSE_A = 25;             // main fuse per phase; a smaller one: fill it in. Never more than 25 counts
const PHASE_MAX_A = Math.min(25, MAIN_FUSE_A) * 0.9;   // 10% margin
const MIN_CHARGE_W = 300;
const HARDWARE_MIN_PCT = 12;        // the battery guards this itself; a higher minimum is a reserve kept here
const COLD_STOP_C = 1;               // battery temperature below which it does not charge, from the grid or from surplus
const SILENT_ALARM_S = 900;
const FROZEN_W = 200;                // a battery changed this much and the meter still says exactly the same: it stands still
const COMMAND_SECONDS = 960;         // a passive command lasts 16 minutes
const TIMEOUT_MS = 8000;
const CACHE_MAX_MIN = 120;           // how long the plan received last may be used

// AUTO as "follow the house" (see the top of this script)
const FOLLOW_FACTOR = 0.9;           // deliver this part of the demand: a little under it, so nothing flows back to the grid
const FOLLOW_MIN_W = 100;            // below this (delivering or storing) the battery stands still at 0 W
const FOLLOW_NEAR_RESERVE_PCT = 5;   // this close above the reserve ...
const FOLLOW_NEAR_RESERVE_MAX_W = 500;   // ... it delivers 500 W at most
const FOLLOW_ALARM_W = 400;          // the house draws more than this and a battery on AUTO delivers < FOLLOW_MIN_W: notify
const FULL_PCT = 100;                // full: no more solar surplus can be stored

// ---------- drivers: one per kind of battery ----------
// read(caps) -> measurement; auto(id) -> follow the meter; power(id, w) -> fixed power, + = charging, 0 = hold.
const DRIVERS = {
  // autoMethod: 'follow' (default) = AUTO is done by this script in passive mode, 'native' = the battery's own AUTO
  marstek_venus: {
    maxW: 2500,
    autoMethod: 'follow',
    read: c => ({
      soc: val(c, 'measure_battery'), w: val(c, 'measure_power_ongrid'), noodstroom_w: val(c, 'measure_power_offgrid'),
      temp: val(c, 'measure_temperature'), stil_s: val(c, 'last_message_received'),
      geladen_kwh: val(c, 'meter_power.imported'), ontladen_kwh: val(c, 'meter_power.exported'),
    }),
    auto: id => card(id, 'marstek_auto_mode', {}),
    // in passive mode a negative power means charging (tested 8 Dec 2026)
    power: (id, w) => card(id, 'marstek_passive_mode', { power: -w, seconds: COMMAND_SECONDS }),
  },
  // Any battery whose Homey app has Homey's standard capability for power control (Homey 12.13 or newer):
  // target_power in W, + = charging, - = discharging. Most also have target_power_mode: 'homey' = Homey decides,
  // and another value for the battery's own logic (zero on the meter). That value is 'device' by default, but an
  // app may name it differently: look it up in the device and set autoMode per battery in BATTERIES when it
  // differs. A battery without target_power_mode has no logic of its own: AUTO then holds it at 0 W.
  // Written from Homey's documentation, NOT TESTED ON A DEVICE: run it with LIVE = false first and check the
  // direction with a small power. Mind: a target power has no end time. If this script stops running, the battery
  // keeps its last power until you or its app change the mode; the Marstek driver falls back by itself.
  // Set maxW per battery in BATTERIES when it differs. Temperature and silence are only known if the app has them.
  homey_target_power: {
    maxW: 2200,
    holds: true,   // keeps its last power: handed back to itself when the dashboard stops the steering
    read: c => ({
      soc: val(c, 'measure_battery'), w: val(c, 'measure_power'), noodstroom_w: null,
      temp: val(c, 'measure_temperature'), stil_s: null,
      geladen_kwh: val(c, 'meter_power.charged') != null ? val(c, 'meter_power.charged') : val(c, 'meter_power.imported'),
      ontladen_kwh: val(c, 'meter_power.discharged') != null ? val(c, 'meter_power.discharged') : val(c, 'meter_power.exported'),
    }),
    auto: (id, b) => {
      if (hasMode(b)) return setCap(id, 'target_power_mode', b.autoMode || 'device');
      report(b.name + ' heeft geen eigen regeling (geen target_power_mode): AUTO houdt hem op 0 W');
      return setCap(id, 'target_power', 0);
    },
    power: async (id, w, b) => { if (hasMode(b)) await setCap(id, 'target_power_mode', 'homey'); await setCap(id, 'target_power', w); },
  },
};

// ---------- helpers ----------
const VERSION = 'homeyscript 1.4';
const PROTOCOL = 1;
const ACTIONS = ['AUTO', 'VASTHOUDEN', 'LADEN', 'ONTLADEN'];
const OVERRIDE_ACTIONS = ['AUTO', 'VASTHOUDEN', 'LADEN'];
const QUARTER_MS = 15 * 60000;
const now = new Date();
const quarter = new Date(Math.floor(now.getTime() / QUARTER_MS) * QUARTER_MS).toISOString().slice(0, 16);
const round = (x, n) => { const f = Math.pow(10, n); return Math.round(x * f) / f; };
const caps = async id => { try { return (await Homey.devices.getDevice({ id })).capabilitiesObj || {}; } catch (e) { return {}; } };
function val(c, k) { return (c[k] && c[k].value != null) ? c[k].value : null; }
// Run a flow card of a device; on a connection error try once more.
async function card(id, name, args) {
  const o = { uri: 'homey:device:' + id, id: 'homey:device:' + id + ':' + name, args: args || {} };
  try { return await Homey.flow.runFlowCardAction(o); }
  catch (e) { await wait(2000); return await Homey.flow.runFlowCardAction(o); }
}
// Set a capability of a device; on a connection error try once more.
async function setCap(id, capability, value) {
  const o = { deviceId: id, capabilityId: capability, value };
  try { return await Homey.devices.setCapabilityValue(o); }
  catch (e) { await wait(2000); return await Homey.devices.setCapabilityValue(o); }
}
const hasMode = b => Object.prototype.hasOwnProperty.call(b.caps || {}, 'target_power_mode');
// Record an error or warning and post it on the Homey timeline (the same text at most once per 6 hours).
const report = text => {
  if (!live) { console.log('Melding (proef, niet geplaatst): ' + text); return; }
  global.set('laadplan_fout', new Date().toISOString() + ' ' + text);
  let reported = global.get('laadplan_melding');
  if (!reported || typeof reported !== 'object') reported = {};
  for (const k of Object.keys(reported)) if (Date.now() - reported[k] > 6 * 3600000) delete reported[k];
  if (reported[text]) return;
  reported[text] = Date.now();
  global.set('laadplan_melding', reported);
  Homey.flow.runFlowCardAction({ uri: 'homey:manager:notifications', id: 'homey:manager:notifications:create_notification', args: { text: 'Accu-Uitvoerder: ' + text } })
    .catch(e => console.log('Melding plaatsen mislukt: ' + e.message));
};

// ---------- what was asked: a quarter step, a status call or an override ----------
const argument = String((typeof args !== 'undefined' && args[0]) || '').trim().split(/\s+/);
if (argument[0] === 'ontdek') {
  if (!CONTAINER_URL) return 'Ontdekken: geen container ingesteld';
  const all = Object.values(await Homey.devices.getDevices());
  const devices = all.map(d => ({ id: d.id, naam: d.name, klasse: d.class, driver: d.driverId || d.driverUri || '', capabilities: d.capabilities || [] }));
  const res = await fetch(CONTAINER_URL.replace(/\/$/, '') + '/api/v1/ontdek', { method: 'POST', headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + CONTAINER_TOKEN }, body: JSON.stringify({ v: PROTOCOL, apparaten: devices }) });
  return res.ok ? 'Ontdekken: ' + devices.length + ' apparaten gemeld, kies ze nu in het dashboard (tab Start)' : 'Ontdekken mislukt: HTTP ' + res.status;
}
const mode = argument[0] === 'status' || argument[0] === 'override' ? 'status' : 'step';
if (argument[0] === 'override') {
  const minutes = Math.min(Number(argument[2]), 24 * 60);   // an override lasts a day at most
  if (argument[1] === 'uit') { if (live) global.set('laadplan_override', null); }
  else if (OVERRIDE_ACTIONS.includes(argument[1]) && minutes > 0) {
    if (live) global.set('laadplan_override', { actie: argument[1], tot: new Date(now.getTime() + minutes * 60000).toISOString() });
  } else return 'Onbekende override, gebruik bijvoorbeeld: override LADEN 120, of: override uit';
}
// the override set from Homey, as long as it lasts
let override = global.get('laadplan_override');
if (!override || !OVERRIDE_ACTIONS.includes(override.actie) || !(new Date(override.tot).getTime() > now.getTime())) override = null;
// what the dashboard said last about steering, kept for when the container cannot be reached
function rememberTrial(trial) {
  if (LIVE && trial !== (global.get('uitvoerder_proef') === true)) global.set('uitvoerder_proef', trial);
}
const post = async (path, body) => {
  const res = await Promise.race([
    fetch(CONTAINER_URL.replace(/\/$/, '') + path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + CONTAINER_TOKEN }, body: JSON.stringify(body) }),
    wait(TIMEOUT_MS).then(() => { throw new Error('geen antwoord binnen ' + TIMEOUT_MS / 1000 + ' s'); }),
  ]);
  if (!res.ok) throw new Error('HTTP ' + res.status);
  return res.json();
};

// ---------- 1. measure ----------
const meterCaps = await caps(METER.id);
const solarCaps = await Promise.all(SOLAR.map(s => caps(s.id)));
let previous = global.get('laadplan_actie');
previous = previous && typeof previous === 'object' ? { ...previous } : {};
for (const b of BATTERIES) {
  b.api = Object.assign({}, DRIVERS[b.driver], b.maxW ? { maxW: b.maxW } : {});
  b.method = b.autoMethod || b.api.autoMethod || 'native';
  b.caps = await caps(b.id);
  b.now = b.api.read(b.caps);
  b.previous = previous[b.name] || previous[b.id] || null;   // the old Laadplanner script stored by device id
}
let phases = ['l1', 'l2', 'l3'].map(f => val(meterCaps, 'measure_current.' + f));
let netW = val(meterCaps, 'measure_power');
// A meter that gives exactly the same figures while a battery changed by more than FROZEN_W stands still (Homey keeps
// showing the last value when the meter's app or cable stops). With its old figures every step would count the battery
// once more, up to full power, so it counts as a meter that is not there, until a figure changes.
const figures = JSON.stringify([netW, phases, val(meterCaps, 'meter_power.consumed'), val(meterCaps, 'meter_power.returned')]);
let seen = global.get('uitvoerder_meter');
if (!seen || seen.figures !== figures) seen = { figures, powers: {}, frozen: false };
for (const b of BATTERIES) {
  if (b.now.w == null) continue;
  if (seen.powers[b.name] == null) seen.powers[b.name] = b.now.w;
  else if (Math.abs(b.now.w - seen.powers[b.name]) > FROZEN_W) seen.frozen = true;
}
if (seen.frozen && (netW != null || phases.some(x => x != null))) { netW = null; phases = [null, null, null]; report('de meter geeft steeds dezelfde waarde, accu\'s vastgehouden tot hij weer verandert'); }
const measurement = {
  meter: { net_w: netW, afname_kwh: val(meterCaps, 'meter_power.consumed'), teruglevering_kwh: val(meterCaps, 'meter_power.returned'), fasen_a: phases },
  zon: SOLAR.map((s, i) => ({ naam: s.name, w: val(solarCaps[i], s.capability) })),
  accus: BATTERIES.map(b => ({ naam: b.name, ...b.now, laatste_opdracht: ACTIONS.includes(b.previous) ? b.previous : null })),
};

// ---------- 2. ask ----------
const validAnswer = a => a && a.v === PROTOCOL && Array.isArray(a.opdrachten) && Array.isArray(a.plan) && a.plan.every(x => Array.isArray(x))
  && a.opdrachten.every(o => o && typeof o.naam === 'string' && (!o.geldig_tot || new Date(o.geldig_tot).getTime() > now.getTime()));
let answer = null, source = 'container';
if (mode === 'status') {
  // every minute: only act when the container has new commands (strategy or override changed)
  if (!CONTAINER_URL) return 'Status: geen container ingesteld';
  let changed;
  try {
    const request = { v: PROTOCOL, t: now.toISOString(), koppeling: VERSION };
    if (override) request.override = { actie: override.actie, tot: override.tot, bron: 'homey' };
    if (!live) request.proef = true;
    changed = await post('/api/v1/status', request);
  } catch (e) {
    return 'Status: container niet bereikbaar (' + e.message + '); het kwartier regelt de terugval';
  }
  if (changed && typeof changed.sturen === 'boolean') rememberTrial(changed.sturen === false);   // also without commands
  if (!changed || !Array.isArray(changed.opdrachten)) return 'Status ' + now.toISOString().slice(11, 16) + ' UTC | geen wijziging';
  answer = { opdrachten: changed.opdrachten, plan: null, sturen: changed.sturen };   // sturen: false = trial, as in a step
  source = 'container, gewijzigde sturing';
} else if (CONTAINER_URL) {
  try {
    const request = { v: PROTOCOL, t: now.toISOString(), kwartier: quarter, koppeling: VERSION, meting: measurement, historie: null };
    if (!live) request.proef = true;
    if (now.getMinutes() < 15) request.historie = { accu_log: global.get('accu_log') || [] };   // once an hour, to recover after an outage
    answer = await post('/api/v1/stap', request);
    if (!validAnswer(answer)) throw new Error('onverwacht antwoord');
    if (live) global.set('uitvoerder_cache', { t: now.getTime(), antwoord: answer });
    rememberTrial(answer.sturen === false);
  } catch (e) {
    console.log('Container niet gebruikt: ' + e.message);
    answer = null;
  }
}

// fallback: the plan received last for this quarter, otherwise AUTO
if (!answer) {
  const cache = global.get('uitvoerder_cache');
  const row = cache && cache.antwoord && Array.isArray(cache.antwoord.plan) ? cache.antwoord.plan.find(x => Array.isArray(x) && x[0] === quarter) : null;
  if (cache && row && now.getTime() - cache.t < CACHE_MAX_MIN * 60000) {
    source = 'bewaard plan van ' + new Date(cache.t).toISOString().slice(11, 16) + ' UTC';
    // row[7] = action per battery (only for the quarter the plan was made in), otherwise the joint action
    const perBattery = row[7] && typeof row[7] === 'object' ? row[7] : {};
    const joint = row[1] === 'VERKOPEN' ? 'ONTLADEN' : row[1];
    answer = { opdrachten: BATTERIES.map(b => ({ naam: b.name, actie: perBattery[b.name] || joint, vermogen_w: b.api.maxW, reden: 'bewaard plan' })), plan: cache.antwoord.plan, gemaakt: cache.antwoord.gemaakt };
  } else {
    source = 'terugval AUTO';
    answer = { opdrachten: BATTERIES.map(b => ({ naam: b.name, actie: 'AUTO', vermogen_w: 0, reden: 'geen plan' })), plan: null };
  }
  // the dashboard's last word was trial: a container that drops away must not make this script live
  if (CONTAINER_URL && global.get('uitvoerder_proef') === true) answer.sturen = false;
  if (CONTAINER_URL) report('container niet bereikbaar, ' + (source === 'terugval AUTO' ? "accu's op AUTO (volgen het huis)" : 'verder met het bewaarde plan'));
}

// ---------- 3. check and 4. execute ----------
// expected demand of the house this quarter (W, + = demand), as the plan has it; without a plan the meter
if (answer.sturen === false && live) {
  // a battery that keeps its last power would go on with it unwatched: hand it back to its own control, once
  const release = BATTERIES.filter(b => b.api.holds && b.previous);
  for (const b of release) {
    try { await b.api.auto(b.id, b); delete previous[b.name]; delete previous[b.id]; }
    catch (e) { report(b.name + ' niet teruggegeven aan zichzelf: ' + e.message); }   // tried again at the next step
  }
  if (release.length) global.set('laadplan_actie', { ...previous });
  live = false; source += ' (proef: dashboard staat op niet sturen)';
}
const planRow = Array.isArray(answer.plan) ? answer.plan.find(x => Array.isArray(x) && x[0] === quarter) : null;
const demandW = planRow && typeof planRow[5] === 'number' ? planRow[5] : (netW || 0);
const run = live ? (f => f()) : (async () => {});   // trial: no flow cards
const maxCurrent = Math.max(...phases.map(x => Math.abs(x || 0)));
// fuse: what may still be added per phase (W). Batteries share it: every step up of one leaves less for the next, also a
// step from delivering to less or nothing (the demand it was hiding comes back on the phase). So those are claimed first,
// for every battery, and what is left is for charging. A battery without a known phase may be on any of them: it gets
// the room of the busiest phase and claims it on all.
const fuseBudgetW = phases.map(x => (PHASE_MAX_A - Math.abs(x || 0)) * 230);
const phasesOf = b => (b.phase >= 1 && b.phase <= 3 && phases[b.phase - 1] != null ? [b.phase - 1] : [0, 1, 2]);
const fuseRoom = (b, ownW) => Math.floor((Math.min(...phasesOf(b).map(i => fuseBudgetW[i])) + Math.max(0, ownW)) / 50) * 50;
const claimFuse = (b, ownW, newW) => { for (const i of phasesOf(b)) fuseBudgetW[i] -= Math.max(0, newW - ownW); };
const done = [];
const reserveOf = b => Math.max(b.min, HARDWARE_MIN_PCT);
const requestedAction = b => { const o = answer.opdrachten.find(x => x && x.naam === b.name) || {}; return ACTIONS.includes(o.actie) ? o.actie : 'AUTO'; };
// a battery with a reserve above the hardware minimum is not discharged below it
const blockedByReserve = (b, action) => b.min > HARDWARE_MIN_PCT && b.now.soc != null && b.now.soc <= b.min && (action === 'ONTLADEN' || (action === 'AUTO' && (demandW > 0 || (b.method === 'native' && (houseW || 0) > 0))));

// follow the house: what the house needs now = the meter minus what the batteries do (+ = charging); + = demand
const houseW = netW == null ? null : netW - BATTERIES.reduce((sum, b) => sum + (b.now.w || 0), 0);
const followers = houseW == null ? [] : BATTERIES.filter(b => b.method === 'follow' && requestedAction(b) === 'AUTO' && !blockedByReserve(b, 'AUTO')
  && (houseW > 0 ? (b.now.soc == null || b.now.soc > reserveOf(b)) : ((b.now.soc == null || b.now.soc < FULL_PCT) && !(b.now.temp != null && b.now.temp < COLD_STOP_C))));   // a freezing battery takes no surplus either
const followW = {};   // per battery: + = deliver, - = store surplus
for (const b of followers) {
  let w = houseW / followers.length * (houseW > 0 ? FOLLOW_FACTOR : 1);
  if (w > 0 && b.now.soc != null && b.now.soc - reserveOf(b) < FOLLOW_NEAR_RESERVE_PCT) w = Math.min(w, FOLLOW_NEAR_RESERVE_MAX_W);
  w = Math.max(-b.api.maxW, Math.min(b.api.maxW, w));
  followW[b.name] = Math.abs(w) < FOLLOW_MIN_W ? 0 : Math.round(w);
}
// what a battery will deliver this step (W); 0 for one that holds or charges
const delivers = b => {
  const action = requestedAction(b);
  if (blockedByReserve(b, action)) return 0;
  if (action === 'ONTLADEN') {
    const asked = Number(answer.opdrachten.find(x => x && x.naam === b.name).vermogen_w);
    return Math.max(MIN_CHARGE_W, Math.min(b.api.maxW, asked > 0 ? asked : b.api.maxW));
  }
  if (action !== 'AUTO') return 0;
  return b.method === 'follow' ? Math.max(0, followW[b.name] || 0) : Math.max(0, -(b.now.w || 0));   // its own AUTO goes on
};
// a power that could not be read: the battery may be delivering all it can
for (const b of BATTERIES) claimFuse(b, b.now.w == null ? -b.api.maxW : Math.min(0, b.now.w), -delivers(b));
for (const b of followers) {
  if (followW[b.name] >= 0) continue;   // store a surplus, as far as the fuse allows
  const w = Math.min(-followW[b.name], Math.max(0, fuseRoom(b, b.now.w || 0)));
  followW[b.name] = w < FOLLOW_MIN_W ? 0 : -Math.round(w);
  claimFuse(b, Math.max(0, b.now.w || 0), -followW[b.name]);
}
// every battery on its own: a failure of one does not stop the other
await Promise.all(BATTERIES.map(async b => {
  try {
    const o = answer.opdrachten.find(x => x && x.naam === b.name) || { actie: 'AUTO', vermogen_w: 0 };
    const maxW = b.api.maxW;
    const asked = Number(o.vermogen_w) > 0 ? Number(o.vermogen_w) : maxW;
    let action = ACTIONS.includes(o.actie) ? o.actie : 'AUTO';
    let power = Math.min(maxW, asked);
    let note = '';
    const { soc, temp, stil_s: silent } = b.now;
    const ownPower = b.now.w || 0;   // + = charging

    if (silent != null && silent > SILENT_ALARM_S) report(b.name + ' stuurt geen data meer, controleer wifi en de accu-app in Homey');
    else if (b.previous === 'LADEN' && soc != null && soc < 97 && ownPower < 200) report(b.name + ' laadt niet terwijl dat wel de opdracht was');
    else if (b.previous === 'AUTO' && houseW != null && houseW > FOLLOW_ALARM_W && soc != null && soc - reserveOf(b) > FOLLOW_NEAR_RESERVE_PCT && -ownPower < FOLLOW_MIN_W) report(b.name + ' levert niet aan het huis terwijl dat wel de opdracht was');
    if (blockedByReserve(b, action)) { action = 'VASTHOUDEN'; note = ' (reserve ' + b.min + '%)'; }
    if (action === 'AUTO' && b.method === 'follow' && houseW == null) { action = 'VASTHOUDEN'; note = ' (meter onbekend)'; report(b.name + ': geen meterwaarde, accu vastgehouden op 0 W'); }
    if (action === 'LADEN') {
      power = Math.min(power, fuseRoom(b, ownPower));   // up to the first await this runs battery by battery, so the budget is right
      // no current on any phase: the fuse cannot be checked, so nothing is charged from the grid (the bridge does the same)
      if (!phases.some(x => x != null)) { action = 'VASTHOUDEN'; note = ' (zekering onbekend)'; report(b.name + ': zekering onbekend (geen stroom per fase), niet geladen'); }
      else if (temp != null && temp < COLD_STOP_C) { action = 'VASTHOUDEN'; note = ' (te koud: ' + temp + ' C)'; }
      else if (power < MIN_CHARGE_W) { action = 'VASTHOUDEN'; note = ' (geen ruimte op de zekering, ' + round(maxCurrent, 1) + ' A)'; }
      else if (power < maxW) note = ' ' + power + ' W';
    }

    if (action === 'LADEN') claimFuse(b, Math.max(0, ownPower), power);
    if (action === 'LADEN') await run(() => b.api.power(b.id, power, b));
    else if (action === 'ONTLADEN') await run(() => b.api.power(b.id, -Math.max(MIN_CHARGE_W, power), b));
    else if (action === 'VASTHOUDEN') await run(() => b.api.power(b.id, 0, b));
    else if (b.method === 'follow') {   // a fixed power every step: it follows the house, so it has to be renewed
      const w = followW[b.name] || 0;
      await run(() => b.api.power(b.id, w ? -w : 0, b));
      note = ' volgt het huis ' + w + ' W';
    }
    else if (b.previous !== 'AUTO' || now.getMinutes() < 15) await run(() => b.api.auto(b.id, b));   // repeat AUTO every hour

    previous[b.name] = action;
    delete previous[b.id];
    done.push(b.name + ' ' + action + note);
  } catch (e) {
    done.push(b.name + ' MISLUKT');
    report(b.name + ' aansturen mislukt: ' + e.message);
  }
}));
if (live) global.set('laadplan_actie', previous);
if (live && mode === 'step') global.set('uitvoerder_meter', seen);

// keep the plan in the old shape, so the Klimaat-Regelaar can still read it
if (live && Array.isArray(answer.plan)) {
  global.set('laadplan', { gemaakt: answer.gemaakt || now.toISOString(), live: true, actie: (answer.plan.find(x => Array.isArray(x) && x[0] === quarter) || [])[1] || null, regels: answer.plan, bron: source });
}

// advice for other consumers: only what is still valid, so a stored answer never leaves old advice behind
const advice = (Array.isArray(answer.adviezen) ? answer.adviezen : [])
  .filter(a => a && typeof a.soort === 'string' && new Date(a.tot).getTime() > now.getTime());
if (live && mode !== 'status') global.set('laadplan_adviezen', advice);

const summary = 'Uitvoerder ' + quarter + ' UTC | ' + (live ? 'LIVE' : 'PROEF, niets aangestuurd') + ' | ' + source + ' | ' + done.join(', ');
console.log(summary);
return summary;
