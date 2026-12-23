/* Start tab: the guided setup as cards, each with a tick when it is done. A fresh installation gets the wizard
   (wizard.js) first, which borrows cards from here (Start.kaarten). Loaded by i18n.js before app.js. */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const { t } = window.I18N;
  const el = (soort, eigenschappen, ...kinderen) => {
    const e = document.createElement(soort);
    // aria-*, role and for are attributes, not properties: setting them as properties does nothing
    for (const [k, v] of Object.entries(eigenschappen || {})) { if (k.startsWith('aria-') || k === 'role' || k === 'for') e.setAttribute(k, v); else e[k] = v; }
    e.append(...kinderen);
    return e;
  };
  const haal = async pad => { const r = await fetch(pad, { cache: 'no-store' }); if (!r.ok) throw Object.assign(new Error('HTTP ' + r.status), { status: r.status }); return r.json(); };
  const post = (pad, body) => fetch(pad, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Laadplanner': '1' }, body: JSON.stringify(body) });

  const kopieer = async (tekst, knop) => {
    try { await navigator.clipboard.writeText(tekst); knop.textContent = t('start.gekopieerd'); }
    catch (e) { knop.textContent = t('start.kopieer_mislukt'); }
    setTimeout(() => { knop.textContent = t('start.kopieer'); }, 2500);
  };

  // nr: null in the wizard, where the screens have the numbers
  // klaar: true = done, false = to do, null = optional (a step not everyone needs, e.g. the bridge for Homey users)
  function stap(nr, klaar, titel, ...inhoud) {
    const staat = klaar ? '✓ ' + t('start.klaar') : klaar === null ? t('start.optioneel') : t('start.open');
    return el('section', { className: 'kaart start-stap' },
      el('div', { className: 'kaart-kop' }, el('h2', { textContent: (nr ? nr + '. ' : '') + t(titel) }),
        el('span', { className: 'kaart-sub', textContent: staat })),
      ...inhoud);
  }
  const tekst = (sleutel, vars) => el('p', { className: 'tekst', textContent: t(sleutel, vars) });


  const ROLLEN = ['', 'meter', 'zon', 'accu'];
  async function apparatenStap(mag, nr = 4) {
    if (!mag) return stap(nr, false, 'start.apparaten_kop', tekst('start.script_na_wachtwoord'));
    const d = await haal('/api/v1/ontdek');
    if (!d.apparaten.length) return stap(nr, false, 'start.apparaten_kop', tekst('start.apparaten_leeg'));
    // per device: the saved choice if there is one, otherwise the suggestion
    const keuze = d.keuze, rolVan = {}, driverVan = {}, naamVan = {};
    for (const a of d.apparaten) { rolVan[a.id] = a.gok.rol || ''; driverVan[a.id] = a.gok.driver || 'homey_target_power'; }
    if (keuze) {
      for (const a of d.apparaten) rolVan[a.id] = '';
      rolVan[keuze.meter] = 'meter';
      for (const z of keuze.zon) rolVan[z.id] = 'zon';
      for (const b of keuze.accus) { rolVan[b.id] = 'accu'; driverVan[b.id] = b.driver; naamVan[b.id] = b.naam; }
    }
    // a battery without a saved name gets the next free name of the profile, so two batteries never start equal
    const vrij = [...d.accus].sort().filter(n => !Object.values(naamVan).includes(n));
    for (const a of d.apparaten) if (rolVan[a.id] === 'accu' && !naamVan[a.id]) naamVan[a.id] = vrij.shift() || d.accus[0];
    const rolSel = {}, driverSel = {}, naamSel = {};
    const rijen = d.apparaten.filter(a => rolVan[a.id] || a.capabilities.includes('measure_power') || a.capabilities.includes('measure_battery')).map(a => {
      rolSel[a.id] = el('select', {}, ...ROLLEN.map(r => el('option', { value: r, textContent: t('start.rol.' + (r || 'geen')), selected: r === rolVan[a.id] })));
      driverSel[a.id] = el('select', {}, ...['marstek_venus', 'homey_target_power'].map(x => el('option', { value: x, textContent: x, selected: x === driverVan[a.id] })));
      naamSel[a.id] = el('select', {}, ...d.accus.map(n => el('option', { value: n, textContent: n, selected: n === naamVan[a.id] })));
      const accuKeuze = el('td', {}, driverSel[a.id], naamSel[a.id]);
      const toonAccu = () => { accuKeuze.hidden = rolSel[a.id].value !== 'accu'; };
      rolSel[a.id].addEventListener('change', toonAccu); toonAccu();
      return el('tr', {}, el('td', { textContent: a.naam || a.id }), el('td', { textContent: a.klasse }), el('td', {}, rolSel[a.id]), accuKeuze);
    });
    const status = el('span', { className: 'kaart-sub' });
    const opslaan = el('button', { type: 'button', className: 'knop knop-hoofd', textContent: t('start.apparaten_opslaan') });
    opslaan.addEventListener('click', async () => {
      const ids = r => d.apparaten.filter(a => rolSel[a.id] && rolSel[a.id].value === r).map(a => a.id);
      const body = {
        meter: ids('meter')[0],
        zon: ids('zon').map((id, i) => ({ id, capability: 'measure_power', naam: 'zon-' + (i + 1) })),
        accus: ids('accu').map(id => ({ id, driver: driverSel[id].value, naam: naamSel[id].value })),
      };
      if (ids('meter').length !== 1) { status.textContent = t('start.een_meter'); return; }
      const r = await post('/api/v1/koppeling', body);
      const antwoord = await r.json().catch(() => ({}));
      if (!r.ok) { status.textContent = antwoord.fout || ('HTTP ' + r.status); return; }
      laad();
    });
    return stap(nr, Boolean(keuze), 'start.apparaten_kop', tekst('start.apparaten_tekst'),
      el('div', { className: 'tabel-wrap' }, el('table', {},
        el('thead', {}, el('tr', {}, ...['start.kol_apparaat', 'start.kol_soort', 'start.kol_rol', 'start.kol_accu'].map(k => el('th', { textContent: t(k) })))),
        el('tbody', {}, ...rijen))),
      el('p', { className: 'knoppen' }, opslaan, status),
      keuze ? tekst('start.apparaten_klaar') : el('span'));
  }

  // One driver select with the fields of the chosen driver below it. lees() gives {driver, settings} or null.
  const SLOT_ROL = { meter: 'meter', zon: 'solar', accus: 'battery' };
  let bridgeMelding = '';
  let formBezet = false;   // the bridge form holds something unsaved or a test result
  let homeyRijen = [];     // the rows of the form, to share the address and key of one Homey
  // naam is the label shown; slotNaam the name in the config (zon-1, a battery name; null for the meter), sent with a test
  // voorkeur: the driver that is chosen beforehand when nothing is saved for this slot (the wizard's battery preset)
  function driverRij(slot, drivers, huidig, naam, id, slotNaam, voorkeur) {
    const BT = window.BridgeTools;
    const rol = SLOT_ROL[slot];
    // a driver fits the slot by its role; a generic built-in driver (it has a 'role' field) fits every slot; a custom one only its own role
    const keuzes = Object.entries(drivers).filter(([, d]) => d.rol === rol || (!d.eigen && d.velden.some(f => f.key === 'role')));
    // a saved driver the bridge does not report now (a broken file, say): shown as such, kept on save, never dropped silently
    const weg = BT.ontbrekend(huidig, Object.fromEntries(keuzes));
    const wegSoort = weg && drivers[weg] ? 'bt.past_niet' : 'bt.niet_beschikbaar';   // another role, or not reported
    const kies = huidig ? huidig.driver : voorkeur;
    const select = el('select', { id: id + '-driver', 'aria-label': t('start.bridge_driver', { naam }) },
      el('option', { value: '', textContent: t('start.bridge_geen') }),
      ...(weg ? [el('option', { value: weg, selected: true, textContent: t(wegSoort, { naam: weg }) })] : []),
      ...keuzes.map(([n, d]) => el('option', { value: n, selected: kies === n, textContent: BT.optieTekst(n, d) })));
    const velden = el('div', { className: 'formulier bridge-velden' });
    const gereedschap = el('div');
    let invoer = {}, tools = null;
    velden.addEventListener('input', () => { if (tools) tools.wis(); });
    const teken = () => {
      invoer = {};
      const d = weg && select.value === weg ? null : drivers[select.value];
      velden.replaceChildren(...(d ? d.velden : []).map(f => {
        const bewaard = huidig && huidig.driver === select.value && huidig.settings ? huidig.settings[f.key] : undefined;
        // a masked value ('***') never goes into a number input: the browser would blank it and the save would drop it
        const verborgen = bewaard === '***';
        if (f.kind === 'bool') {                 // a tick: 'ja' is stored, unticked is left out
          const vink = el('input', { id: id + '-' + f.key, type: 'checkbox', checked: bewaard === 'ja' });
          invoer[f.key] = { veld: vink, kind: f.kind };
          const sleutel = 'bt.label.' + select.value + '.' + f.key, tekstje = t(sleutel);
          return el('label', { className: 'vinkje', for: vink.id }, vink, ' ' + (tekstje === sleutel ? f.label : tekstje));
        }
        const soort = f.kind === 'password' || verborgen ? 'password' : (f.kind === 'number' ? 'number' : 'text');
        const veld = el('input', { id: id + '-' + f.key, type: soort, required: Boolean(f.required),
          autocomplete: soort === 'password' ? 'new-password' : 'off', placeholder: f.default != null ? String(f.default) : '' });
        if (soort === 'number') veld.step = 'any';
        if (bewaard != null) veld.value = String(bewaard);
        else if (f.key === 'role') veld.value = rol;
        invoer[f.key] = { veld, kind: f.kind };
        const eigen = 'bt.label.' + select.value + '.' + f.key, label = t(eigen);   // built-in drivers in the user's language
        return el('label', { for: veld.id }, (label === eigen ? f.label : label) + (f.required ? ' *' : ''), veld);
      }));
      if (weg && select.value === weg) velden.replaceChildren(el('p', { className: 'bridge-fout', textContent: t(wegSoort + '_uitleg') }));
      if (d && !d.verified) velden.prepend(el('p', { className: 'kaart-sub bridge-ongetest', textContent: t('start.bridge_ongetest') + ': ' + BT.driverNaam(select.value, d) }));
      const uitleg = 'bt.uitleg.' + select.value;   // what to switch on in the app of this device
      if (d && !d.eigen && t(uitleg) !== uitleg) velden.prepend(el('p', { className: 'tekst', textContent: t(uitleg) }));
      tools = d ? BT.gereedschap({ slot, rol, naam: slotNaam || null, driver: select.value, d, lees: () => lees(),
        hostVeld: () => { const v = invoer[d.vult || 'host']; return v && v.veld.isConnected ? v.veld : null; } }) : null;
      gereedschap.replaceChildren(...(tools ? [tools] : []));
    };
    const lees = () => {
      if (!select.value) return null;
      if (weg && select.value === weg) return { driver: weg, settings: { ...huidig.settings } };   // the server restores '***' or names the driver
      const settings = {};
      for (const [k, { veld, kind }] of Object.entries(invoer)) {
        if (kind === 'bool') { if (veld.checked) settings[k] = 'ja'; continue; }
        const v = veld.value.trim();
        if (v === '') continue;
        settings[k] = kind === 'number' && !isNaN(Number(v)) ? Number(v) : v;
      }
      return { driver: select.value, settings };
    };
    select.addEventListener('change', teken); teken();
    // the same Homey for every device: what is typed once goes to the other Homey rows that are still empty, also to
    // one where Homey is chosen afterwards. A saved value is never replaced.
    const eigen = { veld: sleutel => (invoer[sleutel] ? invoer[sleutel].veld : null), homey: () => select.value.startsWith('homey_') };
    const overnemen = (doel, bron) => {
      if (doel && bron && doel !== bron && bron.value && bron.value !== '***' && (!doel.value || doel.meegenomen)) { doel.value = bron.value; doel.meegenomen = true; }
    };
    velden.addEventListener('input', e => {
      const veld = e.target, sleutel = veld && veld.id ? veld.id.slice(id.length + 1) : '';
      if (!eigen.homey() || !['host', 'api_key'].includes(sleutel)) return;
      veld.meegenomen = false;
      for (const ander of homeyRijen) if (ander !== eigen && ander.homey()) overnemen(ander.veld(sleutel), veld);
    });
    select.addEventListener('change', () => {
      if (!eigen.homey()) return;
      for (const ander of homeyRijen) if (ander !== eigen && ander.homey()) for (const k of ['host', 'api_key']) overnemen(eigen.veld(k), ander.veld(k));
    });
    homeyRijen.push(eigen);
    const kop = el('label', { for: select.id, className: 'bridge-kop', textContent: naam });
    return { el: el('div', { className: 'bridge-rij' }, kop, select, velden, gereedschap), lees };
  }

  // the lines for .env that switch the bridge on (a compose profile), with the token after a click
  function bridgeRegels() {
    const toon = el('button', { type: 'button', className: 'knop bt-knop', textContent: t('start.bridge_toon_token') });
    const uitvoer = el('div');
    const linux = el('input', { type: 'radio', name: 'bridge-net', value: 'linux', checked: true });
    const desktop = el('input', { type: 'radio', name: 'bridge-net', value: 'desktop' });
    let token = null;
    const teken = () => {
      if (token === null) return;
      const poort = window.location && window.location.port ? window.location.port : '8095';
      // on Linux the bridge sits on the network of the host, so it can search for batteries with a broadcast
      const net = linux.checked ? ['BRIDGE_NETWORK=host', 'BRIDGE_URL=http://127.0.0.1:' + poort] : [];
      const regels = ['COMPOSE_PROFILES=bridge', ...net, 'BRIDGE_TOKEN=' + token, 'BRIDGE_LIVE=0'].join('\n');
      const kopieerKnop = el('button', { type: 'button', className: 'knop bt-knop', textContent: t('start.bridge_kopieer') });
      kopieerKnop.addEventListener('click', async () => {
        try { await navigator.clipboard.writeText(regels); kopieerKnop.textContent = t('start.gekopieerd'); }
        catch (e) { kopieerKnop.textContent = t('start.bridge_kopieer_zelf'); }
        setTimeout(() => { kopieerKnop.textContent = t('start.bridge_kopieer'); }, 2500);
      });
      uitvoer.replaceChildren(el('pre', { className: 'bridge-regels', textContent: regels }), el('p', { className: 'knoppen' }, kopieerKnop));
    };
    for (const x of [linux, desktop]) x.addEventListener('change', teken);
    toon.addEventListener('click', async () => {
      toon.disabled = true;
      try { token = (await haal('/api/v1/koppeling')).token || ''; }
      catch (e) {
        toon.disabled = false;
        uitvoer.replaceChildren(el('p', { className: 'bridge-fout', role: 'alert', textContent: t(e.status === 403 ? 'start.bridge_token_403' : 'start.bridge_token_fout') }));
        return;
      }
      toon.hidden = true;
      teken();
    });
    return el('div', {}, tekst('start.bridge_regels'),
      el('fieldset', { className: 'keuzes' }, el('legend', { textContent: t('start.bridge_waar') }),
        el('label', {}, linux, ' ' + t('start.bridge_waar_linux')), el('label', {}, desktop, ' ' + t('start.bridge_waar_desktop'))),
      el('p', { className: 'knoppen' }, toon), uitvoer,
      tekst('start.bridge_start'), el('pre', { className: 'bridge-regels', textContent: 'docker compose up -d' }),
      el('p', { className: 'kaart-sub', textContent: t('start.bridge_url_noot') }));
  }

  // opties: nr, voorkeur {meter, accu} (drivers chosen beforehand) and zonderRegels (the wizard shows those itself)
  async function bridgeStap(mag, opties = {}) {
    const nr = opties.nr === undefined ? 6 : opties.nr, voorkeur = opties.voorkeur || {};
    if (!mag) return stap(nr, null, 'start.bridge_kop', tekst('start.script_na_wachtwoord'));
    let d;
    try { d = await haal('/api/bridge'); }
    catch (e) { return stap(nr, null, 'start.bridge_kop', tekst('start.bridge_niet_beschikbaar')); }   // never takes the tab down
    const cfg = d.config || {};
    homeyRijen = [];
    const meter = driverRij('meter', d.drivers, cfg.meter, t('start.bridge_meter'), 'br-meter', null, voorkeur.meter);
    const accus = d.accus.map((naam, i) => {
      const huidig = (cfg.accus || []).find(a => a.naam === naam);
      return { naam, rij: driverRij('accus', d.drivers, huidig, naam, 'br-accu-' + i, naam, voorkeur.accu) };
    });
    const zonLijst = el('div', { className: 'bridge-zon' });
    const zonRijen = [];
    let zonTeller = 0;   // for unique element ids only
    const vrijeNaam = () => {   // the lowest zon-<n> not in use, so remove-then-add never gives a name twice
      const bezet = new Set(zonRijen.map(z => z.naam));
      let n = 1;
      while (bezet.has('zon-' + n)) n += 1;
      return 'zon-' + n;
    };
    const voegZonToe = huidig => {
      const naam = huidig ? huidig.naam : vrijeNaam();
      zonTeller += 1;
      const rij = driverRij('zon', d.drivers, huidig, t('start.bridge_zon_naam', { nr: naam.replace(/^zon-/, '') }), 'br-zon-' + zonTeller, naam);
      const weg = el('button', { type: 'button', className: 'knop', textContent: t('start.bridge_zon_weg') });
      const wrap = el('div', {}, rij.el, weg);
      const item = { rij, wrap, naam };
      weg.addEventListener('click', () => { zonRijen.splice(zonRijen.indexOf(item), 1); wrap.remove(); });
      zonRijen.push(item); zonLijst.append(wrap);
    };
    (cfg.zon || []).forEach(voegZonToe);
    const plus = el('button', { type: 'button', className: 'knop', textContent: t('start.bridge_zon_plus') });
    plus.addEventListener('click', () => voegZonToe(null));

    const melding = el('p', { className: 'kaart-sub', role: 'status', textContent: bridgeMelding });
    bridgeMelding = '';
    const fout = el('p', { className: 'bridge-fout', role: 'alert' });
    const opslaan = el('button', { type: 'button', className: 'knop knop-hoofd', textContent: t('start.bridge_opslaan') });
    opslaan.addEventListener('click', async () => {
      fout.textContent = '';
      const body = {
        meter: meter.lees(),
        zon: zonRijen.map(z => { const v = z.rij.lees(); return v && { naam: z.naam, ...v }; }).filter(Boolean).map((z, i) => ({ ...z, naam: z.naam || 'zon-' + (i + 1) })),
        accus: accus.map(a => { const v = a.rij.lees(); return v && { naam: a.naam, ...v }; }).filter(Boolean),
      };
      let r, antwoord;
      try { r = await post('/api/v1/bridge', body); antwoord = await r.json().catch(() => ({})); }
      catch (e) { fout.textContent = String(e.message || e); return; }
      if (!r.ok) {
        // a saved password is not kept for a changed device: say so in the dashboard's language
        fout.textContent = window.BridgeTools.wachtwoordOpnieuw(antwoord.fout) ? t('start.bridge_wachtwoord_opnieuw') : (antwoord.fout || ('HTTP ' + r.status));
        return;
      }
      bridgeMelding = t('start.bridge_opgeslagen');
      laad();
    });

    const ingesteld = Boolean(d.config && (d.config.meter || (d.config.zon || []).length || (d.config.accus || []).length));
    const regels = el('div');
    if (ingesteld && !opties.zonderRegels) regels.append(bridgeRegels(), tekst('start.bridge_proef'));
    const kaart = stap(nr, ingesteld || null, 'start.bridge_kop',
      tekst('start.bridge_tekst'),
      meter.el,
      el('h3', { className: 'bridge-h', textContent: t('start.bridge_zon') }), zonLijst, el('p', { className: 'knoppen' }, plus),
      el('h3', { className: 'bridge-h', textContent: t('start.bridge_accus') }),
      ...(accus.length ? accus.map(a => a.rij.el) : [tekst('start.bridge_accu_geen')]),
      el('p', { className: 'knoppen' }, opslaan), fout, melding, regels,
      window.BridgeTools.paneel(d) || el('span'));
    // typed into, or a test or search started: the auto-refresh of app.js leaves the tab alone until the next laad()
    for (const soort of ['input', 'change', 'click']) kaart.addEventListener(soort, e => { if (soort !== 'click' || e.target.closest('button')) formBezet = true; });
    return kaart;
  }

  async function profielStap(klaar, mag) {
    const d = await haal('/api/instellingen');
    const status = el('span', { className: 'kaart-sub' });
    const voorbeeld = el('select', { disabled: !mag, 'aria-label': t('start.voorbeeld_aria') }, ...d.voorbeelden.map(x => el('option', { value: x.id, textContent: x.naam })));
    const beschrijving = el('p', { className: 'kaart-sub' });
    const toonBeschrijving = () => { const x = d.voorbeelden.find(y => y.id === voorbeeld.value); beschrijving.textContent = x ? x.beschrijving : ''; };
    voorbeeld.addEventListener('change', toonBeschrijving); toonBeschrijving();
    const laadKnop = el('button', { type: 'button', className: 'knop knop-hoofd', textContent: t('start.voorbeeld_laad'), disabled: !mag });
    laadKnop.addEventListener('click', async () => {
      if (!confirm(t('inst.bevestig_voorbeeld'))) return;
      const r = await post('/api/instellingen', { voorbeeld: voorbeeld.value });
      if (r.ok) laad(); else status.textContent = ((await r.json().catch(() => ({}))).fout) || ('HTTP ' + r.status);
    });
    const huidig = (d.profiel.batteries || []).slice().sort((a, b) => a.name.localeCompare(b.name));
    const max = d.velden.max_accus;
    const aantal = el('select', { disabled: !mag, 'aria-label': t('start.aantal_aria') },
      ...Array.from({ length: max }, (_, i) => el('option', { value: String(i + 1), textContent: String(i + 1), selected: i + 1 === huidig.length })));
    const aantalKnop = el('button', { type: 'button', className: 'knop', textContent: t('start.aantal_zet'), disabled: !mag });
    aantalKnop.addEventListener('click', async () => {
      const n = Number(aantal.value), lijst = huidig.slice(0, n);
      for (let k = 1; lijst.length < n; k++) {
        const naam = 'accu-' + k;
        if (!lijst.some(b => b.name === naam)) lijst.push({ name: naam, min_pct: 12, capacity_kwh: 5.12, max_w: 2500, controlled: true });
      }
      const r = await post('/api/instellingen', { profiel: { batteries: lijst }, bevestigd: true });
      if (r.ok) laad(); else status.textContent = ((await r.json().catch(() => ({}))).fout) || ('HTTP ' + r.status);
    });
    return stap(2, klaar, 'start.profiel_kop', tekst('start.profiel_tekst'),
      mag ? el('span') : tekst('start.script_na_wachtwoord'),
      el('p', { className: 'knoppen' }, el('label', {}, t('start.voorbeeld_label') + ' ', voorbeeld), laadKnop),
      beschrijving,
      el('p', { className: 'knoppen' }, el('label', {}, t('start.aantal_label') + ' ', aantal), aantalKnop, status),
      el('p', { className: 'knoppen' }, el('a', { className: 'knop', href: '#instellingen', textContent: t('start.naar_instellingen') })));
  }

  // the script to paste into Homey; koppeling is null without a password
  function scriptStap(koppeling, gezien, nr = 3) {
    const inhoud = [];
    if (!koppeling) inhoud.push(tekst('start.script_na_wachtwoord'));
    else {
      const kopieerKnop = el('button', { type: 'button', className: 'knop', textContent: t('start.kopieer') });
      kopieerKnop.addEventListener('click', async () => {
        try { const r = await fetch('/api/v1/script', { cache: 'no-store' }); await kopieer(await r.text(), kopieerKnop); }
        catch (e) { kopieerKnop.textContent = t('start.kopieer_mislukt'); }
      });
      inhoud.push(
        el('ol', { className: 'start-lijst' },
          ...['start.script_1', 'start.script_2', 'start.script_3', 'start.script_4'].map(k => el('li', { textContent: t(k) }))),
        el('p', { className: 'knoppen' }, kopieerKnop,
          el('a', { className: 'knop', href: '/api/v1/script', download: 'Accu-Uitvoerder.js', textContent: t('start.download') })),
        el('p', { className: 'kaart-sub', textContent: t('start.adres', { url: koppeling.url || t('start.adres_onbekend') }) }),
        tekst(gezien ? 'start.script_gezien' : 'start.script_niet_gezien'));
    }
    return stap(nr, gezien, 'start.script_kop', ...inhoud);
  }

  let wizard = null;   // the state from /api/wizard while the wizard is on screen
  async function laad() {
    formBezet = false;
    let w = null;
    try { w = await haal('/api/wizard'); } catch (e) { /* an older server or no answer: the cards below still work */ }
    if (w && w.tonen && window.Wizard) {
      wizard = w;
      $('start-sub').textContent = '';
      await window.Wizard.toon($('start-stappen'), w);
      return;
    }
    wizard = null;
    const [sturing, status] = await Promise.all([haal('/api/sturing'), haal('/api/status')]);
    const staat = id => (status.controles.find(c => c.id === id) || {}).staat;
    const kaarten = [];
    if (w && window.Wizard) kaarten.push(window.Wizard.uitnodiging(w));

    // 1. password: without it the dashboard cannot change anything and cannot hand out the script
    kaarten.push(stap(1, sturing.kan_wijzigen, 'start.wachtwoord_kop', sturing.kan_wijzigen ? tekst('start.wachtwoord_ok') : tekst('start.wachtwoord_nodig')));

    // 2. the profile: an example and the number of batteries, right here; everything else in the settings tab
    kaarten.push(await profielStap(staat('profiel') === 'ok', sturing.kan_wijzigen));

    // 3. the script
    let koppeling = null;
    if (sturing.kan_wijzigen) { try { koppeling = await haal('/api/v1/koppeling'); } catch (e) { koppeling = null; } }
    const gezien = staat('script') === 'ok';
    kaarten.push(scriptStap(koppeling, gezien));
    kaarten.push(await apparatenStap(Boolean(koppeling)));

    // 4. trial or live
    const live = sturing.sturen !== false;
    const kiesLive = el('button', { type: 'button', className: 'knop' + (live ? ' knop-hoofd' : ''), textContent: t('start.zet_live'), disabled: live || !sturing.kan_wijzigen });
    const kiesProef = el('button', { type: 'button', className: 'knop' + (live ? '' : ' knop-hoofd'), textContent: t('start.zet_proef'), disabled: !live || !sturing.kan_wijzigen });
    const zet = async waarde => { const r = await post('/api/sturing', { sturen: waarde }); if (r.ok) laad(); };
    kiesLive.addEventListener('click', () => zet(true));
    kiesProef.addEventListener('click', () => zet(false));
    kaarten.push(stap(5, live && gezien, 'start.sturen_kop', tekst('start.sturen_tekst'),
      tekst(live ? 'start.sturen_live' : 'start.sturen_proef'),
      el('p', { className: 'knoppen' }, kiesProef, kiesLive),
      el('p', { className: 'kaart-sub', textContent: t('start.sturen_noot') })));

    kaarten.push(await bridgeStap(sturing.kan_wijzigen));

    $('start-stappen').replaceChildren(...kaarten);
    $('start-sub').textContent = t('start.sub');
  }
  // the auto-refresh of app.js: never the settings form, and Start only while its bridge form is untouched
  // The wizard refreshes itself where it waits for something.
  const magVerversen = tab => tab !== 'instellingen' && !(tab === 'start' && (formBezet || wizard));
  window.Start = { laad, bezet: () => formBezet, magVerversen, el, haal, post, tekst,
    kaarten: { stap, scriptStap, apparatenStap, bridgeStap, bridgeRegels } };
})();
