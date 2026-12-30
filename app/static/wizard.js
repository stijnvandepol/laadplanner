/* The installation wizard on the Start tab: one question per screen, from an empty container to a link that reports in,
   always ending in trial. Shown by start.js on a fresh installation and by the button on the Start tab.
   The answers about batteries, house and contract stay in this page until the end of "contract"; then they are saved
   in one go, so a wizard that is left halfway changes nothing. The step itself is kept by the server (/api/wizard). */
(function () {
  'use strict';
  const { t, locale } = window.I18N;
  const S = window.Start;
  const { el, haal, post, tekst } = S;
  const STAPPEN = ['welkom', 'koppeling', 'accus', 'huis', 'contract', 'verbinden', 'controle'];
  const PEIL_MS = 5000;               // how often a screen that waits for the link looks again
  const GEEN_ZON_KWP = 0.01;          // 0 means "unknown, learn it"; a house without panels must not be planned with sun
  const RICHTINGEN = [[-90, 'oost'], [-45, 'zuidoost'], [0, 'zuid'], [45, 'zuidwest'], [90, 'west'], [180, 'noord']];
  const ZEKERINGEN = [16, 20, 25, 35, 40, 50, 63, 80];

  let doel = null, w = null, inst = null, a = null, opgeslagen = false, timer = null, ronde = 0;

  // ---------- pure helpers (tested under node) ----------
  // the links hold a reserve above 12% only: below that they count on the battery, which only a Marstek does
  const MIN_RESERVE_ZONDER_BEWAKING = 13;
  const getal = v => { const n = Number(String(v).trim().replace(',', '.')); return String(v).trim() === '' || !isFinite(n) ? null : n; };
  const preset = (lijst, id) => (lijst || []).find(x => x.id === id) || null;
  // the power to start with: a normal socket, unless the battery only goes on its own circuit
  const beginVermogen = p => p.vermogens.stopcontact || p.vermogens.groep;
  const nieuweAccu = (naam, p) => ({ name: naam, min_pct: p ? p.min_pct : 15, capacity_kwh: p ? p.capacity_kwh : 5, max_w: p ? beginVermogen(p) : 800, phase: 0, controlled: true });
  // the capacities one battery of this kind can have: with 1 to max_modules parts
  const capaciteiten = p => Array.from({ length: p.max_modules || 1 }, (_, i) => Math.round((p.capacity_kwh + (p.extension_kwh || p.capacity_kwh) * i) * 100) / 100);
  // plug-in batteries: each one adds its own power as well as its capacity
  const vermogensVan = (p, b) => {
    const n = p.vermogen_per_module ? capaciteiten(p).indexOf(b.capacity_kwh) + 1 || 1 : 1;
    return Object.fromEntries(Object.entries(p.vermogens).map(([k, v]) => [k, v * n]));
  };
  // the list made as long as asked: existing batteries stay, new ones get the first free accu-<n>
  function metAantal(accus, n, p) {
    const uit = accus.slice(0, n);
    for (let k = 1; uit.length < n; k++) if (!uit.some(b => b.name === 'accu-' + k)) uit.push(nieuweAccu('accu-' + k, p));
    return uit;
  }
  // the answers to start with: the saved profile, or on a fresh installation one battery of the first preset
  function beginAntwoorden(wiz, d) {
    const pr = d.profiel || {};
    const past = q => (pr.batteries || []).length > 0 && pr.batteries.every(b => capaciteiten(q).includes(b.capacity_kwh));
    // a stored profile only counts as a known battery when every capacity fits it
    const p = (wiz.bevestigd ? // a kind with modules fits many capacities: only when it was chosen before
      [preset(wiz.accus, wiz.accu), ...(wiz.accus || []).filter(q => !q.max_modules && q.bridge_driver === 'marstek_udp')].find(q => q && past(q)) : (wiz.accus || [])[0]) || null;
    const accus = wiz.bevestigd ? (pr.batteries || []).slice().sort((x, y) => x.name.localeCompare(y.name)).map(b => ({ ...b })) : metAantal([], 1, p);
    const bron = pr.price_source;
    return {
      model: p ? p.id : 'anders', modelGekozen: !wiz.bevestigd, accus,
      zekering: pr.main_fuse_a, zon: !(pr.pv_kwp > 0 && pr.pv_kwp <= GEEN_ZON_KWP), kwp: pr.pv_kwp > GEEN_ZON_KWP ? pr.pv_kwp : '',
      richting: wiz.bevestigd ? pr.roof_azimuth : 0, helling: pr.roof_tilt,
      contract: bron === 'vast' ? 'vast' : bron === 'frank' ? 'frank' : 'dynamisch',
      opslag: pr.price_markup, belasting: pr.price_energy_tax, vast: pr.fixed_price, vastNacht: pr.fixed_price_night || '', terug: pr.fixed_feed_in,
    };
  }
  // another kind of battery was chosen: its figures for all of them (a normal socket until the user says otherwise)
  function metModel(accus, p) {
    if (!p) return accus;
    return accus.slice(0, p.vermogen_per_module ? 1 : accus.length).map(b => ({ ...b, capacity_kwh: p.capacity_kwh, min_pct: Math.max(b.min_pct || 0, p.min_pct), max_w: Object.values(p.vermogens).includes(b.max_w) ? b.max_w : beginVermogen(p) }));
  }
  // the answers as a profile for POST /api/instellingen
  function profielVan(x, presets, bronnen) {
    const p = preset(presets, x.model);
    const uit = {
      batteries: x.accus.map(b => ({ ...b })),
      main_fuse_a: x.zekering,
      pv_kwp: x.zon ? (getal(x.kwp) || 0) : GEEN_ZON_KWP,
      price_source: bronnen[x.contract],
    };
    // what the battery guards by itself; unknown for another make: 0, so the planner keeps every reserve itself
    // A profile that was there already keeps its own value.
    if (x.modelGekozen) uit.hardware_min_pct = p ? p.hardware_min_pct : 0;
    if (x.zon) Object.assign(uit, { roof_azimuth: x.richting, roof_tilt: x.helling });
    if (x.contract === 'dynamisch') Object.assign(uit, { price_markup: x.opslag, price_energy_tax: x.belasting });
    if (x.contract === 'vast') Object.assign(uit, { fixed_price: x.vast, fixed_feed_in: x.terug, fixed_price_night: getal(x.vastNacht) || 0 });
    return uit;
  }
  // one price all day gives nothing to shift: then only the sun counts
  const strategieVan = x => (x.contract === 'vast' && !(getal(x.vastNacht) > 0) ? 'eigen_verbruik_zon' : 'maximale_besparing');
  // the lines of the last screen: [text key, state, variables]
  function controleRegels(controles, route) {
    const uit = [];
    for (const c of controles || []) {
      if (c.id === 'script') {
        const goed = c.staat === 'ok' && (c.link === 'bridge') === (route === 'bridge');   // the chosen link, not the old one
        uit.push(['wiz.c.link_' + route + (goed ? '' : '_nee'), goed ? 'ok' : 'wacht']);
      }
      else if (c.id === 'meter') uit.push(['wiz.c.meter' + (c.staat === 'ok' ? '' : '_nee'), c.staat === 'ok' ? 'ok' : 'wacht']);
      else if (c.id === 'accu') uit.push(['wiz.c.accu' + (c.staat === 'ok' ? '' : '_nee'), c.staat === 'ok' ? 'ok' : 'wacht', { naam: c.naam, soc: c.soc == null ? '' : Math.round(c.soc) }]);
      else if (c.id === 'bron' && c.staat === 'fout') uit.push(['wiz.c.bron_nee', 'fout', { naam: c.naam }]);
    }
    return uit;
  }

  // ---------- building blocks ----------
  const veldje = (label, invoer, uitleg) => el('label', { className: 'wiz-veld' }, el('span', { textContent: label }), invoer, ...(uitleg ? [el('small', { textContent: uitleg })] : []));
  const invoerGetal = (waarde, min, max, stap, zet) => {
    const i = el('input', { type: 'number', min: String(min), max: String(max), step: String(stap), inputMode: 'decimal', value: waarde == null ? '' : String(waarde) });
    i.addEventListener('input', () => zet(getal(i.value)));
    return i;
  };
  const kies = (opties, waarde, zet) => {
    const s = el('select', {}, ...opties.map(([v, tekstje]) => el('option', { value: String(v), textContent: tekstje, selected: String(v) === String(waarde) })));
    s.addEventListener('change', () => zet(s.value));
    return s;
  };
  // big choices as radio buttons: [value, title, explanation]
  function keuzes(naam, legenda, opties, waarde, zet) {
    return el('fieldset', { className: 'wiz-keuzes' }, el('legend', { textContent: legenda }), ...opties.map(([v, kop, uitleg]) => {
      const r = el('input', { type: 'radio', name: naam, value: v, checked: v === waarde });
      r.addEventListener('change', () => { if (r.checked) zet(v); });
      return el('label', { className: 'wiz-keuze' }, r, el('span', {}, el('strong', { textContent: kop }), el('small', { textContent: uitleg })));
    }));
  }
  const fout = el('p', { className: 'bridge-fout', role: 'alert' });
  const antwoordFout = async r => ((await r.json().catch(() => ({}))).fout) || ('HTTP ' + r.status);

  // An installation that may command batteries right now: say so, with the way back to trial. Nothing on trial.
  function echtMelding() {
    if (w.proef) return [];
    const knop = el('button', { type: 'button', className: 'knop bt-knop', textContent: t('start.zet_proef') });
    const kaart = el('section', { className: 'kaart', role: 'note' }, el('strong', { textContent: t('wiz.echt') }), el('p', { className: 'knoppen' }, knop));
    knop.addEventListener('click', async () => {
      const r = await post('/api/sturing', { sturen: false });
      if (!r.ok) { fout.textContent = await antwoordFout(r); return; }
      w.proef = true;
      kaart.replaceChildren(el('strong', { textContent: t('wiz.nu_proef') }));
    });
    return [kaart];
  }

  // ---------- screens: each gives its content, and optionally volgende() -> true to go on or a text that says why not ----------
  const SCHERMEN = {
    welkom: () => ({
      inhoud: [tekst('wiz.welkom_1'), tekst('wiz.welkom_2'), ...(w.proef || !w.kan_wijzigen ? [tekst('wiz.welkom_3')] : echtMelding()),
        ...(w.kan_wijzigen ? [] : [el('p', { className: 'bridge-fout', textContent: t('start.wachtwoord_nodig') })])],
      kan: w.kan_wijzigen,
    }),
    koppeling: () => {
      let route = w.route;
      return {
        inhoud: [keuzes('wiz-route', t('wiz.route_vraag'), [
          ['homey', t('wiz.route_homey'), t('wiz.route_homey_uitleg')],
          ['bridge', t('wiz.route_bridge'), t('wiz.route_bridge_uitleg')]], route, v => { route = v; }), tekst('wiz.route_noot')],
        volgende: async () => (route ? bewaar({ route }) : t('wiz.kies_route')),
      };
    },
    accus: () => {
      const lijst = el('div');
      let aantal = null;
      const teken = () => {
        const p = preset(w.accus, a.model);
        // plug-in batteries steered as one group are one battery here
        if (aantal) { aantal.disabled = Boolean(p && p.vermogen_per_module); if (aantal.disabled) aantal.value = '1'; }
        lijst.replaceChildren(...a.accus.map(b => {
          const velden = [veldje(t('wiz.reserve'), invoerGetal(b.min_pct, 0, 90, 1, v => { b.min_pct = v; }),
            !p ? t('wiz.reserve_uitleg_anders') : p.hardware_min_pct < 12 ? t('wiz.reserve_uitleg_minstens', { pct: MIN_RESERVE_ZONDER_BEWAKING }) : t('wiz.reserve_uitleg', { pct: p.hardware_min_pct }))];
          if (p) {
            const vermogens = vermogensVan(p, b);
            const bekend = Object.values(vermogens).includes(b.max_w);
            const opties = ['groep', 'stopcontact'].filter(k => vermogens[k]).map(k => [vermogens[k], t('wiz.' + k, { w: vermogens[k] })]);
            if (!bekend) opties.push([b.max_w, t('wiz.eigen_vermogen', { w: b.max_w })]);
            velden.unshift(veldje(t('wiz.aansluiting'), kies(opties, b.max_w, v => { b.max_w = Number(v); }), t('wiz.aansluiting_uitleg')));
            if (p.max_modules) velden.unshift(veldje(t('wiz.modules'), kies(capaciteiten(p).map((kwh, i) => [kwh, t('wiz.modules_keuze', { n: i + 1, kwh: kwh.toLocaleString(locale) })]), b.capacity_kwh, v => {
              b.capacity_kwh = Number(v);
              if (p.vermogen_per_module) { b.max_w = vermogensVan(p, b).stopcontact; teken(); }
            })));
          } else {
            velden.unshift(veldje(t('wiz.capaciteit'), invoerGetal(b.capacity_kwh, 0.5, 100, 0.01, v => { b.capacity_kwh = v; })),
              veldje(t('wiz.vermogen'), invoerGetal(b.max_w, 100, 25000, 50, v => { b.max_w = v; })));
          }
          velden.push(veldje(t('wiz.fase'), kies([[0, t('wiz.fase_onbekend')], [1, 'L1'], [2, 'L2'], [3, 'L3']], b.phase || 0, v => { b.phase = Number(v); }), t('wiz.fase_uitleg')));
          return el('fieldset', { className: 'wiz-accu' }, el('legend', { textContent: b.name }), ...velden);
        }), ...(p && p.let_op ? [tekst('wiz.let_op.' + p.let_op)] : []),
          ...(p && w.route === 'homey' && p.bridge_driver !== 'marstek_udp' ? [tekst('wiz.homey_andere_accu')] : []));
      };
      const model = keuzes('wiz-model', t('wiz.model_vraag'), [
        ...(w.accus || []).map(p => [p.id, p.naam, t(p.max_modules ? 'wiz.model_modules' : 'wiz.model_bekend', { kwh: p.capacity_kwh.toLocaleString(locale) })
          + (p.getest ? '' : ' ' + t('wiz.niet_getest'))]),
        ['anders', t('wiz.model_anders'), t('wiz.model_anders_uitleg')]], a.model, v => { a.model = v; a.modelGekozen = true; a.accus = metModel(a.accus, preset(w.accus, v)); teken(); });
      aantal = kies(Array.from({ length: inst.velden.max_accus }, (_, i) => [i + 1, String(i + 1)]), a.accus.length,
        v => { a.accus = metAantal(a.accus, Number(v), preset(w.accus, a.model)); teken(); });
      teken();
      return {
        inhoud: [model, veldje(t('wiz.aantal'), aantal), lijst],
        volgende: async () => {
          const leeg = a.accus.find(b => [b.min_pct, b.max_w, b.capacity_kwh].some(v => v == null));
          if (leeg) return t('wiz.vul_alles', { naam: leeg.name });
          const p = preset(w.accus, a.model);
          const laag = p && p.hardware_min_pct < 12 && a.accus.find(b => b.min_pct < MIN_RESERVE_ZONDER_BEWAKING);
          return laag ? t('wiz.reserve_te_laag', { naam: laag.name, pct: MIN_RESERVE_ZONDER_BEWAKING }) : bewaar({ accu: a.model === 'anders' ? null : a.model });
        },
      };
    },
    huis: () => {
      const zonVelden = el('div', { className: 'wiz-rij' },
        veldje(t('wiz.kwp'), invoerGetal(a.kwp, 0, 100, 0.01, v => { a.kwp = v == null ? '' : v; }), t('wiz.kwp_uitleg')),
        veldje(t('wiz.richting'), kies([...RICHTINGEN.map(([v, k]) => [v, t('wiz.richting.' + k)]), ...(RICHTINGEN.some(([v]) => v === a.richting) ? [] : [[a.richting, a.richting + '°']])], a.richting, v => { a.richting = Number(v); })),
        veldje(t('wiz.helling'), invoerGetal(a.helling, 0, 90, 1, v => { a.helling = v; }), t('wiz.helling_uitleg')));
      zonVelden.hidden = !a.zon;
      return {
        inhoud: [
          veldje(t('wiz.zekering'), kies([...ZEKERINGEN, ...(ZEKERINGEN.includes(a.zekering) ? [] : [a.zekering])].map(v => [v, v + ' A']), a.zekering, v => { a.zekering = Number(v); }), t('wiz.zekering_uitleg')),
          keuzes('wiz-zon', t('wiz.zon_vraag'), [['ja', t('wiz.zon_ja'), t('wiz.zon_ja_uitleg')], ['nee', t('wiz.zon_nee'), t('wiz.zon_nee_uitleg')]],
            a.zon ? 'ja' : 'nee', v => { a.zon = v === 'ja'; zonVelden.hidden = !a.zon; }),
          zonVelden],
        volgende: async () => (a.zon && a.helling == null ? t('wiz.vul_helling') : true),
      };
    },
    contract: () => {
      const extra = el('div', { className: 'wiz-rij' });
      const lev = (inst.leveranciers && inst.leveranciers.leveranciers) || [];
      const teken = () => {
        if (a.contract === 'frank') { extra.replaceChildren(); return; }
        if (a.contract === 'vast') {
          extra.replaceChildren(veldje(t('wiz.vast'), invoerGetal(a.vast, 0.01, 1, 0.0001, v => { a.vast = v; }), t('wiz.vast_uitleg')),
            veldje(t('wiz.vast_nacht'), invoerGetal(a.vastNacht, 0, 1, 0.0001, v => { a.vastNacht = v == null ? '' : v; }), t('wiz.vast_nacht_uitleg')),
            veldje(t('wiz.terug'), invoerGetal(a.terug, 0, 1, 0.0001, v => { a.terug = v; }), t('wiz.terug_uitleg')));
          return;
        }
        const opslag = invoerGetal(a.opslag, 0, 0.2, 0.0001, v => { a.opslag = v; });
        const huidig = lev.find(x => x.markup === a.opslag);
        const leverancier = kies([['', t('wiz.leverancier_anders')], ...lev.map(x => [x.id, x.naam])], huidig ? huidig.id : '', v => {
          const x = lev.find(y => y.id === v);
          if (x) { a.opslag = x.markup; opslag.value = String(x.markup); }
        });
        extra.replaceChildren(veldje(t('wiz.leverancier'), leverancier), veldje(t('wiz.opslag'), opslag, t('wiz.opslag_uitleg')),
          veldje(t('wiz.belasting'), invoerGetal(a.belasting, 0, 0.3, 0.0001, v => { a.belasting = v; }), t('wiz.belasting_uitleg')));
      };
      teken();
      return {
        inhoud: [keuzes('wiz-contract', t('wiz.contract_vraag'), [
          ['frank', 'Frank Energie', t('wiz.contract_frank')], ['dynamisch', t('wiz.contract_dynamisch'), t('wiz.contract_dynamisch_uitleg')],
          ['vast', t('wiz.contract_vast'), t('wiz.contract_vast_uitleg')]], a.contract, v => { a.contract = v; teken(); }), extra],
        knop: 'wiz.opslaan',
        volgende: async () => {
          const nodig = { vast: [a.vast, a.terug], dynamisch: [a.opslag, a.belasting] }[a.contract] || [];
          if (nodig.some(v => v == null)) return t('wiz.vul_bedragen');
          const bronnen = { frank: 'frank', vast: 'vast', dynamisch: Object.keys(inst.velden.keuzes.price_source.opties).find(k => k !== 'frank' && k !== 'vast') };
          const r = await post('/api/instellingen', { profiel: profielVan(a, w.accus, bronnen) });
          if (!r.ok) return antwoordFout(r);
          // the strategy only follows the contract when that is new; a choice made earlier stays
          if (!w.bevestigd || inst.profiel.price_source !== bronnen[a.contract]) {
            const s = await post('/api/sturing', { strategie: strategieVan(a) });
            if (!s.ok) return antwoordFout(s);
          }
          opgeslagen = true;           // the next visit of these screens starts from the stored profile
          return true;
        },
      };
    },
    verbinden: async () => (w.route === 'bridge' ? verbindBridge() : verbindHomey()),
    controle: () => {
      const lijst = el('ul', { className: 'wiz-controle', role: 'status' });
      const peil = async () => {
        const regels = controleRegels((await haal('/api/status')).controles, w.route || 'homey');
        lijst.replaceChildren(...regels.map(([k, staat, vars]) => el('li', { className: 'wiz-' + staat }, el('span', { className: 'wiz-teken', 'aria-hidden': 'true', textContent: { ok: '✓', wacht: '…', fout: '!' }[staat] }), t(k, vars))));
      };
      return {
        inhoud: [tekst('wiz.controle_1'), lijst, ...echtMelding(), el('h3', { className: 'bridge-h', textContent: t('wiz.live_kop') }),
          el('ol', { className: 'start-lijst' }, ...[1, 2, 3].map(i => el('li', { textContent: t('wiz.live.' + (w.route || 'homey') + '_' + i) }))), ...(w.proef ? [tekst('wiz.live_noot')] : [])],
        peil, knop: 'wiz.klaar',
        volgende: async () => { const r = await bewaar({ klaar: true }); if (r === true) location.hash = 'overzicht'; return r; },
      };
    },
  };

  async function verbindHomey() {
    const [status, koppeling] = await Promise.all([haal('/api/status'), haal('/api/v1/koppeling').catch(() => null)]);
    const gezien = (status.controles.find(c => c.id === 'script') || {}).staat === 'ok';
    const aantal = async () => ((await haal('/api/v1/ontdek')).apparaten || []).length;
    const voor = koppeling ? await aantal() : 0;
    return {
      inhoud: [tekst('wiz.homey_intro'), S.kaarten.scriptStap(koppeling, gezien, null), await S.kaarten.apparatenStap(Boolean(koppeling), null)],
      // the device list appears as soon as the script has reported it
      peil: async () => { if (!voor && koppeling && await aantal()) await teken(); },
      volgende: async () => true,
    };
  }

  async function verbindBridge() {
    const gezien = d => d.bridge_gezien && Date.now() - Date.parse(d.bridge_gezien) < 180000;
    const d = await haal('/api/bridge');
    const p = preset(w.accus, w.accu);
    if (!gezien(d)) {
      return {
        inhoud: [tekst('wiz.bridge_intro'), el('section', { className: 'kaart' }, el('h2', { textContent: t('wiz.bridge_aan') }), S.kaarten.bridgeRegels()),
          el('p', { className: 'wiz-wacht', role: 'status', textContent: t('wiz.bridge_wacht') })],
        peil: async () => { if (gezien(await haal('/api/bridge'))) await teken(); },
        volgende: async () => true,
      };
    }
    let gewaarschuwd = false;      // who wants to go on without devices can, after one warning
    return {
      inhoud: [el('p', { className: 'wiz-ok', role: 'status', textContent: t('wiz.bridge_gezien') }), ...(p && p.bridge_driver === 'marstek_udp' ? [tekst('wiz.bridge_marstek')] : []), tekst('wiz.bridge_apparaten'),
        await S.kaarten.bridgeStap(true, { nr: null, zonderRegels: true, // a Marstek usually comes with its own CT003 meter
          voorkeur: { meter: p && p.bridge_driver === 'marstek_udp' ? 'marstek_ct' : 'homewizard_p1', accu: p ? p.bridge_driver : null } })],
      volgende: async () => {
        const c = (await haal('/api/bridge')).config;
        if ((c && c.accus && c.accus.length) || gewaarschuwd) return true;
        gewaarschuwd = true;
        return t('wiz.bridge_eerst_opslaan');
      },
    };
  }

  // ---------- the frame ----------
  async function bewaar(wijziging) {
    const r = await post('/api/wizard', wijziging);
    if (!r.ok) return antwoordFout(r);
    w = await r.json();
    return true;
  }
  const stop = () => { clearTimeout(timer); timer = null; };
  const zichtbaar = () => doel && doel.isConnected && !doel.closest('[hidden]');

  async function ga(stap, viaTerug) {
    const r = await bewaar({ stap });
    if (r !== true) { fout.textContent = r; return; }
    await teken(viaTerug);
    const kop = doel.querySelector ? doel.querySelector('h2') : null;
    if (kop) { kop.focus(); if (window.scrollTo) window.scrollTo(0, 0); }
  }

  // viaTerug: the user came here with the button Back, so starting from the stored profile is what they expect
  async function teken(viaTerug) {
    stop();
    const mijn = ++ronde;
    fout.textContent = '';
    let stap = STAPPEN.includes(w.stap) ? w.stap : STAPPEN[0];
    if (!w.kan_wijzigen) stap = STAPPEN[0];
    // The answers live in this page. After a reload they are gone: start again at the first of these screens, or the
    // ones already given would be replaced by defaults without a word.
    if (opgeslagen && ['accus', 'huis', 'contract'].includes(stap)) { a = null; inst = null; opgeslagen = false; }
    if (!a && !viaTerug && ['huis', 'contract'].includes(stap)) stap = 'accus';
    const i = STAPPEN.indexOf(stap);
    if (!inst && i >= 2 && i <= 4) inst = await haal('/api/instellingen');
    if (!a && inst) a = beginAntwoorden(w, inst);
    const scherm = await SCHERMEN[stap]();
    if (mijn !== ronde) return;                     // another draw started meanwhile
    const terug = el('button', { type: 'button', className: 'knop bt-knop', textContent: t('wiz.terug_knop'), hidden: i === 0 });
    terug.addEventListener('click', () => ga(STAPPEN[i - 1], true));
    const verder = el('button', { type: 'button', className: 'knop knop-hoofd bt-knop', textContent: t(scherm.knop || (i === 0 ? 'wiz.beginnen' : 'wiz.verder')), disabled: scherm.kan === false });
    verder.addEventListener('click', async () => {
      if (verder.disabled) return;
      verder.disabled = true;
      fout.textContent = '';
      try {
        const r = scherm.volgende ? await scherm.volgende() : true;
        if (r !== true) fout.textContent = r;
        else if (i + 1 < STAPPEN.length) await ga(STAPPEN[i + 1]);
      } catch (e) { fout.textContent = t('wiz.geen_antwoord'); }
      verder.disabled = false;
    });
    const over = el('button', { type: 'button', className: 'wiz-link', textContent: t('wiz.overslaan'), disabled: !w.kan_wijzigen });
    over.addEventListener('click', async () => { const r = await bewaar({ klaar: true }); if (r === true) { stop(); a = null; inst = null; opgeslagen = false; S.laad(); } else fout.textContent = r; });
    doel.replaceChildren(el('section', { className: 'wizard' },
      el('p', { className: 'kaart-sub', textContent: t('wiz.stap', { n: i + 1, totaal: STAPPEN.length }) }),
      el('progress', { max: STAPPEN.length, value: i + 1, 'aria-label': t('wiz.voortgang') }),
      el('h2', { tabIndex: -1, textContent: t('wiz.kop.' + stap) }),
      ...scherm.inhoud, fout,
      el('div', { className: 'knoppen wiz-knoppen' }, terug, verder), ...(i + 1 < STAPPEN.length ? [over] : [])));
    if (scherm.peil) {
      const ronduit = async () => {
        if (mijn !== ronde || !zichtbaar()) return;
        try { await scherm.peil(); } catch (e) { /* the next look tries again */ }
        if (mijn === ronde) timer = setTimeout(ronduit, PEIL_MS);
      };
      await ronduit();
    }
  }

  async function toon(element, staat) {
    doel = element; w = staat;
    await teken();
  }

  // the card on the Start tab for who already has an installation
  function uitnodiging(staat) {
    const knop = el('button', { type: 'button', className: 'knop bt-knop', textContent: t('wiz.start_knop'), disabled: !staat.kan_wijzigen });
    const melding = el('p', { className: 'bridge-fout', role: 'alert' });
    knop.addEventListener('click', async () => {
      a = null; inst = null; opgeslagen = false;
      const r = await bewaar({ klaar: false, stap: STAPPEN[0] });
      if (r === true) S.laad(); else melding.textContent = r;
    });
    return el('section', { className: 'kaart start-stap' }, el('h2', { textContent: t('wiz.uitnodiging_kop') }), tekst('wiz.uitnodiging'), el('p', { className: 'knoppen' }, knop), melding);
  }

  window.Wizard = { toon, uitnodiging, getal, metAantal, metModel, beginAntwoorden, profielVan, strategieVan, controleRegels, capaciteiten };
})();
