/* Runs the card "What do you share with the AI?" (ai.js) in a fake browser.   Run: node tests/static/test_ai.js */
'use strict';
const path = require('path');
const assert = require('assert');
const { browser, load } = require('./fakedom');

const tests = [];
const test = (name, fn) => tests.push([name, fn]);
const NEEDS = { kosten: ['verbruik', 'opwek', 'prijzen'] };

async function open(o = {}) {
  const b = browser();
  const s = b.server = { aan: { verbruik: true, opwek: true, kosten: true, weer: true, prijzen: true }, weiger: false };
  const view = () => {
    const mee = id => s.aan[id] && (NEEDS[id] || []).every(n => s.aan[n]) && (s.aan.verbruik || s.aan.opwek);
    return { claude: o.claude !== false, model: 'claude-test', kan_wijzigen: o.kan !== false, homey_leert: Boolean(o.homey),
      delen: Object.keys(s.aan).map(id => ({ id, aan: s.aan[id], mee: mee(id), nodig: NEEDS[id] || [] })) };
  };
  Object.assign(b.routes, {
    'GET /api/ai': () => ({ json: view() }),
    'POST /api/ai': body => { if (s.weiger) return { status: 400, json: { fout: 'nee' } }; Object.assign(s.aan, body.delen); return { json: view() }; },
    'GET /api/ai/voorbeeld': () => ({ json: { voorbeeld: s.aan.verbruik || s.aan.opwek ? { opdracht: 'OPDRACHT', gegevens: { ...s.aan } } : null } }),
  });
  for (const id of ['ai-sub', 'ai-tekst', 'ai-delen', 'ai-status', 'ai-voorbeeld']) b.document.body.append(Object.assign(b.document.createElement('div'), { id }));
  for (const id of ['ai-alles', 'ai-niets', 'ai-bekijk']) b.document.body.append(Object.assign(b.document.createElement('button'), { id }));
  b.id = id => b.document.getElementById(id);
  b.id('ai-voorbeeld').hidden = true;
  load(b, path.join(__dirname, '..', '..', 'app', 'static', 'ai.js'));
  await b.window.AiDelen.laad();
  b.vak = i => b.id('ai-delen').find('input')[i];
  b.vink = async (i, aan) => { const v = b.vak(i); v.focus(); v.checked = aan; v.onchange({ target: v }); await b.flush(); };
  b.klik = async id => { b.id(id).click(); await b.flush(); };
  return b;
}

test('a tick is saved at once, only that item, and keeps the keyboard focus', async () => {
  const b = await open();
  await b.vink(3, false);
  assert.deepStrictEqual(b.calls.find(c => c.method === 'POST').body, { delen: { weer: false } });
  assert.strictEqual(b.vak(3).checked, false);
  assert.strictEqual(b.document.activeElement, b.vak(3));
  assert.strictEqual(b.id('ai-status').textContent, 'ai.opgeslagen');
});

test('costs say why they are held back', async () => {
  const b = await open();
  assert.strictEqual(b.document.body.find('.ai-niet-mee').length, 0);
  await b.vink(1, false);
  assert.strictEqual(b.document.body.find('.ai-niet-mee').length, 1);
  assert.strictEqual(b.vak(2).checked, true);
});

test('the view shows what is sent and follows a change', async () => {
  const b = await open();
  assert.ok(!b.calls.some(c => c.url === '/api/ai/voorbeeld'));
  await b.klik('ai-bekijk');
  assert.ok(b.id('ai-voorbeeld').textContent.includes('"weer": true'));
  await b.vink(3, false);
  assert.ok(b.id('ai-voorbeeld').textContent.includes('"weer": false'));
  await b.klik('ai-niets');
  assert.strictEqual(b.id('ai-voorbeeld').textContent, 'ai.niets_verstuurd');
  assert.ok(b.id('ai-tekst').textContent.includes('ai.niets_gedeeld'));
  await b.klik('ai-bekijk');
  assert.strictEqual(b.id('ai-voorbeeld').hidden, true);
  await b.klik('ai-alles');
  assert.ok(Object.values(b.server.aan).every(Boolean));
});

test('saved is said before the view is there, and the view loads also when the choices cannot be read again', async () => {
  const b = await open();
  await b.klik('ai-bekijk');
  let klaar;
  const echt = b.routes['GET /api/ai/voorbeeld'];
  b.routes['GET /api/ai/voorbeeld'] = () => { klaar = b.id('ai-status').textContent; return echt(); };
  b.routes['GET /api/ai'] = () => ({ status: 502, json: {} });
  await b.vink(3, false);
  assert.strictEqual(klaar, 'ai.opgeslagen');
  assert.ok(b.id('ai-voorbeeld').textContent.includes('"weer": false'));
});

test('an open view follows a change made on another device', async () => {
  const b = await open();
  await b.klik('ai-bekijk');
  b.server.aan.weer = false;
  await b.window.AiDelen.laad();
  assert.ok(b.id('ai-voorbeeld').textContent.includes('"weer": false'));
});

test('a refused change puts the tick back and says so', async () => {
  const b = await open();
  b.server.weiger = true;
  await b.vink(0, false);
  assert.strictEqual(b.vak(0).checked, true);
  assert.ok(b.id('ai-status').textContent.startsWith('ai.mislukt'));
});

test('without a password nothing can be changed; without a key it says nothing is sent', async () => {
  const b = await open({ kan: false, claude: false, homey: true });
  assert.ok(b.id('ai-tekst').textContent.includes('ai.homey'));
  assert.ok(b.vak(0).disabled && b.id('ai-alles').disabled && b.id('ai-niets').disabled && !b.id('ai-bekijk').disabled);
  assert.ok(b.id('ai-tekst').textContent.includes('ai.uitleg_geen_sleutel'));
  assert.strictEqual(b.id('ai-sub').textContent, 'ai.geen_sleutel');
});

(async () => {
  let ok = 0;
  for (const [name, fn] of tests) {
    try { await fn(); ok += 1; } catch (e) { console.log('FAIL ' + name + '\n  ' + (e && e.stack || e)); }
  }
  console.log(ok + '/' + tests.length + ' passed');
  process.exit(ok === tests.length ? 0 : 1);
})();
