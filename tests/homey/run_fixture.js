// Runs the Homey link for one planner test case against a real container and prints the flow cards as JSON.
// Usage: node run_fixture.js <container url> <fixture file>
const fs = require('fs');
const { runLink } = require('./harness');

(async () => {
  const [url, file] = process.argv.slice(2);
  const input = JSON.parse(fs.readFileSync(file, 'utf8')).invoer;
  const result = await runLink({ url, devices: input.apparaten, store: { laadplan_actie: input.globals.laadplan_actie || {} }, fetch, nowMs: Date.parse(input.nu), nativeAuto: true });
  console.log(JSON.stringify({ summary: result.summary, cards: result.cards.filter(c => c.id.includes('marstek')), store: result.store }));
})().catch(e => { console.error(e); process.exit(1); });
