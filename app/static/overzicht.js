/* Overzicht tab: the glance screen for phones. What the batteries do now, today's result, whether everything works,
   and the statistics of the last week and month. Loaded by i18n.js before app.js; app.js calls Overzicht.laad()
   when the tab opens and every minute while it stays open and the page is visible.
   All texts from the server (the reason of the plan, battery names) go in through textContent only. */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const { t, locale } = window.I18N;
  const TZ = 'Europe/Amsterdam';
  const NS = 'http://www.w3.org/2000/svg';
  const nl = (v, d) => Number(v).toLocaleString(locale, { minimumFractionDigits: d, maximumFractionDigits: d });
  const eur = v => v == null ? '-' : '€ ' + nl(v, 2);
  const kwh = v => v == null ? '-' : nl(v, 1) + ' kWh';
  const watt = v => nl(Math.round(Math.abs(v)), 0) + ' W';
  const pct = v => v == null ? '-' : nl(v, 0) + '%';
  const fTijd = new Intl.DateTimeFormat(locale, { timeZone: TZ, hour: '2-digit', minute: '2-digit' });
  const fDagTijd = new Intl.DateTimeFormat(locale, { timeZone: TZ, weekday: 'long', hour: '2-digit', minute: '2-digit' });
  const fDatum = new Intl.DateTimeFormat(locale, { timeZone: 'UTC', weekday: 'short', day: 'numeric', month: 'short' });
  const lokaleDag = ms => new Date(ms).toLocaleDateString('sv-SE', { timeZone: TZ });
  const haal = async pad => { const r = await fetch(pad, { cache: 'no-store' }); if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); };

  const el = (soort, eigenschappen, ...kinderen) => {
    const e = document.createElement(soort);
    for (const [k, v] of Object.entries(eigenschappen || {})) {
      if (k.startsWith('aria-') || k === 'role' || k === 'href') e.setAttribute(k, v); else e[k] = v;
    }
    e.append(...kinderen.filter(k => k != null));
    if (soort === 'a') e.addEventListener('click', () => window.scrollTo(0, 0));  // the other tab opens at its top
    return e;
  };

  // the action of the plan: colour as in the plan chart, a small battery icon, a headline and a plain explanation
  const ACTIES = {
    LADEN: { kleur: 'var(--s1)', icoon: 'M10 4 6 10h3l-1 5 4-6H9z' },
    ONTLADEN: { kleur: 'var(--s2)', icoon: 'M9 5v7m-3-3 3 3 3-3' },
    VERKOPEN: { kleur: 'var(--s3)', icoon: 'M9 5v7m-3-3 3 3 3-3' },
    AUTO: { kleur: 'var(--s2)', icoon: 'M6 8h6M6 11h6' },
    VASTHOUDEN: { kleur: 'var(--neutraal)', icoon: 'M7.5 6v6m3-6v6' },
  };
  function accuIcoon(actie) {
    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '0 0 20 18');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('class', 'ov-icoon');
    const pad = (d, extra) => { const p = document.createElementNS(NS, 'path'); p.setAttribute('d', d); for (const k in extra) p.setAttribute(k, extra[k]); svg.appendChild(p); };
    pad('M2.5 3.5h13a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-13a1 1 0 0 1-1-1v-9a1 1 0 0 1 1-1zM17.5 7v4', { fill: 'none', stroke: 'currentColor', 'stroke-width': '1.5', 'stroke-linecap': 'round' });
    const a = ACTIES[actie];
    if (a) pad(a.icoon, actie === 'LADEN' ? { fill: 'currentColor' } : { fill: 'none', stroke: 'currentColor', 'stroke-width': '1.6', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' });
    return svg;
  }

  // 'YYYY-MM-DDTHH:MM' in UTC to a local time; with the weekday when it is not today
  const tijdTekst = s => {
    const ms = Date.parse(s + ':00Z');
    if (isNaN(ms)) return null;
    return lokaleDag(ms) === lokaleDag(Date.now()) ? fTijd.format(new Date(ms)) : fDagTijd.format(new Date(ms));
  };
  const leeftijd = min => min < 90 ? t('overzicht.min', { n: Math.max(0, Math.round(min)) })
    : min < 48 * 60 ? t('overzicht.uur', { n: Math.round(min / 60) }) : t('overzicht.dagen', { n: Math.round(min / 1440) });

  // ---------- what to show: pure decisions, tested under node (tests/test_glance_ui.py) ----------
  // 'nooit' = nothing ever received, 'oud' = data too old, 'actie' = a known current action, 'geen_plan' = none for now
  function soort(d) {
    const act = (d && d.actueel) || {}, ts = (d && d.toestand) || {};
    if (act.minuten == null) return 'nooit';
    if (act.oud) return 'oud';
    return ACTIES[ts.actie] ? 'actie' : 'geen_plan';
  }
  // the line under a battery: no live-looking power while the data is old
  function accuRegel(a, oud) {
    if (a.soc == null) return t('overzicht.geen_meting');
    if (oud) return t('overzicht.laatst_gemeten');
    return a.richting === 'laden' ? t('nu.laadt', { w: watt(a.w) }) : a.richting === 'ontladen' ? t('nu.levert', { w: watt(a.w) })
      : a.richting === 'stil' ? t('nu.stil') : '';
  }
  // a fresh install never received anything, so the script check fails: that is waiting, not a breakdown
  function gezondStaat(d) {
    const g = (d && d.gezondheid) || {}, eerste = g.eerste;
    const opzetten = !!eerste && eerste.id === 'script' && ((d && d.actueel) || {}).minuten == null;
    return { staat: opzetten ? 'wacht' : (GEZOND[g.staat] ? g.staat : 'wacht'), opzetten };
  }

  // ---------- 1. state ----------
  function toestandKaart(d) {
    const ts = d.toestand || {}, act = d.actueel || {};
    const enkel = d.accus_totaal === 1;
    const s = soort(d);
    const bekend = ACTIES[ts.actie] ? ts.actie : null;
    const nooit = s === 'nooit';
    const oud = s === 'oud';
    const actieWoord = bekend ? t('overzicht.actie.' + bekend) : null;
    // without a plan row for this quarter (zero-on-the-meter strategy) there is no 'end of the plan' to speak of
    const tot = ts.tot ? t('overzicht.tot', { tijd: tijdTekst(ts.tot) || ts.tot }) : ts.plan === false ? null : t('overzicht.tot_einde');

    let kop, regels = [];
    if (nooit) {
      kop = t('overzicht.geen_gegevens');
      regels.push(el('p', { className: 'ov-uitleg', textContent: t('overzicht.geen_gegevens_uitleg') }),
        el('p', {}, el('a', { className: 'knop ov-link', href: '#start', textContent: t('overzicht.naar_start') })));
    } else if (oud) {
      kop = t('overzicht.oud_kop');
      regels.push(el('p', { className: 'ov-banner', textContent: t('overzicht.oud', { tijd: leeftijd(act.minuten) }) }));
      if (actieWoord) regels.push(el('p', { className: 'ov-uitleg', textContent: t('overzicht.oud_plan', { actie: actieWoord, tot: tot || t('overzicht.tot_einde') }) }));
    } else if (actieWoord) {
      kop = ts.handmatig ? t('overzicht.handmatig', { actie: actieWoord }) : actieWoord;
      if (tot) regels.push(el('p', { className: 'ov-tot', textContent: tot }));
      regels.push(el('p', { className: 'ov-uitleg', textContent: t('overzicht.betekent.' + bekend + (enkel ? '_1' : '')) }));
      // the reason belongs to the plan; with a manual override it would explain something else
      if (ts.reden && !ts.handmatig) regels.push(el('p', { className: 'ov-reden', textContent: ts.reden }));
    } else {
      kop = t('overzicht.geen_plan');
      regels.push(el('p', { className: 'ov-uitleg', textContent: t('overzicht.geen_plan_uitleg') }));
    }
    const kaart = el('section', { className: 'kaart ov-toestand', 'aria-labelledby': 'ov-kop' },
      el('div', { className: 'ov-toestand-kop' }, accuIcoon(nooit || oud ? null : bekend), el('h2', { id: 'ov-kop', textContent: kop })),
      ...regels);
    kaart.style.setProperty('--ov-kleur', !nooit && !oud && bekend ? ACTIES[bekend].kleur : 'var(--neutraal)');
    return kaart;
  }

  // ---------- 2. batteries ----------
  function balk(soc) {
    const b = el('div', { className: 'ov-balk', 'aria-hidden': 'true' }, el('span'));
    b.firstChild.style.width = soc == null ? '0' : Math.max(1, Math.min(100, soc)) + '%';
    return b;
  }
  function accuKaart(d) {
    const accus = (d.accus || []).slice().sort((a, b) => String(a.naam).localeCompare(String(b.naam), locale));
    const oud = soort(d) === 'oud';
    const kaart = el('section', { className: 'kaart', 'aria-labelledby': 'ov-accus-kop' },
      el('div', { className: 'kaart-kop' }, el('h2', { id: 'ov-accus-kop', textContent: t('overzicht.accus') })));
    if (!accus.length) { kaart.append(el('p', { className: 'tekst', textContent: t('overzicht.geen_accus') })); return kaart; }
    const rij = (naam, soc, sub, cls) => el('div', { className: 'ov-accu' + (cls ? ' ' + cls : '') },
      el('div', { className: 'ov-accu-rij' }, el('span', { className: 'ov-accu-naam', textContent: naam }), el('span', { className: 'ov-accu-soc', textContent: pct(soc) })),
      balk(soc), el('div', { className: 'kaart-sub', textContent: sub }));
    for (const a of accus) kaart.append(rij(a.naam, a.soc, accuRegel(a, oud)));
    if (accus.length > 1) {
      const deel = d.accus_gemeten < d.accus_totaal ? t('overzicht.deels', { n: d.accus_gemeten, van: d.accus_totaal }) : t('overzicht.samen_sub');
      kaart.append(rij(t('overzicht.samen'), d.totaal_soc, deel, 'ov-samen'));
    }
    return kaart;
  }

  // ---------- 3. today ----------
  function vandaagKaart(d, vandaagRij) {
    const v = d.vandaag || {};
    const enkel = d.accus_totaal === 1;
    const kaart = el('section', { className: 'kaart', 'aria-labelledby': 'ov-vandaag-kop' },
      el('div', { className: 'kaart-kop' }, el('h2', { id: 'ov-vandaag-kop', textContent: t('overzicht.vandaag') }),
        v.kwartieren ? el('span', { className: 'kaart-sub', textContent: t('overzicht.kwartieren', { n: v.kwartieren }) }) : null));
    if (v.besparing == null) {
      kaart.append(el('p', { className: 'ov-groot ov-stil', textContent: t('overzicht.nog_geen_meting') }));
    } else {
      const negatief = v.besparing < 0;
      kaart.append(el('p', { className: 'ov-groot' + (negatief ? ' ov-negatief' : '') },
        negatief ? t('overzicht.kostte' + (enkel ? '_1' : ''), { bedrag: eur(-v.besparing) }) : t('overzicht.bespaard', { bedrag: eur(v.besparing) })));
      if (v.zonder_accu != null && v.kosten != null)
        kaart.append(el('p', { className: 'tekst', textContent: t('overzicht.zonder_nu', { zonder: eur(v.zonder_accu), nu: eur(v.kosten) }) }));
    }
    const r = vandaagRij || {};
    kaart.append(el('dl', { className: 'ov-net' },
      el('div', {}, el('dt', { textContent: t('overzicht.van_net') }), el('dd', { textContent: kwh(r.afname_kwh) })),
      el('div', {}, el('dt', { textContent: t('overzicht.naar_net') }), el('dd', { textContent: kwh(r.teruglevering_kwh) }))));
    return kaart;
  }

  // ---------- 4. health ----------
  const GEZOND = { ok: 'var(--goed)', waarschuwing: 'var(--waarschuwing)', fout: 'var(--kritiek)', wacht: 'var(--neutraal)' };
  function gezondKaart(d) {
    const g = d.gezondheid || {}, eerste = g.eerste;
    const { staat, opzetten } = gezondStaat(d);
    const punt = el('span', { className: 'ov-punt', 'aria-hidden': 'true' });
    punt.style.background = GEZOND[staat];
    const kaart = el('section', { className: 'kaart', 'aria-labelledby': 'ov-gezond-kop' },
      el('div', { className: 'kaart-kop' }, el('h2', { id: 'ov-gezond-kop', textContent: t('overzicht.gezondheid') })),
      el('p', { className: 'ov-gezond' }, punt, el('span', { textContent: t('overzicht.staat.' + staat) })));
    if (opzetten) {
      // the state card above already links to Start
      kaart.append(el('p', { className: 'tekst', textContent: t('overzicht.opzetten') }));
      return kaart;
    }
    if (eerste) {
      const meer = g.aantal_open > 1 ? ' ' + t('overzicht.meer_open', { n: g.aantal_open - 1 }) : '';
      kaart.append(el('p', { className: 'tekst', textContent: t('overzicht.open.' + eerste.id) + meer }));
    }
    kaart.append(el('p', {}, el('a', { className: 'knop ov-link', href: '#status', textContent: t('overzicht.naar_status') })));
    return kaart;
  }

  // ---------- 5. statistics ----------
  function cijfersKaart(c) {
    const kaart = el('section', { className: 'kaart', 'aria-labelledby': 'ov-cijfers-kop' },
      el('div', { className: 'kaart-kop' }, el('h2', { id: 'ov-cijfers-kop', textContent: t('overzicht.cijfers') }),
        el('span', { className: 'kaart-sub', textContent: t('overzicht.cijfers_sub') })));
    if (!c) { kaart.append(el('p', { className: 'tekst', textContent: t('overzicht.cijfers_fout') })); return kaart; }
    const w = (c.totalen || {}).week || {}, m = (c.totalen || {}).maand || {};
    const kolom = x => el('th', { scope: 'col', className: 'getal' }, t('overzicht.laatste', { n: x.venster_dagen || '-' }),
      el('small', { textContent: t('overzicht.volledig', { n: x.dagen || 0 }) }));
    const getal = (v, fmt) => el('td', { className: 'getal', textContent: v == null ? '-' : fmt(v) });
    // the help line gets a row of its own, so it can use the full width of a phone
    const regel = (sleutel, a, b, fmt) => [
      el('tr', { className: 'ov-waarde' }, el('th', { scope: 'row', textContent: t('overzicht.' + sleutel) }), getal(a, fmt), getal(b, fmt)),
      el('tr', { className: 'ov-hulp' }, el('td', { colSpan: 3, textContent: t('overzicht.' + sleutel + '_uitleg') }))];
    const cycli = v => nl(v, 1);
    kaart.append(el('div', { className: 'tabel-wrap' }, el('table', { className: 'ov-cijfers' },
      el('thead', {}, el('tr', {}, el('td'), kolom(w), kolom(m))),
      el('tbody', {},
        ...regel('t_bespaard', w.besparing, m.besparing, eur),
        ...regel('t_eigen', w.eigen_verbruik_pct, m.eigen_verbruik_pct, pct),
        ...regel('t_cycli', w.cycli, m.cycli, cycli)))));

    // savings of the last 14 calendar days; a day without a score has no bar
    const dagen = c.dagen || [];
    const per = Object.fromEntries(dagen.map(r => [r.dag, r]));
    const eind = Date.parse(((m.tot || lokaleDag(Date.now())) + 'T12:00:00Z'));
    const reeks = [];
    for (let i = 13; i >= 0; i--) reeks.push(new Date(eind - i * 86400000).toISOString().slice(0, 10));
    const stap = Math.max(1, Math.ceil(14 / Math.max(1, Math.floor((Math.min(window.innerWidth, 1100) - 120) / 34))));
    const grafiek = el('div', { className: 'grafiek' });
    kaart.append(el('h3', { textContent: t('overzicht.grafiek_kop') }), grafiek);
    window.Grafiek.staaf(grafiek, {
      titel: t('overzicht.grafiek_kop'), kolomNaam: t('week.dag'), hoogte: 170, leeg: t('overzicht.grafiek_leeg'),
      categorieen: reeks.map((k, i) => ((13 - i) % stap === 0 ? String(Number(k.slice(8))) : '')),
      tipKop: reeks.map(k => fDatum.format(new Date(k + 'T12:00:00Z')) + (per[k] && !per[k].volledig ? ' ' + t('overzicht.onvolledig') : '')),
      fmt: eur, asFmt: x => nl(x, 2),
      series: [{ naam: t('overzicht.t_bespaard'), kleur: 'var(--s1)', kleurVan: x => x >= 0 ? 'var(--s1)' : 'var(--kritiek)',
        waarden: reeks.map(k => (per[k] ? per[k].besparing : null)) }],
    });

    // forecast accuracy over the complete days: mean absolute error, so 'off by N%'
    const vol = dagen.filter(r => r.volledig && r.verbruik_fout_pct != null).map(r => Math.abs(r.verbruik_fout_pct));
    const verbruik = vol.length ? vol.reduce((a, b) => a + b, 0) / vol.length : null;
    const zon = c.zon_gemiddelde_fout_pct;
    kaart.append(el('h3', { textContent: t('overzicht.voorspelling') }),
      el('p', { className: 'tekst' }, zon == null && verbruik == null ? t('overzicht.voorspelling_leeg')
        : [zon != null ? t('overzicht.zon_ernaast', { pct: nl(zon, 0) }) : null,
          verbruik != null ? t('overzicht.verbruik_ernaast', { pct: nl(verbruik, 0) }) : null].filter(Boolean).join(' ')),
      el('p', { className: 'kaart-sub', textContent: t('overzicht.voorspelling_uitleg') }));
    return kaart;
  }

  // one fetch at a time: a tick that comes while one is running gets the running one
  let bezig = null, bijgewerkt = 0;
  function laad() {
    if (!bezig) bezig = haalEnToon().finally(() => { bezig = null; });
    return bezig;
  }
  async function haalEnToon() {
    const [o, c] = await Promise.allSettled([haal('/api/overzicht'), haal('/api/cijfers')]);
    const houder = $('overzicht');
    if (o.status !== 'fulfilled') {
      // keep what is on screen, but say in words that it is no longer current
      if (houder.firstChild) {
        let m = $('ov-verouderd');
        if (!m) { m = el('p', { id: 'ov-verouderd', className: 'ov-banner' }); houder.prepend(m); }
        m.textContent = t('overzicht.verouderd', { tijd: fTijd.format(new Date(bijgewerkt)) });
      }
      throw o.reason;
    }
    const d = o.value, cijfers = c.status === 'fulfilled' ? c.value : null;
    const vandaag = cijfers && (cijfers.dagen || []).find(r => r.dag === lokaleDag(Date.now()));
    houder.replaceChildren(toestandKaart(d), accuKaart(d), vandaagKaart(d, vandaag), gezondKaart(d), cijfersKaart(cijfers));
    bijgewerkt = Date.now();
  }
  // back on the page after a while: refresh at once instead of waiting for the next minute
  document.addEventListener('visibilitychange', () => {
    const tab = $('tab-overzicht');
    if (document.visibilityState === 'visible' && tab && !tab.hidden && Date.now() - bijgewerkt > 60000) laad().catch(() => {});
  });

  // the verdict banner at the top of the Status tab: same four states and wording as the health card above
  function statusBanner(d) {
    const g = (d && d.gezondheid) || {}, eerste = g.eerste;
    const { staat, opzetten } = gezondStaat(d);
    const punt = el('span', { className: 'ov-punt', 'aria-hidden': 'true' });
    punt.style.background = GEZOND[staat];
    const banner = el('div', { className: 'status-banner status-' + staat, role: 'status' },
      el('p', { className: 'ov-gezond' }, punt, el('span', { textContent: t('overzicht.staat.' + staat) })));
    if (opzetten) {
      banner.append(el('p', { className: 'tekst', textContent: t('overzicht.opzetten') }));
    } else if (eerste) {
      const meer = g.aantal_open > 1 ? ' ' + t('status.meer_open', { n: g.aantal_open - 1 }) : '';
      banner.append(el('p', { className: 'tekst', textContent: t('overzicht.open.' + eerste.id) + meer }));
    }
    return banner;
  }

  window.Overzicht = { laad, soort, accuRegel, gezondStaat, statusBanner };
})();
