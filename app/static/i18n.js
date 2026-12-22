/* Language support: loads the string catalogue, offers t(key, vars) and then starts the dashboard scripts.
   The language is the one stored by the switch in the header, else the browser's, else Dutch.
   Texts that the server itself produces (a reason of the weekly review, a name of a setting) stay as they are. */
(function () {
  'use strict';
  const TALEN = { nl: 'Nederlands', en: 'English' };
  const LOCALES = { nl: 'nl-NL', en: 'en-GB' };
  let opgeslagen = null;
  try { opgeslagen = localStorage.getItem('taal'); } catch (e) { /* storage blocked: use the browser language */ }
  const taal = TALEN[opgeslagen] ? opgeslagen : ((navigator.language || 'nl').toLowerCase().startsWith('nl') ? 'nl' : 'en');
  let tekst = {};

  const t = (sleutel, waarden) => {
    const s = tekst[sleutel] != null ? tekst[sleutel] : sleutel;
    return waarden ? s.replace(/\{(\w+)\}/g, (m, k) => (waarden[k] != null ? waarden[k] : m)) : s;
  };
  const toepassen = () => {
    document.documentElement.lang = taal;
    document.title = t('app.titel');
    for (const [attr, doel] of [['data-i18n', 'textContent'], ['data-i18n-aria', 'aria-label'], ['data-i18n-title', 'title']]) {
      document.querySelectorAll('[' + attr + ']').forEach(e => {
        const w = t(e.getAttribute(attr));
        if (doel === 'textContent') e.textContent = w; else e.setAttribute(doel, w);
      });
    }
    const kies = document.getElementById('taal');
    if (kies) {
      kies.replaceChildren(...Object.keys(TALEN).map(k => Object.assign(document.createElement('option'), { value: k, textContent: TALEN[k], selected: k === taal })));
      kies.addEventListener('change', () => { try { localStorage.setItem('taal', kies.value); } catch (e) { /* ignore */ } location.reload(); });
    }
  };
  const catalogus = async code => { const r = await fetch('i18n/' + code + '.json'); if (!r.ok) throw new Error(code); return r.json(); };
  const laad = src => new Promise((klaar, mis) => { const s = document.createElement('script'); s.src = src; s.onload = klaar; s.onerror = mis; document.body.appendChild(s); });

  window.I18N = { taal, locale: LOCALES[taal], t };
  (async () => {
    try {
      tekst = await catalogus('nl');                     // Dutch is complete and serves as the fallback
      if (taal !== 'nl') tekst = Object.assign({}, tekst, await catalogus(taal));
    } catch (e) { /* without a catalogue the keys are shown */ }
    toepassen();
    await laad('grafiek.js');
    await laad('bridge-tools.js');
    await laad('start.js');
    await laad('wizard.js');
    await laad('ai.js');
    await laad('overzicht.js');
    await laad('app.js');
  })();
})();
