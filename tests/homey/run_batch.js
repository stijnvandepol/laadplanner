// Runs many safety inputs (a JSON list on stdin, the "input" of a shared case each) through the Homey script and prints
// the commands per input. Used by tests/test_fuse_random.py to compare the script with app/bridge/safety.py.
const { runCase } = require('./run_cases');

(async () => {
  const inputs = JSON.parse(require('fs').readFileSync(0, 'utf8'));
  const log = console.log;
  console.log = () => {};
  const out = [];
  for (const input of inputs) out.push((await runCase({ input })).commands);
  log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
