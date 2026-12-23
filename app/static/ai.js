/* The card "What do you share with the AI?" on the Week tab: one tick per item, saved at once, and a view of exactly what
   the weekly review would send. The server decides what goes along (/api/ai); this card only shows it. */
(function () {
  'use strict';
  const { t } = window.I18N;
  const $ = id => document.getElementById(id);
  const el = (tag, props, ...kids) => { const e = Object.assign(document.createElement(tag), props || {}); e.append(...kids); return e; };
  let vakjes = [];      // [item, checkbox]
  let beurt = 0;        // only the answer to the last click counts

  async function haal(pad) {
    const r = await fetch(pad, { cache: 'no-store' });
    if (!r.ok) throw new Error(t('fout.server', { status: r.status }));
    return r.json();
  }

  function toon(d) {
    const deelt = d.delen.some(x => x.mee);
    $('ai-sub').textContent = d.claude ? d.model : t('ai.geen_sleutel');
    $('ai-tekst').textContent = [t(d.claude ? 'ai.uitleg' : 'ai.uitleg_geen_sleutel'), t('ai.regel'), d.homey_leert ? t('ai.homey') : '',
      deelt ? '' : t('ai.niets_gedeeld'), d.kan_wijzigen ? '' : t('ai.alleen_lezen')].filter(Boolean).join(' ');
    const had = (vakjes.find(([, v]) => v === document.activeElement) || [])[0];
    vakjes = d.delen.map(x => [x.id, el('input', { type: 'checkbox', checked: x.aan, disabled: !d.kan_wijzigen, onchange: e => zet({ [x.id]: e.target.checked }) })]);
    $('ai-delen').replaceChildren(...d.delen.map((x, i) => {
      const uitleg = el('span', {}, el('strong', { textContent: t('ai.deel.' + x.id) }), el('span', { className: 'kaart-sub', textContent: t('ai.wat.' + x.id) }));
      // ticked, but held back because it would give away something that is not shared
      if (deelt && x.aan && !x.mee) uitleg.append(el('span', { className: 'ai-niet-mee', textContent: t('ai.gaat_niet_mee', { nodig: x.nodig.map(n => t('ai.deel.' + n)).join(', ') }) }));
      return el('label', { className: 'vinkje' }, vakjes[i][1], uitleg);
    }));
    const terug = vakjes.find(([id]) => id === had);
    if (terug) terug[1].focus();     // the list is made anew: keep the keyboard where it was
    $('ai-alles').disabled = $('ai-niets').disabled = !d.kan_wijzigen;
  }

  async function keuzes() {
    const mijn = beurt, d = await haal('/api/ai');
    if (mijn === beurt) toon(d);     // not over a click made meanwhile
  }

  async function laad() {
    await keuzes();
    await voorbeeld();               // an open view never lags behind the ticks
  }

  async function voorbeeld() {
    const vak = $('ai-voorbeeld'), mijn = beurt;
    if (vak.hidden) return;
    let tekst;
    try {
      const v = (await haal('/api/ai/voorbeeld')).voorbeeld;
      tekst = v ? v.opdracht + '\n\n' + JSON.stringify(v.gegevens, null, 2) : t('ai.niets_verstuurd');
    } catch (e) { tekst = t('fout.ophalen', { fout: e.message }); }
    if (mijn === beurt && vak.textContent !== tekst) vak.textContent = tekst;     // the same text keeps its scroll position
  }

  async function zet(delen) {
    const mijn = ++beurt;
    let fout = '';
    $('ai-status').textContent = '';
    $('ai-voorbeeld').textContent = t('ai.bezig');
    try {
      const r = await fetch('/api/ai', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Laadplanner': '1' }, body: JSON.stringify({ delen }) });
      if (!r.ok) fout = (await r.json().catch(() => ({}))).fout || t('fout.server', { status: r.status });
    } catch (e) { fout = e.message; }
    if (mijn !== beurt) return;
    await keuzes().catch(() => {});  // after an error the ticks show again what is really stored
    if (mijn !== beurt) return;
    $('ai-status').textContent = fout ? t('ai.mislukt', { fout }) : t('ai.opgeslagen');
    await voorbeeld();               // last: it waits for the weather
  }

  const alles = aan => zet(Object.fromEntries(vakjes.map(([id]) => [id, aan])));
  $('ai-alles').addEventListener('click', () => alles(true));
  $('ai-niets').addEventListener('click', () => alles(false));
  $('ai-bekijk').addEventListener('click', () => {
    const vak = $('ai-voorbeeld'), open = vak.hidden;
    vak.hidden = !open;
    $('ai-bekijk').setAttribute('aria-expanded', String(open));
    $('ai-bekijk').textContent = t(open ? 'ai.verberg' : 'ai.bekijk');
    vak.textContent = t('ai.bezig');
    voorbeeld();
  });

  window.AiDelen = { laad };
})();
