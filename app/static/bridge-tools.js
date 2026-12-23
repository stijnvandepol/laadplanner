/* Start tab, "Zonder Homey" step: the tools around a driver row. "Test dit apparaat" (the bridge reads the device
   once with the values in the form, it never writes), "Zoek apparaten" (a read-only network search) and the panel
   "Eigen drivers" (load errors, when the bridge last reported). Used by start.js; loaded by i18n.js before it.
   The container keeps one job at a time: a new test or search replaces the previous one, so only one poller runs.
   Everything the bridge or a driver sent is shown with textContent, never parsed as HTML. */
(function () {
  'use strict';
  const { t, locale } = window.I18N;
  const POLL_MS = 1000;        // ask for the state of the job every second
  const MAX_MS = 60000;        // the container gives the bridge 60 s to pick a job up; stop waiting then too
  const BEZIG_MS = 50000;      // a picked-up job has 45 s on the server (api.JOB_BUSY_S); stop waiting a bit later
  const STIL_W = 20;           // a battery within +-20 W counts as idle, as on the Nu tab
  const MAX_FOUTEN = 3;        // failed polls in a row before the page says the dashboard does not answer
  // the start of the server's refusal when a saved password would go to a changed device (bridgeconf.SECRET_RETYPE)
  const WACHTWOORD_OPNIEUW = 'Vul het wachtwoord opnieuw in';

  const el = (soort, eigenschappen, ...kinderen) => {
    const e = document.createElement(soort);
    for (const [k, v] of Object.entries(eigenschappen || {})) { if (k.startsWith('aria-') || k === 'role' || k === 'for') e.setAttribute(k, v); else e[k] = v; }
    e.append(...kinderen);
    return e;
  };
  const haal = async pad => { const r = await fetch(pad, { cache: 'no-store' }); if (!r.ok) throw Object.assign(new Error('HTTP ' + r.status), { status: r.status }); return r.json(); };
  const post = (pad, body) => fetch(pad, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Laadplanner': '1' }, body: JSON.stringify(body) });

  // ---------- pure helpers (tested under node) ----------
  const getal = (v, d, teken) => Number(v).toLocaleString(locale, { minimumFractionDigits: d, maximumFractionDigits: d, signDisplay: teken ? 'exceptZero' : 'auto' });
  const isW = key => key === 'w' || key.endsWith('_w');
  // the unit of a reading, by its key (the read keys of the bridge roles)
  function eenheid(key) {
    if (key === 'soc') return '%';
    if (key === 'temp') return '°C';
    if (key === 'silent_s') return 's';
    if (key === 'phases_a') return 'A';
    if (key.endsWith('_kwh')) return 'kWh';
    if (isW(key)) return 'W';
    return '';
  }
  const watt = v => getal(Math.round(v), 0, true) + ' W';
  // a reading as text with its unit; power with its sign, because the sign is what the user has to check
  function waarde(key, v) {
    if (key === 'phases_a') {
      const lijst = Array.isArray(v) ? v : [];
      return [0, 1, 2].map(i => 'L' + (i + 1) + ' ' + (typeof lijst[i] === 'number' ? getal(lijst[i], 1) + ' A' : t('bt.geen_waarde'))).join(' · ');
    }
    if (typeof v !== 'number' || !isFinite(v)) return t('bt.geen_waarde');
    if (isW(key)) return watt(v);
    const d = { soc: 0, temp: 1, silent_s: 0 }[key];
    return getal(v, d != null ? d : (key.endsWith('_kwh') ? 2 : 1)) + ' ' + eenheid(key);
  }
  // the lines that say what the sign of the power means for this role, so a wrong sign is seen before going live
  function tekenRegels(rol, lezing) {
    const sleutel = rol === 'meter' ? 'net_w' : 'w';
    const v = lezing ? lezing[sleutel] : null;
    if (typeof v !== 'number' || !isFinite(v)) return [t('bt.teken.geen')];
    const w = watt(v), r = Math.round(v);
    let regel;
    if (rol === 'battery') regel = v > STIL_W ? 'bt.teken.accu_laadt' : v < -STIL_W ? 'bt.teken.accu_ontlaadt' : 'bt.teken.accu_stil';
    else if (rol === 'meter') regel = r > 0 ? 'bt.teken.meter_afname' : r < 0 ? 'bt.teken.meter_terug' : 'bt.teken.meter_nul';
    else regel = r > 0 ? 'bt.teken.zon_levert' : r < 0 ? 'bt.teken.zon_negatief' : 'bt.teken.zon_niets';
    return [t(regel, { w }), t('bt.afspraak.' + rol), t('bt.teken.controleer')];
  }
  // "3 minutes ago" for an ISO time; now in ms is passed in so it can be tested
  function relTijd(iso, nu) {
    const tm = typeof iso === 'string' ? Date.parse(iso) : NaN;
    if (isNaN(tm)) return t('bt.tijd.onbekend');
    const min = Math.floor((nu - tm) / 60000);
    if (min < 1) return t('bt.tijd.zojuist');
    if (min < 60) return t('bt.tijd.min', { n: min });
    if (min < 48 * 60) return t('bt.tijd.uur', { n: Math.floor(min / 60) });
    return t('bt.tijd.dag', { n: Math.floor(min / 1440) });
  }
  // the text of a driver in the select: a custom driver says so, an untested one too
  // a built-in driver by the name of the device, a custom one by its own name
  function driverNaam(naam, d) { const k = 'bt.driver.' + naam, tekst = t(k); return d.eigen || tekst === k ? naam : tekst; }
  const optieTekst = (naam, d) => driverNaam(naam, d) + (d.eigen ? ' (' + t('bt.eigen_badge') + ')' : d.verified ? '' : ' (' + t('start.bridge_ongetest') + ')');
  // the name of a saved driver that is not among the choices of its slot (not reported now, or another role), else null
  const ontbrekend = (huidig, passend) => (huidig && typeof huidig.driver === 'string' && huidig.driver && !Object.prototype.hasOwnProperty.call(passend || {}, huidig.driver) ? huidig.driver : null);
  // what a failed poll means: a lost login or a lost job at once, anything else (network, server error) after a few
  function pollFout(code, aantal) {
    if (code === 401) return 'bt.dashboard_login';
    if (code === 404) return 'bt.taak_kwijt';
    return aantal >= MAX_FOUTEN ? 'bt.dashboard_stil' : null;
  }
  // the panel shows when there is something to say: a custom driver, a load error, or a bridge that reported
  const toonPaneel = d => Boolean(d && (Object.values(d.drivers || {}).some(x => x.eigen) || (d.fouten || []).length || d.bridge_gezien));

  // ---------- one job at a time ----------
  let lopend = null;
  function stop(melding) {
    if (!lopend) return;
    lopend.gestopt = true;
    clearTimeout(lopend.timer);
    if (melding && lopend.status.isConnected) lopend.status.textContent = melding;
    lopend = null;
  }
  const zichtbaar = e => e.isConnected && !e.closest('[hidden]');
  // posts a job and polls it; render(resultaat) fills uit when the bridge answered
  async function voerUit(body, status, uit, render, maxMs = MAX_MS) {
    stop(t('bt.vervangen'));
    const taak = { gestopt: false, timer: null, status };
    lopend = taak;
    uit.replaceChildren();
    status.textContent = t('bt.versturen');
    let id;
    try {
      const r = await post('/api/bridge/job', body);
      const a = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof a.fout === 'string' ? a.fout : 'HTTP ' + r.status);
      id = a.id;
    } catch (e) {
      if (taak.gestopt) return;
      lopend = null;
      const tekst = String(e.message || e);
      status.textContent = '';
      uit.replaceChildren(fout(wachtwoordOpnieuw(tekst) ? t('bt.wachtwoord_opnieuw') : t('bt.niet_gestart', { fout: tekst })));
      return;
    }
    const begin = Date.now();
    let fouten = 0, bezigSinds = null;   // when the bridge was first seen working on it: from then the busy limit counts
    const einde = sleutel => { lopend = null; status.textContent = t(sleutel); };
    const teLaat = () => (bezigSinds !== null ? Date.now() - bezigSinds >= BEZIG_MS : Date.now() - begin >= maxMs);
    const volgende = async () => {
      if (taak.gestopt) return;
      if (!zichtbaar(status)) { stop(); return; }      // redrawn (after a save) or another tab: nobody looks
      let s = null, code = 0;
      try { s = await haal('/api/bridge/job?id=' + encodeURIComponent(id)); } catch (e) { code = e.status || 0; }
      if (taak.gestopt) return;
      if (!s || typeof s !== 'object') {               // the dashboard itself did not answer: not the bridge's fault
        fouten += 1;
        const sleutel = pollFout(code, fouten);
        if (sleutel || teLaat()) { einde(sleutel || 'bt.dashboard_stil'); return; }
        taak.timer = setTimeout(volgende, POLL_MS);
        return;
      }
      fouten = 0;
      if (s.staat === 'klaar') {
        lopend = null;
        status.textContent = s.resultaat && s.resultaat.ok ? t('bt.klaar') : '';
        render(s.resultaat || {});
        return;
      }
      if (s.staat === 'verlopen' && s.soort == null) { einde('bt.taak_kwijt'); return; }   // replaced or unknown id
      if (s.staat === 'bezig' && bezigSinds === null) bezigSinds = Date.now();
      // picked up and then expired: the bridge is there, the device did not answer in time
      if (s.staat === 'verlopen') { einde(s.opgehaald || bezigSinds !== null ? 'bt.apparaat_stil' : 'bt.reageert_niet'); return; }
      if (teLaat()) { einde(bezigSinds !== null ? 'bt.apparaat_stil' : 'bt.reageert_niet'); return; }
      status.textContent = t(s.staat === 'bezig' ? 'bt.bezig' : 'bt.wachten');
      taak.timer = setTimeout(volgende, POLL_MS);
    };
    volgende();
  }
  if (typeof window.addEventListener === 'function') window.addEventListener('hashchange', () => stop());

  const fout = tekst => el('p', { className: 'bridge-fout bt-fout', role: 'alert', textContent: tekst });

  function toonLezing(uit, rol, r) {
    if (!r.ok) { uit.replaceChildren(fout(t('bt.test_mislukt', { fout: String(r.fout || '') }))); return; }
    const lezing = r.lezing || {};
    const lijst = el('dl', { className: 'bt-lezing' });
    for (const [k, v] of Object.entries(lezing)) lijst.append(el('dt', { textContent: t('bt.veld.' + k) }), el('dd', { textContent: waarde(k, v) }));
    const leeg = Object.values(lezing).every(v => v == null || (Array.isArray(v) && v.every(x => x == null)));
    uit.replaceChildren(
      el('p', { className: 'bt-kop', textContent: t('bt.gelezen') + (typeof r.ms === 'number' ? ' ' + t('bt.in_ms', { ms: r.ms }) : '') }),
      lijst,
      ...(leeg ? [el('p', { className: 'tekst', textContent: t('bt.alles_leeg') })] : []),
      el('div', { className: 'bt-teken' }, ...tekenRegels(rol, lezing).map(x => el('p', { textContent: x }))));
  }

  function toonGevonden(uit, r, hostVeld) {
    if (!r.ok) { uit.replaceChildren(fout(t('bt.zoek_mislukt', { fout: String(r.fout || '') }))); return; }
    const gevonden = Array.isArray(r.gevonden) ? r.gevonden : [];
    if (!gevonden.length) { uit.replaceChildren(el('p', { className: 'tekst', textContent: t('bt.niets_gevonden') })); return; }
    const veld = hostVeld();
    const melding = el('p', { className: 'kaart-sub', role: 'status' });
    const items = gevonden.map(g => {
      const inhoud = [el('span', { className: 'bt-naam', textContent: (g.naam || t('bt.zonder_naam')) + ' · ' + g.host })];
      if (g.info) inhoud.push(el('span', { className: 'bt-info', textContent: g.info }));
      if (!veld) return el('li', { className: 'bt-gevonden-tekst' }, ...inhoud);
      const knop = el('button', { type: 'button', className: 'knop bt-knop bt-gevonden' }, ...inhoud);
      knop.addEventListener('click', () => {
        const v = hostVeld();
        if (!v) return;
        v.value = g.host;
        v.focus();
        melding.textContent = t('bt.host_gezet', { host: g.host });
      });
      return el('li', {}, knop);
    });
    uit.replaceChildren(el('p', { className: 'bt-kop', textContent: t(veld ? 'bt.gevonden_kies' : 'bt.gevonden') }), el('ul', { className: 'bt-lijst' }, ...items), melding);
  }

  // The tools under one driver row. opties: {slot, rol, naam (null for the meter), driver, d (catalogue entry),
  // lees() -> {driver, settings} with the unsaved form values, hostVeld() -> the host input or null}
  function gereedschap(o) {
    const kinderen = [];
    if (o.d.eigen) kinderen.push(el('p', { className: 'kaart-sub bt-eigen', textContent: t('bt.eigen_noot') }));
    const status = el('p', { className: 'kaart-sub bt-status', role: 'status' });
    const uit = el('div', { className: 'bt-uit' });
    let uitSoort = null;   // what uit shows or waits for: 'test' or 'zoek'
    const test = el('button', { type: 'button', className: 'knop bt-knop', textContent: t('bt.test') });
    test.addEventListener('click', () => {
      const item = o.lees();
      if (!item) { status.textContent = t('bt.kies_driver'); return; }
      const body = { soort: 'test', slot: o.slot, driver: item.driver, settings: item.settings };
      if (o.naam) body.naam = o.naam;    // needed to restore a saved password ('***') on the server
      uitSoort = 'test';
      voerUit(body, status, uit, r => toonLezing(uit, o.rol, r));
    });
    const knoppen = el('div', { className: 'knoppen' }, test, el('span', { className: 'kaart-sub', textContent: t('bt.test_noot') }));
    if (o.d.zoeken) {
      const zoek = el('button', { type: 'button', className: 'knop bt-knop', textContent: t('bt.zoek') });
      zoek.addEventListener('click', () => {
        uitSoort = 'zoek';
        const taak = { soort: 'zoek', driver: o.driver };
        if (o.d.zoek_met) {                 // this search needs the address and key that are in the form
          const nu = o.lees();
          Object.assign(taak, { slot: o.slot, settings: (nu && nu.settings) || {} }, o.naam ? { naam: o.naam } : {});
        }
        voerUit(taak, status, uit, r => toonGevonden(uit, r, o.hostVeld));
      });
      knoppen.append(zoek);
    }
    kinderen.push(knoppen, status, uit);
    const g = el('div', { className: 'bt-gereedschap' }, ...kinderen);
    // the form values changed: a test result (or a running test) no longer belongs to them; a search list stays
    g.wis = () => {
      if (uitSoort !== 'test') return;
      if (lopend && lopend.status === status) stop();
      uitSoort = null;
      status.textContent = '';
      uit.replaceChildren();
    };
    return g;
  }

  // The panel "Eigen drivers", or null when there is nothing to say
  function paneel(d, nu = Date.now()) {
    if (!toonPaneel(d)) return null;
    const eigen = Object.entries(d.drivers || {}).filter(([, x]) => x.eigen);
    const fouten = (d.fouten || []).filter(f => f && typeof f === 'object');
    const delen = [
      el('h3', { className: 'bridge-h', textContent: t('bt.paneel_kop') }),
      el('p', { className: 'tekst', textContent: t('bt.geen_afscherming') }),
      el('p', { className: 'kaart-sub' }, t('bt.uitleg_pad') + ' ', el('code', { textContent: 'docs/drivers.md' })),
      el('p', { className: 'tekst', textContent: d.bridge_gezien ? t('bt.gezien', { wanneer: relTijd(d.bridge_gezien, nu) }) : t('bt.nooit_gezien') }),
    ];
    if (eigen.length) delen.push(el('ul', { className: 'bt-lijst' }, ...eigen.map(([n, x]) => el('li', { textContent: n + ' · ' + t('bt.rol.' + x.rol) + ' · ' + t('start.bridge_ongetest') }))));
    else delen.push(el('p', { className: 'tekst', textContent: t('bt.geen_eigen') }));
    if (fouten.length) {
      delen.push(el('p', { className: 'bt-kop', textContent: t('bt.fouten_kop') }),
        el('ul', { className: 'bt-lijst bt-fouten' }, ...fouten.map(f => el('li', {}, el('strong', { textContent: String(f.bestand) }), ': ' + String(f.fout)))));
    }
    return el('div', { className: 'bt-paneel' }, ...delen);
  }

  // the server refused because a saved password would go to a changed device (a test or a save)
  const wachtwoordOpnieuw = tekst => typeof tekst === 'string' && tekst.startsWith(WACHTWOORD_OPNIEUW);
  window.BridgeTools = { eenheid, waarde, tekenRegels, relTijd, driverNaam, optieTekst, ontbrekend, pollFout, toonPaneel, gereedschap, paneel, stop, wachtwoordOpnieuw };
})();
