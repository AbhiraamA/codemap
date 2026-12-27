/* Runs inside a web page that codemap is watching. browser_vite.cjs puts it there, only while a dev server is running. */
(function (where) {
  'use strict';
  if (typeof window === 'undefined' || window.__codemapPage) return;
  const SECRET = /pass(word|wd|phrase)?$|passw|secret|token|api_?key|private_?key|credential|auth(orization)?$|cookie|session_?id/i;
  const LOOKS_SECRET = /^eyJ|^Bearer |[A-Za-z0-9_\-+/=]{32,}/;
  const PAGE = 'in the page', page = Array.from(crypto.getRandomValues(new Uint8Array(6)), (b) => b.toString(36)).join('').slice(0, 12);
  const realFetch = window.fetch, beacon = navigator.sendBeacon && navigator.sendBeacon.bind(navigator), later = window.setTimeout.bind(window);
  const { getOwnPropertyDescriptor: field, getPrototypeOf, keys: keysOf } = Object, { apply, construct } = Reflect;
  const stringify = JSON.stringify, parse = JSON.parse, RealURL = URL, RealRequest = window.Request;

  // Looking inside a Proxy runs the program's code: in Vue and Svelte it can even make a component draw again.
  // There is no way to ask whether something is one, so every Proxy made from now on is remembered.
  const RealProxy = window.Proxy, proxies = new WeakSet();
  const note = (p) => { proxies.add(p); return p; };
  const revocable = function revocable(target, handler) { const r = RealProxy.revocable(target, handler); proxies.add(r.proxy); return r; };
  window.Proxy = new RealProxy(RealProxy, {
    construct: (t, args, nt) => note(construct(t, args, nt === window.Proxy ? t : nt)),
    get: (t, k) => (k === 'revocable' ? revocable : t[k]),
  });

  // ── describing values, without running any of the program's code ──
  const typed = new Set();                             // what was typed into password boxes, whatever the code calls it
  const text = (s) => (typed.size && typed.has(s) ? '•••' : stringify(s.length > 28 ? s.slice(0, 27) + '…' : s));
  function brief(v, name, deep) {
    if (v !== undefined && v !== null && SECRET.test(name || '')) return '•••';
    const t = typeof v;
    try {
      if (t === 'string') return text(v);
      if (v === null || (t !== 'object' && t !== 'function')) return String(v).slice(0, 24);
      if (proxies.has(v)) return 'proxy';
      const own = (o, k) => { const d = field(o, k); return d && 'value' in d ? d.value : undefined; };
      if (t === 'function') { const n = own(v, 'name'); return (typeof n === 'string' && n ? n : 'function') + '()'; }
      if (Array.isArray(v)) {
        const n = own(v, 'length');
        if (deep === false) return '[' + n + ' items]';
        const some = [];
        for (let i = 0; i < Math.min(3, n); i++) some.push(brief(own(v, i), '', false));
        return '[' + some.join(', ') + (n > 3 ? ', … ' + n + ' in all' : '') + ']';
      }
      const proto = getPrototypeOf(v);
      if (proto && proxies.has(proto)) return 'object';
      let cls = '';
      if (proto && proto !== Object.prototype) { const c = own(proto, 'constructor'), n = typeof c === 'function' && !proxies.has(c) ? own(c, 'name') : ''; cls = typeof n === 'string' && n ? n : 'object'; }
      if (own(v, '$$typeof') !== undefined || own(v, '__v_isVNode') === true) return 'an element';
      if (cls === 'Promise') return 'a promise';
      if (cls && (v instanceof Event || v instanceof Node || v instanceof Response)) return cls;
      const keys = keysOf(v);
      if (deep === false) return cls || '{' + keys.length + ' keys}';
      const some = [];
      for (const k of keys.slice(0, 12)) {
        const d = field(v, k);
        if (d && 'value' in d && k[0] !== '_' && some.length < 3 && (!cls || /^(string|number|boolean)$/.test(typeof d.value))) some.push(k + ': ' + brief(d.value, k, false));
      }
      return cls ? cls + (some.length ? '(' + some.join(', ') + ')' : '') : '{' + some.join(', ') + (keys.length > 3 ? ', … ' + keys.length + ' keys' : '') + '}';
    } catch { return t; }
  }
  function stored(v, name) {                           // text that was saved: often JSON, sometimes with a secret inside
    if (SECRET.test(name)) return '•••';
    if (typeof v !== 'string') return brief(v, name);
    if (/^\s*[[{]/.test(v) && v.length < 200000) try { return brief(parse(v), name); } catch {}
    return LOOKS_SECRET.test(v) || SECRET.test(v.slice(0, 200).replace(/[^\w]+/g, ' ').trim()) ? '•••' : text(v);
  }

  // ── sending: small batches, to this computer only ──
  let queue = [], timer = 0, busy = false, route = where.relay ? 1 : 0, misses = 0, greeted = false, flying = null, batch = 0, base = 0, checked = -1e9;
  const routes = [where.direct, where.same];
  function now() {                                     // finer than Date.now(), but following the same clock
    const p = performance.now();
    if (p - checked > 1000 || p < checked) { checked = p; base = Date.now() - p; }
    return (base + p) / 1000;
  }
  function pack() {
    if (!greeted) { greeted = true; queue.unshift(['hello', location.pathname.slice(0, 80)]); }
    const some = queue.slice(0, 2000);
    queue = queue.slice(2000);
    return stringify([page, some, ++batch]);
  }
  function flush() {
    timer = 0;
    if (!queue.length || busy || misses > 5) return;
    const body = pack();
    busy = true; flying = body;
    // No headers of our own and plain text, so the browser never has to ask the receiver for permission first.
    apply(realFetch, window, [routes[route], { method: 'POST', mode: route ? 'same-origin' : 'no-cors', credentials: 'omit', cache: 'no-store', body }]).then((r) => {
      busy = false; flying = null;
      if (route && !r.ok) misses++; else misses = 0;
      if (queue.length) soon();
    }, () => {
      busy = false;
      if (flying !== body) { if (queue.length) soon(); return; }    // called off because the page is going. It was sent again
      flying = null; misses++;
      const again = parse(body)[1];
      if (route === 0 && routes[1]) { route = 1; queue = again.concat(queue); }
      if (queue.length) soon();
    });
  }
  function soon() { if (!timer) timer = later(flush, 40); }
  function say(...m) { if (misses > 5) return; if (queue.length < 20000) queue.push(m); soon(); }
  const undecided = new Set();                         // clicks and forms: does the browser go somewhere because of them?
  addEventListener('pagehide', () => {
    for (const f of undecided) f();                    // the timer they wait for may never come now
    tick();
    say('bye');
    leave();
  });
  /* The page may be gone in a moment. Safari then calls off what's still on its way, so that goes once more, in a way that
     outlives the page. If both arrive, codemap sees by the number that it has this one already. */
  function leave() {
    if (!beacon || misses > 5) return;
    if (flying && beacon(routes[route], flying)) flying = null;
    while (queue.length) {
      const body = pack();
      if (!beacon(routes[route], body)) { queue = parse(body)[1].concat(queue); break; }
    }
  }

  // ── functions ──
  const fns = [], events = new WeakMap();
  let cur = null, calls = 0, win = 0, used = new Map(), missed = new Map(), loading = null;
  function tick() { win = performance.now(); used.clear(); const m = missed; missed = new Map(); for (const [k, n] of m) { const [a, b] = k.split('>'); say('count', +a, +b, n); } }
  function name(rel, line, label) { fns.push({ rel, line, label, sent: false }); return fns.length - 1; }
  function known(id) { const f = fns[id]; if (!f.sent) { f.sent = true; say('fn', id, f.rel, f.line, f.label); } return id; }
  const FROM_A_PERSON = /^(key(down|up|press)|input|change|(dbl|aux)click|pointer(down|up)|mouse(down|up)|touch(start|end)|drop|paste|popstate|hashchange)$/;
  function around() {
    if (cur) return cur;
    const e = window.event;
    if (!e) return null;
    let me = events.get(e);
    if (!me && FROM_A_PERSON.test(e.type)) { events.set(e, me = root(e.type)); later(me.finish, 0); }
    return me || null;
  }
  function begin(id, args, up) {
    const me = { id, up: null, root: null, call: null, open: 0, v: undefined, bad: null };
    if (performance.now() - win > 100) tick();
    known(id);
    if (up && up.wake) up.wake();
    const key = (up ? up.id : -1) + '>' + id, n = (used.get(key) || 0) + 1;
    used.set(key, n);
    if (up) { me.root = up.root || up; me.root.open++; }
    if (n <= 25) { me.call = ++calls; say('step', 'calls', me.call, id, up ? up.call : null, up ? up.id : -1, now(), args); } else missed.set(key, (missed.get(key) || 0) + 1);
    return me;
  }
  function end(me, kind, data) {
    if (me.call !== null) say('step', kind, me.call, me.id, null, -1, now(), data);
    const root = me.root;
    if (root) root.last = now();
    if (root && --root.open <= 0 && root.finish) later(root.finish, 0);
  }
  const cm = {
    f(rel, list) { const first = fns.length; for (const [line, label] of list) name(rel, line, label); return first; },
    i(id, args, from) {                                // a function starts
      let up = null, given = '';
      try {
        up = around() || from || loading;
        const some = [];
        if (args) for (const k in args) { if (some.length > 4) break; some.push(k + '=' + brief(args[k], k)); }
        given = some.join(', ');
      } catch {}
      const me = begin(id, given, up);
      me.up = cur;
      cur = me;
      return me;
    },
    r(me, v) { me.v = v; return v; },                  // it gives something back
    x(me, e) { me.bad = [e]; return e; },              // it raises an error
    o(me) {                                            // it is over
      cur = me.up;
      try {
        if (me.bad) { const e = me.bad[0]; end(me, 'fails', (e && typeof e === 'object' && !proxies.has(e) && brief(e, '', false)) || 'error'); }
        else end(me, 'gives back', brief(me.v));
      } catch {}
      me.v = undefined;
    },
    z(me, v) { cur = me.up; return v; },               // it starts waiting: whoever called it carries on
    k(me, v) { me.up = null; cur = me; return v; },    // and picks up again. Nobody is above it this time
    n(from) { const was = cur; if (!was) { try { cur = around() || from; } catch {} } return was; },   // a nameless callback, made in `from`
    q(was) { cur = was; },
    s(from) {                                          // a nameless callback that waits for things
      let p = null;
      try { p = around() || from || loading; if (p && p.wake) p.wake(); } catch {}
      const me = { id: p ? p.id : -1, call: p ? p.call : null, root: p ? p.root || p : null, up: cur, open: 0 };
      if (me.root) me.root.open++;
      cur = me;
      return me;
    },
    t(me) { cur = me.up; const root = me.root; if (root && --root.open <= 0 && root.finish) later(root.finish, 0); },
  };
  Object.defineProperty(window, '__codemapPage', { value: cm, enumerable: false });

  // ── what a person does ──
  const get = (P, k) => { const g = field(P, k).get; return (o) => apply(g, o, []); };
  const contentOf = get(Node.prototype, 'textContent'), attr = Element.prototype.getAttribute, closest = Element.prototype.closest;
  const read = (el, k) => apply(attr, el, [k]);
  function called(el, tag) {                           // what is this button called?
    const field_ = tag === 'input' || tag === 'select' || tag === 'textarea';
    const words = String(read(el, 'aria-label') || (field_ ? (/^(submit|button|reset)$/i.test(read(el, 'type') || '') && read(el, 'value')) || read(el, 'name') : tag === 'form' ? read(el, 'name') : contentOf(el)) || '').replace(/\s+/g, ' ').trim();
    const id = read(el, 'id');
    return words ? '"' + words.slice(0, 24) + '"' : id ? '#' + id.slice(0, 24) : '<' + tag + '>';
  }
  const valueOf = get(HTMLInputElement.prototype, 'value');
  window.addEventListener('input', (e) => {
    try { const el = e.target; if (el instanceof HTMLInputElement && /password/i.test(read(el, 'type') || '')) { if (typed.size > 500) typed.clear(); typed.add(valueOf(el)); } } catch {}
  }, { capture: true, passive: true });
  const named = new Map();
  function root(label, always, from) {                 // something that sets off everything after it
    if (!named.has(label)) { if (named.size > 300) label = label.split(' ')[0]; if (!named.has(label)) named.set(label, name(PAGE, 0, label)); }
    const me = { id: named.get(label), call: null, open: 0, root: null, done: false };
    me.wake = () => { me.wake = null; me.last = now(); me.call = ++calls; known(me.id); say('step', 'calls', me.call, me.id, null, -1, from || now(), ''); };
    me.finish = () => { if (!me.done && me.open <= 0 && !me.wake) { me.done = true; say('step', 'gives back', me.call, me.id, null, -1, me.last || now(), ''); } };
    if (always) me.wake();
    return me;
  }
  for (const type of ['click', 'submit']) window.addEventListener(type, (e) => {
    try {
      let el = e.target;
      if (!(el instanceof Element)) return;
      const hit = type === 'click' ? apply(closest, el, ['button,a,label,summary,input,select,textarea,[role=button],[role=link],[role=menuitem],[role=tab],[role=option],[role=checkbox]']) : el;
      el = hit || el;
      const tag = el.localName, me = root(type + ' ' + called(el, tag), !!hit);
      events.set(e, me);
      const decide = () => {                           // once the program has had its say
        if (!undecided.delete(decide)) return;
        let goes = false;
        try {
          if (!e.defaultPrevented && !e.cancelBubble) {     // the browser itself goes somewhere next
            if (type === 'submit') { out(String(read(el, 'method') || 'GET'), read(el, 'action') || location.href, me); goes = true; }
            else if (tag === 'a' && read(el, 'href') && !/^(#|javascript:|mailto:|tel:)/.test(read(el, 'href')) && !read(el, 'target')) { out('GET', read(el, 'href'), me); goes = true; }
          }
        } catch {}
        me.finish();
        if (goes) leave();
      };
      undecided.add(decide);
      later(decide, 0);
    } catch {}
  }, { capture: true, passive: true });

  // ── asking other programs for something ──
  function out(method, url, by) {
    try {
      by = by || around();
      if (!by || by.id < 0) return;
      const u = new RealURL(url, document.baseURI);
      if (!/^https?:$/.test(u.protocol)) return;
      if (by.wake) by.wake();
      say('out', by.call, by.id, u.hostname.replace(/^\[|\]$/g, ''), +u.port || (u.protocol === 'https:' ? 443 : 80), (method.toUpperCase() + ' ' + u.pathname).slice(0, 70), now());
    } catch {}
  }
  const plain = (o, k) => { if (!o || typeof o !== 'object' || proxies.has(o)) return undefined; const d = field(o, k); return d && 'value' in d ? d.value : undefined; };
  const like = (f, g) => { try { Object.defineProperties(g, { name: { value: f.name, configurable: true }, length: { value: f.length, configurable: true } }); } catch {} return g; };
  if (realFetch) {
    const urlOf = RealRequest && get(RealRequest.prototype, 'url'), methodOf = RealRequest && get(RealRequest.prototype, 'method'), hrefOf = get(RealURL.prototype, 'href');
    window.fetch = like(realFetch, function (...a) {
      try {
        const [what, how] = a, m = plain(how, 'method');
        if (typeof what === 'string') out(typeof m === 'string' ? m : 'GET', what);
        else if (what && typeof what === 'object' && !proxies.has(what)) {
          if (what instanceof RealURL) out(typeof m === 'string' ? m : 'GET', hrefOf(what));
          else if (RealRequest && what instanceof RealRequest) out(typeof m === 'string' ? m : methodOf(what), urlOf(what));
        }
      } catch {}
      return apply(realFetch, this, a);
    });
  }
  function before(o, k, look) {
    const f = o && o[k];
    if (typeof f !== 'function') return;
    try { o[k] = like(f, function (...a) { try { look(this, a); } catch {} return apply(f, this, a); }); } catch {}
  }
  if (window.XMLHttpRequest) {
    const asked = new WeakMap(), X = XMLHttpRequest.prototype;
    before(X, 'open', (x, [m, u]) => { if (typeof m === 'string' && (typeof u === 'string' || u instanceof RealURL)) asked.set(x, [m, String(u)]); });
    before(X, 'send', (x) => { const a = asked.get(x); if (a) out(a[0], a[1]); });
  }

  // ── what the page keeps ──
  const kept = new Map();
  function keep(op, place, key, what) {
    const by = around();
    if (!by || by.id < 0) return;
    if (by.wake) by.wake();
    const group = String(key).slice(0, 80).replace(/(^|[:/_\-.])(\d+|[0-9a-fA-F-]{8,})(?=$|[:/_\-.])/g, '$1*'), id = by.id + op + place + group, t = performance.now();
    let k = kept.get(id);
    if (!k || t - k.at > 100) kept.set(id, k = { at: t, n: 0, late: k ? k.late : 0 });
    if (++k.n > 25) { k.late++; return; }
    say('keep', by.call, by.id, op, place, group || 'everything', String(what || '').slice(0, 200), now(), 1 + k.late);
    k.late = 0;
  }
  try {
    const local = window.localStorage, S = Storage.prototype, place = (s) => (s === local ? 'localStorage' : 'sessionStorage');
    before(S, 'setItem', (s, [k, v]) => { if (typeof k === 'string') keep('saves', place(s), k, stored(v, k)); });
    before(S, 'getItem', (s, [k]) => { if (typeof k === 'string') keep('reads', place(s), k, ''); });
    before(S, 'removeItem', (s, [k]) => { if (typeof k === 'string') keep('deletes', place(s), k, ''); });
    before(S, 'clear', (s) => keep('deletes', place(s), '', ''));
  } catch {}
  if (window.IDBObjectStore) {
    const O = IDBObjectStore.prototype, storeOf = get(O, 'name'), tx = get(O, 'transaction'), db = get(IDBTransaction.prototype, 'db'), dbName = get(IDBDatabase.prototype, 'name');
    const at = (s) => ['IndexedDB ' + dbName(db(tx(s))), storeOf(s)];
    for (const [k, op] of Object.entries({ add: 'saves', put: 'saves', delete: 'deletes', clear: 'deletes', get: 'reads', getAll: 'reads', openCursor: 'reads', count: 'reads' }))
      before(O, k, (s, a) => { const [place, key] = at(s); keep(op, place, key, op === 'reads' || !a.length ? '' : typeof a[0] === 'string' ? stored(a[0], '') : brief(a[0])); });
  }

  // ── the page itself loading ──
  loading = root('page loads', true, performance.timeOrigin / 1000);
  loading.open = 1;
  say('out', loading.call, loading.id, location.hostname.replace(/^\[|\]$/g, ''), +location.port || (location.protocol === 'https:' ? 443 : 80), ('GET ' + location.pathname).slice(0, 70), performance.timeOrigin / 1000);
  const loaded = () => later(() => { const l = loading; loading = null; l.open--; l.last = now(); l.finish(); }, 0);
  if (document.readyState === 'complete') loaded(); else window.addEventListener('load', loaded, { once: true });
})(__WHERE__);
