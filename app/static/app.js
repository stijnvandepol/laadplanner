/* Accu-dashboard: haalt de gegevens op bij de server en vult de vier weergaven. */
(function () {
  'use strict';
  const G = window.Grafiek;
  const $ = id => document.getElementById(id);
  const KW = 900000;
  const { t, locale } = window.I18N;
  const nl = (v, d) => Number(v).toLocaleString(locale, { minimumFractionDigits: d, maximumFractionDigits: d });
  const ct = v => v == null ? '-' : nl(v * 100, 1) + ' ct';
  const eur = v => v == null ? '-' : '€ ' + nl(v, 2);
  const kwh = (v, d = 1) => v == null ? '-' : nl(v, d) + ' kWh';
  const kw = v => v == null ? '-' : nl(v, 2) + ' kW';
  const watt = v => v == null ? '-' : nl(Math.round(v), 0) + ' W';
  const pct = v => v == null ? '-' : nl(v, 0) + '%';
  const tijdVan = s => Date.parse(s + (s.length === 16 ? ':00Z' : ''));
  const fTijd = new Intl.DateTimeFormat(locale, { timeZone: 'Europe/Amsterdam', hour: '2-digit', minute: '2-digit' });
  const fDatumLang = new Intl.DateTimeFormat(locale, { timeZone: 'Europe/Amsterdam', weekday: 'long', day: 'numeric', month: 'long' });
  const vandaagLokaal = () => new Date().toLocaleDateString('sv-SE', { timeZone: 'Europe/Amsterdam' });

  const ACTIES = {
    kleuren: { LADEN: 'var(--s1)', AUTO: 'var(--s2)', VASTHOUDEN: 'var(--neutraal)', VERKOPEN: 'var(--s3)' },
    labels: {},
  };
  const bandVoor = waarden => {
    const aanwezig = new Set(waarden.filter(Boolean));
    const kleuren = {}, labels = {};
    for (const k of Object.keys(ACTIES.kleuren)) if (aanwezig.has(k)) { kleuren[k] = ACTIES.kleuren[k]; labels[k] = t('actielabel.' + k); }
    return { waarden, kleuren, labels };
  };

  async function haal(pad) {
    const r = await fetch(pad, { cache: 'no-store' });
    if (!r.ok) throw new Error(t('fout.server', { status: r.status }));
    return r.json();
  }

  // ---------- tegels ----------
  function tegels(houder, lijst) {
    houder.replaceChildren();
    for (const t of lijst) {
      const d = document.createElement('div');
      d.className = 'tegel';
      const l = document.createElement('div'); l.className = 'tegel-label';
      if (t.kleur) { const s = document.createElement('span'); s.className = 'sleutel'; s.style.background = t.kleur; l.appendChild(s); }
      l.appendChild(document.createTextNode(t.label));
      const w = document.createElement('div'); w.className = 'tegel-waarde'; w.textContent = t.waarde;
      d.append(l, w);
      if (t.delta) { const x = document.createElement('div'); x.className = 'tegel-delta ' + (t.richting || ''); x.textContent = t.delta; d.appendChild(x); }
      houder.appendChild(d);
    }
  }

  // ---------- status en meldingen ----------
  function zetStatus(nu) {
    const s = $('status');
    s.replaceChildren();
    const punt = document.createElement('span'); punt.className = 'punt';
    const laatst = nu.laatste_ontvangst ? Date.parse(nu.laatste_ontvangst) : null;
    const oud = !laatst || Date.now() - laatst > 40 * 60000;
    punt.style.background = oud ? 'var(--waarschuwing)' : 'var(--goed)';
    s.appendChild(punt);
    s.appendChild(document.createTextNode(laatst
      ? t('status.bijgewerkt', { tijd: fTijd.format(new Date(laatst)) }) + (nu.status && nu.status.live === false ? t('status.proef') : t('status.live'))
      : t('status.geen')));

    const m = $('melding');
    m.replaceChildren();
    const regels = [];
    // the Overzicht tab says this itself, with the age, in its state card
    if (oud && actief !== 'overzicht') regels.push(['!', 'var(--waarschuwing)', laatst
      ? t('melding.stil', { min: Math.round((Date.now() - laatst) / 60000) })
      : t('melding.niets')]);
    if (nu.fout && typeof nu.fout === 'string') {
      const tm = Date.parse(nu.fout.slice(0, 24));
      if (!isNaN(tm) && Date.now() - tm < 6 * 3600000) regels.push(['!', 'var(--kritiek)', t('melding.fout', { tijd: fTijd.format(new Date(tm)), tekst: nu.fout.slice(25) })]);
    }
    m.hidden = !regels.length;
    for (const [icoon, kleur, tekst] of regels) {
      const rij = document.createElement('div'); rij.style.display = 'flex'; rij.style.gap = '10px';
      const i = document.createElement('span'); i.className = 'icoon'; i.style.background = kleur; i.textContent = icoon;
      const x = document.createElement('span'); x.textContent = tekst;
      rij.append(i, x); m.appendChild(rij);
    }
  }

  // ---------- NU ----------
  async function laadNu() {
    const d = await haal('/api/nu');
    zetStatus(d);
    const st = d.status || {}, plan = d.plan, accus = (st.accus || []).slice().sort((a, b) => String(a.naam).localeCompare(String(b.naam)));
    const capVan = a => (d.capaciteiten && d.capaciteiten[a.naam]) || 5.12;   // capaciteit staat in het profiel

    // hero: beide accu's samen
    const socs = accus.filter(a => a.soc != null);
    if (socs.length) {
      const gem = socs.reduce((x, a) => x + a.soc, 0) / socs.length;
      $('hero-soc').textContent = pct(gem);
      const inhoud = socs.reduce((x, a) => x + a.soc / 100 * capVan(a), 0);
      $('hero-sub').textContent = kwh(inhoud) + ' ' + t('nu.van') + ' ' + kwh(socs.reduce((x, a) => x + capVan(a), 0)) + ' · ' + socs.map(a => a.naam + ' ' + pct(a.soc)).join(' · ');
      const meter = document.createElement('div'); meter.className = 'meter';
      const vul = document.createElement('span'); vul.style.width = Math.max(1, gem) + '%'; vul.style.background = 'var(--s1)';
      meter.appendChild(vul); $('hero-sub').appendChild(meter);
    } else { $('hero-soc').textContent = '-'; $('hero-sub').textContent = t('nu.onbekend'); }

    const sv = d.score_vandaag;
    const lijst = accus.map(a => ({
      label: t('nu.doet_nu', { naam: a.naam }),
      waarde: a.opdracht ? (['LADEN', 'AUTO', 'VASTHOUDEN', 'VERKOPEN'].includes(a.opdracht) ? t('opdracht.' + a.opdracht) : a.opdracht) : '-',
      kleur: ACTIES.kleuren[a.opdracht],
      delta: (a.w != null ? (a.w > 20 ? t('nu.laadt', { w: watt(a.w) }) : a.w < -20 ? t('nu.levert', { w: watt(-a.w) }) : t('nu.stil')) : '') +
        (a.noodstroom_w ? t('nu.noodstroom', { w: watt(Math.abs(a.noodstroom_w)) }) : ''),
    }));
    lijst.push({ label: t('nu.prijs'), waarde: ct(st.prijs), delta: t('nu.prijs_sub') });
    lijst.push({ label: t('nu.huis_net'), waarde: watt(st.net_w), delta: st.net_w < 0 ? t('nu.levert_terug') : '' });
    lijst.push({ label: t('nu.zon'), waarde: watt(st.pv_w) });
    if (sv) lijst.push({ label: t('nu.kosten'), waarde: eur(sv.k), delta: t(sv.kZ - sv.k >= 0 ? 'nu.bespaarde' : 'nu.kostte', { bedrag: eur(Math.abs(sv.kZ - sv.k)) }), richting: sv.kZ - sv.k >= 0 ? 'goed' : 'slecht' });
    if (plan && plan.kosten) lijst.push({ label: t('nu.plan_levert'), waarde: eur(plan.kosten.zonder - plan.kosten.plan), delta: t('nu.tot', { tijd: G.fDagUur.format(new Date(tijdVan(plan.slots[plan.slots.length - 1][0]) + KW)) }) });
    tegels($('tegels-nu'), lijst);

    if (!plan || !plan.slots || !plan.slots.length) {
      for (const id of ['g-plan-prijs', 'g-plan-soc', 'g-plan-energie']) G.lijn($(id), { tijden: [], series: [], leeg: t('nu.geen_plan') });
      return;
    }
    const S = plan.slots;
    const T = S.map(s => tijdVan(s[0]));
    const vspVanaf = S.findIndex(s => s[7]);
    const scheiding = vspVanaf > 0 ? { t: T[vspVanaf], label: t('nu.voorspelde_prijzen') } : null;
    $('plan-sub').textContent = t('nu.plan_sub', { tijd: fTijd.format(new Date(plan.gemaakt)), uren: Math.round(S.length / 4) });

    // one time axis for the three charts: the last 12 hours as measured, then the plan. Every quarter gets a place,
    // also one without a measurement, so the charts line up exactly and the crosshair lands on the same moment.
    const gemetenOp = new Map((d.recent || []).map(r => [tijdVan(r.t), r]));
    const eerder = [...gemetenOp.keys()].filter(x => x < T[0]);
    const TV = [];
    if (eerder.length) for (let x = Math.min(...eerder); x < T[0]; x += KW) TV.push(x);
    const TR = TV.concat(T);
    const toen = k => TV.map(x => { const r = gemetenOp.get(x); return r && r[k] != null ? r[k] : null; });
    const straks = i => S.map(s => s[i]);
    const inKw = w => w.map(x => x == null ? null : x / 1000);

    G.lijn($('g-plan-prijs'), {
      titel: t('plan.kop'), tijden: TR, groep: 'nu', nu: Date.now(), scheiding,
      series: [{ naam: t('serie.prijs'), kleur: 'var(--s1)', waarden: toen('prijs').concat(straks(4)), trap: true }],
      band: bandVoor(toen('actie').concat(straks(1))), fmt: ct, asFmt: v => nl(v * 100, 0) + ' ct', hoogte: 220,
    });

    const gemeten = TV.map(x => {
      const w = Object.values((gemetenOp.get(x) || {}).accus || {}).map(a => a.soc).filter(v => v != null);
      return w.length ? w.reduce((a, b) => a + b, 0) / w.length : null;
    }).concat(T.map(() => null));
    const gepland = TV.map(() => null).concat(straks(3));
    if (TV.length) gemeten[TV.length] = gepland[TV.length];   // aansluiten
    G.lijn($('g-plan-soc'), {
      titel: t('dag.soc'), tijden: TR, groep: 'nu', nu: Date.now(), yMin: 0, yMax: 100,
      series: [
        { naam: t('serie.gemeten'), kleur: 'var(--s2)', waarden: gemeten },
        { naam: t('serie.gepland'), kleur: 'var(--s1)', waarden: gepland, vlak: true, lijn: true },
      ], fmt: pct, hoogte: 190,
    });
    G.lijn($('g-plan-energie'), {
      titel: t('energie.kop'), tijden: TR, groep: 'nu', nu: Date.now(),
      series: [
        { naam: t('serie.verbruik'), kleur: 'var(--s1)', waarden: inKw(toen('verbruik_w').concat(straks(5))) },
        { naam: t('serie.zon'), kleur: 'var(--s2)', waarden: inKw(toen('pv_w').concat(straks(6))), vlak: true, lijn: true },
      ], fmt: kw, asFmt: v => nl(v, 1), hoogte: 190,
    });
  }

  // ---------- DAG ----------
  let dagGekozen = vandaagLokaal();
  async function laadDag() {
    const d = await haal('/api/dag?d=' + encodeURIComponent(dagGekozen));
    dagGekozen = d.dag;
    $('dag-datum').value = d.dag;
    $('dag-datum').max = vandaagLokaal();
    $('dag-vooruit').disabled = d.dag >= vandaagLokaal();
    $('dag-terug').disabled = !!d.eerste_dag && d.dag <= d.eerste_dag;
    $('dag-bron').textContent = fDatumLang.format(new Date(d.dag + 'T12:00:00Z')) +
      (d.voorspelling_van ? t(d.voorspelling_van === d.dag ? 'dag.voorspelling_begin' : 'dag.voorspelling_ervoor') : t('dag.geen_voorspelling')) + (d.leeg ? t('dag.geen_gegevens') : '');

    const T = [];
    for (let t = tijdVan(d.van); t < tijdVan(d.tot); t += KW) T.push(t);
    const iso = t => new Date(t).toISOString().slice(0, 16);
    const M = {}, V = {};
    for (const r of d.metingen) M[r.t] = r;
    for (const r of d.voorspelling) V[r.t] = r;
    const m = (t, k) => M[iso(t)] ? M[iso(t)][k] : null;
    const v = (t, k) => V[iso(t)] ? V[iso(t)][k] : null;

    const verbruikW = T.map(t => m(t, 'verbruik_w'));
    const verbruikV = T.map(t => v(t, 'verbruik_w'));
    const sc = d.score;
    // werkelijk en voorspeld over dezelfde kwartieren; de voorspelling voor de hele dag staat er apart naast
    const vg = d.vergelijking || { verbruik: {}, opwek: {} };
    const deel = x => x.voorspeld == null ? '' : t('dag.deel', { kwh: kwh(x.voorspeld), n: x.kwartieren }) +
      (x.afwijking_pct != null ? ' (' + (x.afwijking_pct > 0 ? '+' : '') + nl(x.afwijking_pct, 0) + '%)' : '') +
      (x.voorspeld_dag != null && x.kwartieren < T.length ? t('dag.hele_dag', { kwh: kwh(x.voorspeld_dag) }) : '');
    const lijst = [
      { label: t('dag.t_verbruik'), waarde: kwh(vg.verbruik.werkelijk), delta: deel(vg.verbruik) },
      { label: t('dag.t_opwek'), waarde: kwh(vg.opwek.werkelijk), delta: deel(vg.opwek) },
    ];
    if (sc) {
      lijst.push({ label: t('dag.t_kosten'), waarde: eur(sc.k), delta: t('dag.zonder_accu', { bedrag: eur(sc.kZ) }) });
      lijst.push({ label: t('dag.accu_bespaarde'), waarde: eur(sc.kZ - sc.k), richting: sc.kZ - sc.k >= 0 ? 'goed' : 'slecht', delta: sc.kZ - sc.k >= 0 ? '' : t('dag.verlies') });
      lijst.push({ label: t('dag.gem_prijs'), waarde: ct(sc.p) });
      lijst.push({ label: t('dag.gemeten'), waarde: t('dag.n_van', { n: sc.n, totaal: T.length }), delta: t('dag.kwartieren') });
    }
    tegels($('tegels-dag'), lijst);

    const nu = d.dag === vandaagLokaal() ? Date.now() : null;
    const zonW = T.map(t => m(t, 'pv_w'));
    const zonV = T.map(t => v(t, 'pv_w'));
    // consumption and solar are both power: the same axis, so the two charts can be compared by eye
    const watt = [verbruikW, verbruikV, zonW, zonV].flat().filter(x => x != null);
    const asKw = { yMin: Math.min(0, ...watt) / 1000, yMax: Math.max(0, ...watt) * 1.08 / 1000 || 1, hoogte: 200 };
    G.lijn($('g-dag-verbruik'), {
      titel: t('dag.verbruik'), tijden: T, groep: 'dag', nu, fmt: kw, asFmt: x => nl(x, 1), ...asKw,
      series: [
        { naam: t('serie.werkelijk'), kleur: 'var(--s1)', waarden: verbruikW.map(x => x == null ? null : x / 1000) },
        { naam: t('serie.voorspeld'), kleur: 'var(--neutraal)', waarden: verbruikV.map(x => x == null ? null : x / 1000) },
      ],
    });
    G.lijn($('g-dag-soc'), {
      titel: t('dag.soc'), tijden: T, groep: 'dag', nu, fmt: pct, yMin: 0, yMax: 100, hoogte: 190,
      series: [
        ...(d.accu_namen || []).map((naam, i) => ({
          naam, kleur: 'var(--s' + (i % 2 + 1) + ')',
          waarden: T.map(t => { const a = m(t, 'accus'); return a && a[naam] ? a[naam].soc : null; }),
        })),
        { naam: t('serie.gepland_samen'), kleur: 'var(--neutraal)', waarden: T.map(t => v(t, 'soc')) },
      ],
    });
    G.lijn($('g-dag-prijs'), {
      titel: t('dag.t_prijs'), tijden: T, groep: 'dag', nu, fmt: ct, asFmt: x => nl(x * 100, 0) + ' ct', hoogte: 190,
      series: [{ naam: t('serie.prijs'), kleur: 'var(--s1)', waarden: T.map(t => m(t, 'prijs') != null ? m(t, 'prijs') : v(t, 'prijs')), trap: true }],
      band: bandVoor(T.map(t => m(t, 'actie'))),
    });
    G.lijn($('g-dag-zon'), {
      titel: t('dag.zon'), tijden: T, groep: 'dag', nu, fmt: kw, asFmt: x => nl(x, 1), ...asKw,
      series: [
        { naam: t('serie.werkelijk'), kleur: 'var(--s2)', waarden: zonW.map(x => x == null ? null : x / 1000), vlak: true, lijn: true },
        { naam: t('serie.voorspeld'), kleur: 'var(--neutraal)', waarden: zonV.map(x => x == null ? null : x / 1000) },
      ],
    });
  }

  // ---------- WEEK ----------
  async function laadWeek() {
    const d = await haal('/api/week');
    const w = d.week;
    const kort = dag => G.fDag.format(new Date(dag + 'T12:00:00Z'));
    if (w && Array.isArray(w.dagen)) {
      $('week-bron').textContent = t('week.gemaakt', { tijd: G.fDagUur.format(new Date(w.gemaakt)) }) + ' · ' + (w.bron || '');
      const totaal = k => w.dagen.reduce((x, y) => x + (y[k] || 0), 0);
      tegels($('tegels-week'), [
        { label: t('week.verw_verbruik'), waarde: kwh(totaal('verbruik'), 0) },
        { label: t('week.verw_opwek'), waarde: kwh(totaal('opwek'), 0) },
        { label: t('week.verw_kosten'), waarde: eur(totaal('kosten')), delta: t('week.zonder_accu') },
      ]);
      G.staaf($('g-week-kosten'), {
        titel: t('week.kosten_per_dag'), categorieen: w.dagen.map(x => x.weekdag), tipKop: w.dagen.map(x => kort(x.dag)),
        kolomNaam: t('week.dag'), fmt: eur, asFmt: x => '€ ' + nl(x, 0), hoogte: 180,
        series: [{ naam: t('serie.verwachte_kosten'), kleur: 'var(--s1)', waarden: w.dagen.map(x => x.kosten) }],
      });
      $('t-week').replaceChildren(G.tabel([t('week.dag'), t('week.temperatuur'), t('dag.t_verbruik'), t('dag.t_opwek'), t('week.prijs'), t('dag.t_kosten')],
        w.dagen.map(x => [kort(x.dag), x.temp != null ? nl(x.temp, 0) + ' °C' : '', kwh(x.verbruik), kwh(x.opwek), x.prijs != null ? ct(x.prijs) + (x.prijsBron === 'voorspeld' ? ' *' : x.prijsBron === 'bekend' ? '' : ' ~') : '', eur(x.kosten)])));
      const n = document.createElement('p'); n.className = 'kaart-sub'; n.textContent = t('week.voetnoot');
      $('t-week').appendChild(n);
    } else {
      $('week-bron').textContent = '';
      tegels($('tegels-week'), []);
      G.staaf($('g-week-kosten'), { categorieen: [], series: [], leeg: t('week.geen') });
      $('t-week').replaceChildren();
    }

    // zon per dag: gemeten tegenover voorspeld, zodat je ziet of de voorspelling beter wordt
    const zonDagen = Object.keys(d.score || {}).filter(dag => d.score[dag].n >= 80 && d.score[dag].vPv > 0).sort().slice(-14);
    $('t-zon').replaceChildren(...(zonDagen.length ? [G.tabel([t('week.dag'), t('week.zon_gemeten'), t('week.zon_voorspeld'), t('week.zon_fout')],
      zonDagen.map(dag => { const x = d.score[dag]; return [kort(dag), kwh(x.pv), kwh(x.vPv), (x.vPv - x.pv >= 0 ? '+' : '') + nl((x.vPv - x.pv) / Math.max(x.pv, 0.1) * 100, 0) + '%']; }))] : [el('p', { className: 'kaart-sub', textContent: t('week.zon_geen') })]));

    // wekelijkse controle: wie hem deed, het verbruiksmodel en wat er is bijgesteld
    const m = w && w.verbruikModel;
    $('controle-sub').textContent = d.claude ? t('controle.met_claude') : t('controle.eigen');
    $('controle-draai').hidden = !d.kan_draaien;
    $('controle-tekst').textContent = [
      w && w.claudeFout ? t('controle.claude_fout', { fout: w.claudeFout }) : '',
      !m ? t('controle.profiel')
        : t('controle.model', { basis: nl(m.basis, 1), graad: nl(m.perGraad, 2), punten: m.punten })
          + (m.foutModelPct == null ? '' : t('controle.toets', { model: nl(m.foutModelPct, 0) })
            + (m.foutProfielPct == null ? t('controle.toets_punt') : t('controle.toets_profiel', { profiel: nl(m.foutProfielPct, 0) }))
            + t(m.gebruikt === false ? 'controle.profiel_beter' : 'controle.model_gebruikt')),
      w && w.waarom ? w.waarom : '',
    ].filter(Boolean).join(' ');
    const logboek = (d.config_log || []).slice().reverse();
    $('t-controle').replaceChildren(...(logboek.length ? [G.tabel([t('log.wanneer'), t('log.door'), t('log.wijziging'), t('log.waarom')], logboek.map(r => [
      G.fDagUur.format(new Date(r.t)), r.wie,
      Object.keys(r.wijzigingen).map(k => k + ': ' + (r.wijzigingen[k].oud == null ? t('log.standaard') : r.wijzigingen[k].oud) + ' → ' + r.wijzigingen[k].nieuw).join(', '),
      r.waarom || '']))] : []));

    // terugblik uit het scorelog
    const dagen = Object.keys(d.score || {}).sort().filter(k => k < vandaagLokaal()).slice(-14);
    const rij = k => d.score[k];
    const werkelijk = k => { const s = rij(k); return s.n ? s.afn - s.ter - s.acc + s.pv : null; };
    const besparing = dagen.map(k => rij(k).kZ - rij(k).k);
    const volledig = dagen.filter(k => rij(k).n >= 90);
    const afw = volledig.filter(k => rij(k).vV && werkelijk(k)).map(k => Math.abs(rij(k).vV - werkelijk(k)) / werkelijk(k) * 100);
    $('terug-sub').textContent = dagen.length ? t('terug.sub', { n: dagen.length, volledig: volledig.length }) : '';
    $('terug-tekst').textContent = (w && w.terugblikTekst) || (dagen.length ? '' : t('terug.leeg_tekst'));
    tegels($('tegels-terug'), dagen.length ? [
      { label: t('terug.t_bespaard'), waarde: eur(besparing.reduce((a, b) => a + b, 0)), delta: t('terug.over', { n: dagen.length }) },
      { label: t('terug.afwijking'), waarde: afw.length ? nl(afw.reduce((a, b) => a + b, 0) / afw.length, 0) + '%' : '-', delta: t('terug.gem_dag') },
      { label: t('dag.gem_prijs'), waarde: ct(dagen.reduce((x, k) => x + (rij(k).p || 0), 0) / dagen.length) },
    ] : []);
    G.staaf($('g-terug-verbruik'), {
      titel: t('terug.verbruik'), categorieen: dagen.map(k => kort(k).split(' ').slice(0, 2).join(' ')), tipKop: dagen.map(kort), kolomNaam: t('week.dag'),
      fmt: x => kwh(x), asFmt: x => nl(x, 0), hoogte: 190, leeg: t('terug.geen_dagen'),
      series: [
        { naam: t('serie.werkelijk'), kleur: 'var(--s1)', waarden: dagen.map(werkelijk) },
        { naam: t('serie.voorspeld'), kleur: 'var(--neutraal)', waarden: dagen.map(k => rij(k).vV) },
      ],
    });
    G.staaf($('g-terug-besparing'), {
      titel: t('terug.bespaard'), categorieen: dagen.map(k => kort(k).split(' ').slice(0, 2).join(' ')), tipKop: dagen.map(kort), kolomNaam: t('week.dag'),
      fmt: eur, asFmt: x => nl(x, 2), hoogte: 170, leeg: t('terug.geen_dagen'),
      series: [{ naam: t('serie.bespaard'), kleur: 'var(--s1)', kleurVan: x => x >= 0 ? 'var(--s1)' : 'var(--kritiek)', waarden: besparing }],
    });
  }

  // ---------- MODEL ----------
  const STANDAARD = { MIN_MARGE: 0, SLIJTAGE: 0.02, LAAG_W: 250, ETA_LAAG_KORTING: 0.05, EEN_ACCU_ONDER_W: 600, VERBRUIK_FACTOR: 1, PV_SCHAAL: 1,
    KOUD_STOP: 1, VOORSPELLING_VERTROUWEN: 1, TERUGLEVERKOSTEN: 0, VOORZICHTIG: 0, LADEN_AFBOUWEN_VANAF: 100 };
  const uitleg = k => (k in STANDAARD ? t('uitleg.' + k) : '');
  function toonModel(d) {
    const m = d.model || {};
    const dr = m.drempel || {};
    tegels($('tegels-model'), [
      { label: t('model.rendement'), waarde: m.eta ? nl(m.eta * m.eta * 100, 0) + '%' : '-', delta: m.eta_tekst || '' },
      { label: t('model.laden_loont'), waarde: dr.factor ? t('model.prijs_x', { factor: nl(dr.factor, 2) }) : '-', delta: dr.factor ? t('model.slijtage_marge', { ct: nl((dr.slijtage + dr.marge) * 100, 1) }) : '' },
      { label: t('model.zonfactor'), waarde: m.pvFactor ? nl(m.pvFactor, 2) : '-', delta: t('model.zonfactor_sub') + (m.nKal ? t('model.meetpunten', { n: m.nKal }) : '') },
      { label: t('model.kwartieren'), waarde: d.opslag ? nl(d.opslag.kwartieren, 0) : '-', delta: d.opslag && d.opslag.van ? t('model.sinds', { datum: G.fDag.format(new Date(tijdVan(d.opslag.van))) }) : '' },
    ]);
  }
  function toonLeren(d) {
    const p = d.profiel;
    if (p && p.werkdag) {
      const basis = Date.parse(vandaagLokaal() + 'T00:00:00Z');
      // uren als lokale tijd tonen: verschuif naar lokale middernacht
      const offset = new Date(basis).getTime() - Date.parse(new Date(basis).toLocaleString('sv-SE', { timeZone: 'Europe/Amsterdam' }).replace(' ', 'T') + 'Z');
      const T = Array.from({ length: 24 }, (_, u) => basis + offset + u * 3600000);
      G.lijn($('g-profiel'), {
        titel: t('profiel.kop'), tijden: T, stapMs: 3600000, tijdFmt: t => G.fUur.format(new Date(t)), fmt: kw, asFmt: x => nl(x, 1), hoogte: 200, yMin: 0,
        series: [
          { naam: t('serie.werkdag'), kleur: 'var(--s1)', waarden: p.werkdag },
          { naam: t('serie.weekend'), kleur: 'var(--s2)', waarden: p.weekend },
        ],
      });
    } else G.lijn($('g-profiel'), { tijden: [], series: [], leeg: t('model.geen_patroon') });
    const c = d.config || {};
    $('model-waarom').textContent = (d.wijzigingen && d.wijzigingen.length ? t('model.laatste_wijz', { lijst: d.wijzigingen.join(', ') }) : '') + (d.waarom || '');
    $('t-config').replaceChildren(G.tabel([t('model.instelling'), t('model.nu'), t('model.standaard'), t('model.betekenis')],
      Object.keys(STANDAARD).map(k => [k, nl(c[k] != null ? c[k] : STANDAARD[k], 3).replace(/(,|\.)?0+$/, ''), nl(STANDAARD[k], 3).replace(/(,|\.)?0+$/, ''), uitleg(k)]), [3]));
    $('t-config').querySelectorAll('tbody td:last-child').forEach(td => { td.className = 'uitleg'; });
  }

  // ---------- status: controlelijst ----------
  const ICOON = { ok: '✓', waarschuwing: '!', fout: '✕', wacht: '…' };
  const KLEUR = { ok: 'var(--goed)', waarschuwing: 'var(--waarschuwing)', fout: 'var(--kritiek)', wacht: 'var(--neutraal)' };
  async function laadControles() {
    // the verdict comes from the same data as the Overzicht health card; the list below stays the detail
    const [data, ov] = await Promise.all([haal('/api/status'), haal('/api/overzicht').catch(() => null)]);
    $('status-oordeel').replaceChildren(...(ov ? [window.Overzicht.statusBanner(ov)] : []));
    const lijst = data.controles;
    const open = lijst.filter(c => c.staat === 'waarschuwing' || c.staat === 'fout').length;
    $('status-sub').textContent = open ? t('status.sub', { aantal: open }) : t('status.alles_goed');
    $('controles').replaceChildren(...lijst.map(c => {
      const bron = c.id === 'bron' && c.naam ? NAMEN(c.naam) : c.naam;
      const sleutel = c.id === 'script' && c.minuten == null ? 'status.c.script.nooit' : 'status.c.' + c.id + '.' + (c.bron || c.staat) + (c.link ? '_' + c.link : '');
      const tekst = t(sleutel, { ...c, naam: bron, fout: c.fout || '', soc: c.soc != null ? nl(c.soc, 0) : '' });
      const rij = el('li', { className: 'controle ' + c.staat },
        el('span', { className: 'icoon', textContent: ICOON[c.staat], title: t('status.staat.' + c.staat) }),
        el('span', {}, tekst));
      rij.firstChild.style.background = KLEUR[c.staat];
      if (c.staat === 'waarschuwing' || c.staat === 'fout') rij.lastChild.append(el('small', { className: 'kaart-sub', textContent: t('status.fix.' + c.id + (c.link ? '_' + c.link : '')) }));
      return rij;
    }));
  }

  // ---------- schaduwmodus ----------
  const NAMEN = k => (['frank', 'energyzero', 'epexpredictor', 'open-meteo'].includes(k) ? t('bron.' + k) : k);
  async function laadSchaduw() {
    const d = await haal('/api/schaduw');
    const tot = d.totals || {};
    const tegel = (label, x) => ({
      label, waarde: x && x.quarters ? nl(100 * x.same / x.quarters, 0) + '%' : '-',
      delta: x && x.quarters ? t('schaduw.gelijk', { same: x.same, n: x.quarters }) + (x.errors ? t('schaduw.zonder_plan', { n: x.errors }) : '') : t('schaduw.geen_metingen'),
    });
    const week = tot['7d'] || {};
    tegels($('tegels-schaduw'), [
      tegel(t('schaduw.24u'), tot['24h']), tegel(t('schaduw.7d'), week), tegel(t('schaduw.30d'), tot['30d']),
      { label: t('schaduw.plan7'), waarde: week.plan_match_pct != null ? nl(week.plan_match_pct, 1) + '%' : '-', delta: t('schaduw.plan_sub') },
    ]);
    const lijst = d.differences || [];
    // bronnen die nu niet bereikbaar zijn (prijzen, voorspelling, zon): de container plant dan met oude gegevens
    const storingen = Object.entries(d.sources || {}).filter(([, b]) => b.failures).map(([naam, b]) =>
      t('schaduw.onbereikbaar', { bron: NAMEN(naam) }) + (b.ok_at ? t('schaduw.laatst', { tijd: G.fDag.format(new Date(b.ok_at)) + ' ' + fTijd.format(new Date(b.ok_at)) }) : ''));
    $('schaduw-uitleg').textContent = (storingen.length ? t('schaduw.let_op', { lijst: storingen.join('; ') }) : '') +
      t(lijst.length ? 'schaduw.verschillen' : 'schaduw.geen_verschillen');
    const rijen = lijst.map(v => [
      G.fDag.format(new Date(tijdVan(v.quarter))) + ' ' + fTijd.format(new Date(tijdVan(v.quarter))), v.homey_action || '-', v.planner_action || '-',
      v.error ? t('schaduw.geen_plan', { fout: v.error }) : (v.plan_match_pct != null ? t('schaduw.plan_gelijk', { pct: nl(v.plan_match_pct, 1) }) : '-')]);
    $('t-schaduw').replaceChildren(rijen.length ? G.tabel([t('schaduw.kwartier'), 'Homey', t('schaduw.container'), t('schaduw.toelichting')], rijen, [3]) : document.createTextNode(''));
  }

  $('controle-draai').addEventListener('click', async e => {
    const knop = e.target, m = $('melding');
    knop.disabled = true; knop.textContent = t('controle.bezig');
    try {
      const r = await fetch('/api/weekcontrole', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Laadplanner': '1' }, body: '{}' });
      const d = await r.json().catch(() => ({}));
      m.hidden = r.ok;
      if (!r.ok) m.textContent = t('controle.mislukt', { fout: d.fout || t('fout.server', { status: r.status }) });
      await laadWeek();
    } finally { knop.disabled = false; knop.textContent = t('controle.draai'); }
  });

  // ---------- instellingen ----------
  const el = (soort, eigenschappen, ...kinderen) => { const e = Object.assign(document.createElement(soort), eigenschappen || {}); e.append(...kinderen); return e; };
  const getalVeld = (naam, waarde, min, max) => el('input', { type: 'number', name: naam, value: waarde, min, max, step: 'any', required: true });
  let instStand = null;
  function accuRij(b, velden) {
    const rij = el('tr', { className: 'accu' },
      el('td', {}, el('input', { type: 'text', name: 'name', value: b.name, pattern: '[a-z0-9][a-z0-9\\-]{0,29}', required: true, size: 10 })),
      ...Object.keys(velden).map(k => el('td', {}, getalVeld(k, b[k], velden[k].min, velden[k].max))),
      el('td', {}, el('input', { type: 'checkbox', name: 'controlled', checked: b.controlled !== false, ariaLabel: t('inst.doet_mee') })),
      el('td', {}, el('button', { type: 'button', className: 'knop', textContent: t('inst.verwijder'), onclick: () => { rij.remove(); accuKnoppen(); } })));
    return rij;
  }
  function accuKnoppen() {
    const n = document.querySelectorAll('#inst-accus tr.accu').length, mag = instStand && instStand.kan_wijzigen;
    $('inst-accu-erbij').disabled = !mag || n >= instStand.velden.max_accus;
    document.querySelectorAll('#inst-accus tr.accu button').forEach(b => { b.disabled = !mag || n <= 1; });
  }
  function toonInstellingen(d) {
    instStand = d;
    const p = d.profiel, v = d.velden;
    $('inst-melding').textContent = !d.kan_wijzigen ? t('inst.alleen_lezen')
      : !d.stuurt ? t('inst.stuurt_niet') + (d.homey_leert ? t('inst.homey_leert') : '')
      : !d.bevestigd ? t('inst.eerste_keer') : '';
    $('inst-accus').replaceChildren(
      el('thead', {}, el('tr', {}, ...[t('inst.naam'), ...Object.values(v.accu).map(x => x.label), t('inst.in_plan'), ''].map(x => el('th', { textContent: x })))),
      el('tbody', {}, ...p.batteries.map(b => accuRij(b, v.accu))));
    $('inst-profiel').replaceChildren(
      ...Object.keys(v.getallen).map(k => el('label', {}, v.getallen[k].label, getalVeld(k, p[k], v.getallen[k].min, v.getallen[k].max))),
      el('label', {}, t('inst.salderen'), el('input', { type: 'date', name: 'net_metering_until', value: p.net_metering_until.slice(0, 10), required: true })),
      ...Object.keys(v.keuzes).map(k => el('label', {}, v.keuzes[k].label, el('select', { name: k }, ...Object.keys(v.keuzes[k].opties).map(o => el('option', { value: o, textContent: v.keuzes[k].opties[o], selected: p[k] === o }))))),
      ...Object.keys(v.vinkjes).map(k => el('label', { className: 'vinkje' }, el('input', { type: 'checkbox', name: k, checked: !!p[k] }), v.vinkjes[k])));
    $('inst-planner').replaceChildren(
      el('thead', {}, el('tr', {}, ...[t('model.instelling'), t('model.waarde'), t('model.standaard'), t('model.bereik'), t('model.betekenis')].map(x => el('th', { textContent: x })))),
      el('tbody', {}, ...d.instellingen.map(r => el('tr', {},
        el('td', { className: 'tekst', textContent: r.naam }),
        el('td', {}, getalVeld('t:' + r.naam, r.waarde, r.min, r.max)),
        el('td', { textContent: nl(r.standaard, 3) }), el('td', { textContent: nl(r.min, 2) + ' – ' + nl(r.max, 2) }),
        el('td', { className: 'uitleg', textContent: uitleg(r.naam) })))));
    $('inst-voorbeeld').replaceChildren(...d.voorbeelden.map(x => el('option', { value: x.id, textContent: x.naam })));
    const beschrijf = () => { const x = d.voorbeelden.find(y => y.id === $('inst-voorbeeld').value); $('inst-voorbeeld-tekst').textContent = x ? x.beschrijving + t('inst.laden_vervangt') : ''; };
    $('inst-voorbeeld').onchange = beschrijf; beschrijf();
    const lev = (d.leveranciers && d.leveranciers.leveranciers) || [];
    $('inst-leverancier').replaceChildren(...lev.map(x => el('option', { value: x.id, textContent: x.naam + ' (' + nl(x.markup * 100, 2) + ' ct)' })));
    $('inst-leverancier-tekst').textContent = lev.length ? t('inst.lev_noot', { datum: d.leveranciers.gecontroleerd }) : '';
    $('inst-leverancier-zet').hidden = !lev.length;
    const toon = x => x == null ? t('log.standaard') : typeof x === 'object' ? JSON.stringify(x) : String(x);
    const logboek = (d.logboek || []).slice().reverse();
    $('inst-logboek').replaceChildren(logboek.length ? G.tabel([t('log.wanneer'), t('log.door'), t('log.wijziging'), t('log.waarom')], logboek.map(r => [
      G.fDagUur.format(new Date(r.t)), r.wie, Object.keys(r.wijzigingen).map(k => k + ': ' + toon(r.wijzigingen[k].oud) + ' → ' + toon(r.wijzigingen[k].nieuw)).join('; '), r.waarom || ''])) : el('p', { className: 'kaart-sub', textContent: t('log.geen') }));
    document.querySelectorAll('#tab-instellingen input, #tab-instellingen select, #tab-instellingen button').forEach(e => { e.disabled = !d.kan_wijzigen; });
    document.querySelector('label.knop:has(#inst-import)').hidden = !d.kan_wijzigen;
    accuKnoppen();
  }
  async function laadInstellingen() { toonInstellingen(await haal('/api/instellingen')); $('inst-status').textContent = ''; }
  async function zetInstellingen(wijziging, klaar) {
    const r = await fetch('/api/instellingen', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Laadplanner': '1' }, body: JSON.stringify(wijziging) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { $('inst-status').textContent = t('inst.niet_opgeslagen', { fout: d.fout || t('fout.server', { status: r.status }) }); return; }
    toonInstellingen(d);
    $('inst-status').textContent = klaar + t('inst.volgend_plan');
  }
  $('inst-accu-erbij').addEventListener('click', () => {
    const n = document.querySelectorAll('#inst-accus tr.accu').length + 1;
    $('inst-accus').querySelector('tbody').append(accuRij({ name: 'accu-' + n, min_pct: 12, capacity_kwh: 5.12, max_w: 2500, phase: 0, controlled: true }, instStand.velden.accu));
    accuKnoppen();
  });
  $('inst-form').addEventListener('submit', e => {
    e.preventDefault();
    const getal = i => Number(i.value);
    const profiel = { net_metering_until: e.target.elements.net_metering_until.value + 'T00:00:00' };
    for (const k of Object.keys(instStand.velden.getallen)) profiel[k] = getal(e.target.elements[k]);
    for (const k of Object.keys(instStand.velden.vinkjes)) profiel[k] = e.target.elements[k].checked;
    for (const k of Object.keys(instStand.velden.keuzes)) profiel[k] = e.target.elements[k].value;
    profiel.batteries = [...document.querySelectorAll('#inst-accus tr.accu')].map(rij => {
      const b = { name: rij.querySelector('[name=name]').value.trim(), controlled: rij.querySelector('[name=controlled]').checked };
      for (const k of Object.keys(instStand.velden.accu)) b[k] = getal(rij.querySelector('[name=' + k + ']'));
      return b;
    });
    // alleen planner-instellingen meesturen die je veranderd hebt, zodat de rest bijgesteld kan blijven worden
    const instellingen = {};
    for (const t of instStand.instellingen) { const w = getal(e.target.elements['t:' + t.naam]); if (w !== t.waarde) instellingen[t.naam] = w; }
    zetInstellingen({ profiel, instellingen, bevestigd: true }, t('inst.opgeslagen'));
  });
  $('inst-leverancier-zet').addEventListener('click', () => zetInstellingen({ leverancier: $('inst-leverancier').value }, t('inst.lev_gezet')));
  $('inst-voorbeeld-laad').addEventListener('click', () => {
    if (confirm(t('inst.bevestig_voorbeeld'))) zetInstellingen({ voorbeeld: $('inst-voorbeeld').value }, t('inst.voorbeeld_geladen'));
  });
  $('inst-import').addEventListener('change', async e => {
    const bestand = e.target.files[0];
    e.target.value = '';
    if (!bestand) return;
    let data;
    try { data = JSON.parse(await bestand.text()); } catch (fout) { $('inst-status').textContent = t('inst.geen_json'); return; }
    if (confirm(t('inst.bevestig_import'))) zetInstellingen({ importeer: data }, t('inst.geimporteerd'));
  });

  // ---------- sturing: strategie en handmatig ingrijpen ----------
  const ACTIE_NAAM = new Proxy({}, { get: (_, k) => t('actienaam.' + k) });
  function toonSturing(d) {
    const o = d.override;
    $('sturing-strategie').value = d.strategie;
    document.querySelectorAll('#kaart-sturing select, #kaart-sturing button').forEach(e => { e.disabled = !d.kan_wijzigen; });
    document.querySelectorAll('[data-override]').forEach(b => b.setAttribute('aria-pressed', String(!!o && o.actie === b.dataset.override)));
    if (d.kan_wijzigen) $('sturing-opheffen').disabled = !o;
    $('sturing-sub').textContent = o ? t('sturing.handmatig_sub', { actie: ACTIE_NAAM[o.actie] }) : t({ nul_op_de_meter: 'sturing.nul_sub', eigen_verbruik_zon: 'sturing.zon_sub' }[d.strategie] || 'sturing.plan_sub');
    $('sturing-tekst').textContent = !d.kan_wijzigen
      ? t('sturing.alleen_lezen')
      : o ? t('sturing.handmatig_tot', { actie: ACTIE_NAAM[o.actie], tijd: fTijd.format(new Date(o.tot)) }) + (o.bron === 'homey' ? t('sturing.uit_homey') : '') + t('sturing.daarna')
        : t('sturing.wijziging');
    if (d.kan_wijzigen && !d.stuurt) $('sturing-tekst').textContent = t('sturing.let_op') + t(o || d.strategie !== 'maximale_besparing' ? 'sturing.pas_gelden1' : 'sturing.pas_gelden2');
  }
  async function laadSturing() { toonSturing(await haal('/api/sturing')); }
  async function zetSturing(wijziging) {
    const r = await fetch('/api/sturing', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Laadplanner': '1' }, body: JSON.stringify(wijziging) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { const m = $('melding'); m.hidden = false; m.textContent = t('sturing.mislukt', { fout: d.fout || t('fout.server', { status: r.status }) }); return; }
    $('melding').hidden = true;
    toonSturing(d);
  }
  $('sturing-strategie').addEventListener('change', e => zetSturing({ strategie: e.target.value }));
  $('sturing-opheffen').addEventListener('click', () => zetSturing({ override: null }));
  document.querySelectorAll('[data-override]').forEach(b => b.addEventListener('click', () =>
    zetSturing({ override: { actie: b.dataset.override, tot: new Date(Date.now() + Number($('sturing-duur').value) * 60000).toISOString() } })));

  // ---------- tabs en verversen ----------
  const LADERS = { start: () => window.Start.laad(), overzicht: () => window.Overzicht.laad(), nu: async () => { await laadNu(); await laadSturing().catch(() => {}); }, dag: laadDag, week: async () => { await laadWeek(); toonLeren(await haal('/api/model')); await window.AiDelen.laad().catch(() => {}); }, instellingen: laadInstellingen,
    status: async () => { await laadControles(); toonModel(await haal('/api/model')); await laadSchaduw().catch(() => {}); } };
  let actief = 'overzicht';
  async function toon(tab) {
    actief = tab;
    document.querySelectorAll('.tabs button').forEach(b => b.setAttribute('aria-selected', String(b.dataset.tab === tab)));
    // on a phone the tabs are one scrolling row: keep the chosen one in sight
    const gekozen = document.querySelector('.tabs button[aria-selected="true"]');
    if (gekozen && gekozen.scrollIntoView) gekozen.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    document.querySelectorAll('.tab').forEach(s => { s.hidden = s.id !== 'tab-' + tab; });
    history.replaceState(null, '', '#' + tab + (tab === 'dag' ? '=' + dagGekozen : ''));
    try {
      if (tab !== 'nu') zetStatus(await haal('/api/nu'));
      await LADERS[tab]();
    } catch (e) {
      const m = $('melding'); m.hidden = false; m.textContent = t('fout.ophalen', { fout: e.message });
    }
  }
  document.querySelectorAll('.tabs button').forEach(b => b.addEventListener('click', () => toon(b.dataset.tab)));
  const schuif = n => { const d = new Date(dagGekozen + 'T12:00:00Z'); d.setUTCDate(d.getUTCDate() + n); dagGekozen = d.toISOString().slice(0, 10); toon('dag'); };
  $('dag-terug').addEventListener('click', () => schuif(-1));
  $('dag-vooruit').addEventListener('click', () => schuif(1));
  $('dag-vandaag').addEventListener('click', () => { dagGekozen = vandaagLokaal(); toon('dag'); });
  $('dag-datum').addEventListener('change', e => { if (e.target.value) { dagGekozen = e.target.value; toon('dag'); } });

  const uitAdres = () => {
    const [h, arg] = location.hash.slice(1).split('=');
    if (h === 'dag' && /^\d{4}-\d{2}-\d{2}$/.test(arg || '')) dagGekozen = arg;
    return LADERS[h === 'model' ? 'status' : h] ? (h === 'model' ? 'status' : h) : 'overzicht';
  };
  window.addEventListener('hashchange', () => { const h = uitAdres(); if (h !== actief || h === 'dag') toon(h); });
  // a fresh installation (no profile saved, script never seen) opens on the setup, others on the address or Overzicht
  async function eersteTab() {
    if (location.hash) return uitAdres();
    try { if ((await haal('/api/wizard')).tonen) return 'start'; } catch (e) { /* not answered: decide as below */ }
    try {
      const lijst = (await haal('/api/status')).controles || [];
      const s = id => (lijst.find(c => c.id === id) || {}).staat;
      if (s('profiel') !== 'ok' && s('script') !== 'ok') return 'start';
    } catch (e) { /* fall through to the default tab */ }
    return uitAdres();
  }
  eersteTab().then(toon);
  // not under a form: a refresh would throw away what is typed (Start: only once the bridge form was touched or a test ran)
  // start.js decides (it may have failed to load: then at least never the settings form)
  const magVerversen = tab => (window.Start && typeof window.Start.magVerversen === 'function' ? window.Start.magVerversen(tab) : tab !== 'instellingen');
  setInterval(() => { if (!document.hidden && magVerversen(actief)) toon(actief); }, 60000);
})();
