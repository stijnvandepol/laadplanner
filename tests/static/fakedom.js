/* A tiny fake browser for running the dashboard scripts under node: elements, events, a manual clock with timers and
   a scripted fetch. Only what bridge-tools.js and start.js use. */
'use strict';

class El {
  constructor(tag, doc) {
    this.tagName = tag.toUpperCase();
    this.doc = doc;
    this.children = [];
    this.parent = null;
    this.attrs = {};
    this.listeners = {};
    this.ownText = '';
    this.hidden = false;
    this.className = '';
    this.style = {};
    this._value = '';
  }
  get value() {
    if (this.tagName !== 'SELECT') return this._value;
    if (this._picked !== undefined) return this._picked;
    const opts = this.all().filter(e => e.tagName === 'OPTION');
    const sel = opts.filter(o => o.selected).pop() || opts[0];
    return sel ? sel._value : '';
  }
  // as a browser: a number input drops a value that is not a number (so a '***' there would be lost)
  set value(v) {
    if (this.tagName === 'SELECT') this._picked = String(v);
    else this._value = this.tagName === 'INPUT' && this.type === 'number' && (String(v).trim() === '' || isNaN(Number(v))) ? '' : String(v);
  }
  get options() { return this.all().filter(e => e.tagName === 'OPTION'); }
  get selectedIndex() { return this.options.findIndex(o => o._value === this.value); }
  append(...kids) {
    for (const k of kids) {
      const n = typeof k === 'string' ? Object.assign(new El('#text', this.doc), { ownText: k }) : k;
      if (n.parent) n.parent.children = n.parent.children.filter(x => x !== n);
      n.parent = this;
      this.children.push(n);
    }
  }
  prepend(...kids) { const rest = this.children; this.children = []; this.append(...kids); for (const r of rest) { r.parent = this; this.children.push(r); } }
  replaceChildren(...kids) { for (const c of this.children) c.parent = null; this.children = []; this.append(...kids); }
  remove() { if (this.parent) { this.parent.children = this.parent.children.filter(x => x !== this); this.parent = null; } }
  get textContent() { return this.ownText + this.children.map(c => c.textContent).join(''); }
  set textContent(v) { this.replaceChildren(); this.ownText = String(v); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  addEventListener(type, f) { (this.listeners[type] = this.listeners[type] || []).push(f); }
  dispatch(type) {
    const ev = { type, target: this };
    for (let n = this; n; n = n.parent) for (const f of n.listeners[type] || []) f(ev);
  }
  click() { this.dispatch('click'); }
  focus() { this.doc.activeElement = this; }
  get isConnected() { let n = this; while (n.parent) n = n.parent; return n === this.doc.body; }
  matches(sel) {
    if (sel === '[hidden]') return Boolean(this.hidden);
    if (sel.startsWith('.')) return this.className.split(/\s+/).includes(sel.slice(1));
    return this.tagName === sel.toUpperCase();
  }
  closest(sel) { for (let n = this; n; n = n.parent) if (n.matches(sel)) return n; return null; }
  all() { return this.children.flatMap(c => [c, ...c.all()]); }
  find(sel) { return this.all().filter(e => e.matches(sel)); }
  byText(text) { return this.all().filter(e => e.tagName !== '#text' && e.textContent === text); }
}

function browser() {
  const doc = { activeElement: null };
  doc.body = new El('body', doc);
  doc.createElement = tag => new El(tag, doc);
  doc.getElementById = id => doc.body.all().find(e => e.id === id) || null;
  doc.addEventListener = () => {};

  // manual clock
  let now = 1_800_000_000_000, seq = 0;
  const timers = new Map();
  const setTimeout_ = (f, ms) => { seq += 1; timers.set(seq, { f, at: now + ms }); return seq; };
  const clearTimeout_ = id => { timers.delete(id); };
  const flush = async () => { for (let i = 0; i < 20; i++) await new Promise(r => setImmediate(r)); };
  async function advance(ms) {
    const end = now + ms;
    for (;;) {
      const due = [...timers.entries()].filter(([, x]) => x.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      timers.delete(due[0]);
      now = Math.max(now, due[1].at);
      due[1].f();
      await flush();
    }
    now = end;
    await flush();
  }

  // scripted fetch: routes[method + ' ' + path-without-query] = fn(body, url) -> {status, json} or a thrown error
  const calls = [];
  const routes = {};
  const fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ method, url, body, headers: opts.headers || {} });
    const fn = routes[method + ' ' + url.split('?')[0]];
    if (!fn) return { ok: false, status: 404, json: async () => ({}) };
    const r = await fn(body, url);
    const status = r.status || 200;
    return { ok: status < 400, status, json: async () => r.json };
  };

  const window = {
    I18N: { locale: 'nl-NL', taal: 'nl', t: (k, v) => (v ? k + ' ' + JSON.stringify(v) : k) },
    listeners: {},
    addEventListener(type, f) { (this.listeners[type] = this.listeners[type] || []).push(f); },
  };
  const DateFake = class extends Date { static now() { return now; } };
  return { window, document: doc, fetch, routes, calls, setTimeout: setTimeout_, clearTimeout: clearTimeout_, Date: DateFake, DateNow: class { toISOString() { return new Date(now).toISOString(); } }, advance, flush, El };
}

// runs a dashboard script in the fake browser
function load(b, file, { location } = {}) {
  const src = require('fs').readFileSync(file, 'utf8');
  new Function('window', 'document', 'fetch', 'setTimeout', 'clearTimeout', 'Date', 'confirm', 'navigator', 'location', src)(
    b.window, b.document, b.fetch, b.setTimeout, b.clearTimeout, b.Date, () => true, {}, location);
}

module.exports = { browser, load };
