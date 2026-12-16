/* Start tab, "Zonder Homey" step: the tools around a driver row. "Test dit apparaat" (the bridge reads the device
   once with the values in the form, it never writes), "Zoek apparaten" (a read-only network search) and the panel
   "Eigen drivers" (load errors, when the bridge last reported). Used by start.js; loaded by i18n.js before it.
   The container keeps one job at a time: a new test or search replaces the previous one, so only one poller runs.
   Everything the bridge or a driver sent is shown with textContent, never parsed as HTML. */
(function () {
  'use strict';
  const { t, locale } = window.I18N;
  const POLL_MS = 1000;        // ask for the state of the job every second
  const MAX_MS = 60000;        // the container gives the bridge 60 s; stop waiting then too
  const STIL_W = 20;           // a battery within +-20 W counts as idle, as on the Nu tab

  const el = (soort, eigenschappen, ...kinderen) => {
    const e = document.createElement(soort);
    for (const [k, v] of Object.entries(eigenschappen || {})) { if (k.startsWith('aria-') || k === 'role' || k === 'for') e.setAttribute(k, v); else e[k] = v; }
    e.append(...kinderen);
    return e;
  };
  const haal = async pad => { const r = await fetch(pad, { cache: 'no-store' }); if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); };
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
  const optieTekst = (naam, d) => naam + (d.eigen ? ' (' + t('bt.eigen_badge') + ')' : d.verified ? '' : ' (' + t('start.bridge_ongetest') + ')');
  // the name of a saved driver that the catalogue no longer holds, else null
  const ontbrekend = (huidig, drivers) => (huidig && typeof huidig.driver === 'string' && huidig.driver && !Object.prototype.hasOwnProperty.call(drivers || {}, huidig.driver) ? huidig.driver : null);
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
      status.textContent = t('bt.niet_gestart', { fout: String(e.message || e) });
      return;
    }
    const begin = Date.now();
    const volgende = async () => {
      if (taak.gestopt) return;
      if (!zichtbaar(status)) { stop(); return; }      // redrawn (after a save) or another tab: nobody looks
      let s = null;
      try { s = await haal('/api/bridge/job?id=' + encodeURIComponent(id)); } catch (e) { s = null; }
      if (taak.gestopt) return;
      if (s && s.staat === 'klaar') {
        lopend = null;
        status.textContent = s.resultaat && s.resultaat.ok ? t('bt.klaar') : '';
        render(s.resultaat || {});
        return;
      }
      if ((s && s.staat === 'verlopen') || Date.now() - begin >= maxMs) {
        lopend = null;
        status.textContent = t('bt.reageert_niet');
        return;
      }
      status.textContent = t(s && s.staat === 'bezig' ? 'bt.bezig' : 'bt.wachten');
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
    const test = el('button', { type: 'button', className: 'knop bt-knop', textContent: t('bt.test') });
    test.addEventListener('click', () => {
      const item = o.lees();
      if (!item) { status.textContent = t('bt.kies_driver'); return; }
      const body = { soort: 'test', slot: o.slot, driver: item.driver, settings: item.settings };
      if (o.naam) body.naam = o.naam;    // needed to restore a saved password ('***') on the server
      voerUit(body, status, uit, r => toonLezing(uit, o.rol, r));
    });
    const knoppen = el('div', { className: 'knoppen' }, test, el('span', { className: 'kaart-sub', textContent: t('bt.test_noot') }));
    if (o.d.zoeken) {
      const zoek = el('button', { type: 'button', className: 'knop bt-knop', textContent: t('bt.zoek') });
      zoek.addEventListener('click', () => voerUit({ soort: 'zoek', driver: o.driver }, status, uit, r => toonGevonden(uit, r, o.hostVeld)));
      knoppen.append(zoek);
    }
    kinderen.push(knoppen, status, uit);
    return el('div', { className: 'bt-gereedschap' }, ...kinderen);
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

  window.BridgeTools = { eenheid, waarde, tekenRegels, relTijd, optieTekst, ontbrekend, toonPaneel, gereedschap, paneel, stop };
})();
