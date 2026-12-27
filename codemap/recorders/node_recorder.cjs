'use strict';
(() => {
  const env = process.env, DIR = env.CODEMAP_LIVE;
  if (!DIR || globalThis.__codemap) return;
  const fs = require('fs'), path = require('path'), vm = require('vm'), util = require('util'), Module = require('module');
  const { AsyncLocalStorage } = require('async_hooks'), { threadId } = require('worker_threads');
  const ROOT = env.CODEMAP_ROOT.replace(/[\\/]+$/, '') + path.sep, SKIP = new Set(env.CODEMAP_SKIP.split(','));
  const SECRET = /pass(word|wd|phrase)?$|passw|secret|token|api_?key|private_?key|credential|auth(orization)?$|cookie|session_?id/i;
  const clock = Date.now;                              // Next.js puts its own in place of this one
  const als = new AsyncLocalStorage(), fns = [];
  let fd = null, next = 0, win = 0, used = new Map(), missed = new Map(), slow = 0;

  function write(...what) {
    try {
      if (fd === null) {
        fd = fs.openSync(path.join(DIR, `${process.pid}-${threadId}-${clock()}.log`), 'a', 0o600);
        const main = process.argv.slice(1).map((a) => (a.startsWith(ROOT) ? a.slice(ROOT.length) : a)).join(' ') || 'node';
        write('hello', process.pid, process.ppid, 'Node', main.slice(0, 200));
      }
      fs.writeSync(fd, JSON.stringify(what) + '\n');
    } catch {}
  }

  function brief(v, name = '', deep = true) {
    if (v !== undefined && v !== null && SECRET.test(name)) return '•••';
    const t = typeof v;
    try {
      if (t === 'string') return JSON.stringify(v.length > 28 ? v.slice(0, 27) + '…' : v);
      if (v === null || t === 'number' || t === 'boolean' || t === 'undefined' || t === 'bigint' || t === 'symbol') return String(v).slice(0, 24);
      if (util.types.isProxy(v)) return 'proxy';
      if (t === 'function') return (Object.getOwnPropertyDescriptor(v, 'name')?.value || 'function') + '()';
      if (util.types.isPromise(v)) return 'a promise';
      if (util.types.isNativeError(v)) return 'Error';
      if (Buffer.isBuffer(v)) return v.length + ' bytes';
      const field = (o, k) => Object.getOwnPropertyDescriptor(o, k);
      if (Array.isArray(v)) {
        if (!deep) return `[${v.length} items]`;
        const some = [];
        for (let i = 0; i < Math.min(3, v.length); i++) some.push(brief(field(v, i)?.value, '', false));
        return '[' + some.join(', ') + (v.length > 3 ? `, … ${v.length} in all` : '') + ']';
      }
      const proto = Object.getPrototypeOf(v), cls = proto && proto !== Object.prototype ? field(proto, 'constructor')?.value?.name || 'object' : '';
      if (['IncomingMessage', 'ServerResponse', 'Socket', 'Server'].includes(cls)) return cls === 'IncomingMessage' ? `${v.method || ''} ${String(v.url || '').split('?')[0]}`.trim() || cls : cls;
      const keys = Object.keys(v);
      if (!deep) return cls || `{${keys.length} keys}`;
      const some = keys.slice(0, 12).map((k) => [k, field(v, k)]).filter(([k, d]) => d && 'value' in d && k[0] !== '_' &&
        (!cls || ['string', 'number', 'boolean'].includes(typeof d.value))).slice(0, 3).map(([k, d]) => k + ': ' + brief(d.value, k, false));
      return cls ? cls + (some.length ? '(' + some.join(', ') + ')' : '') : '{' + some.join(', ') + (keys.length > 3 ? `, … ${keys.length} keys` : '') + '}';
    } catch { return t; }
  }

  function speed() { try { slow = parseFloat(fs.readFileSync(path.join(DIR, 'speed'), 'utf8')) || 0; } catch { slow = 0; } }
  function tick(now) {
    win = now; used.clear();
    const m = missed; missed = new Map();
    for (const [k, n] of m) { const [a, b] = k.split('>'); write('count', +a, +b, n); }
    speed();
  }
  const cell = new Int32Array(new SharedArrayBuffer(4));
  function wait() {
    let left = slow;
    while (left > 0) { Atomics.wait(cell, 0, 0, Math.min(left, 0.05) * 1000); left -= 0.05; if (left > 0) { speed(); if (!slow) return; } }
  }

  // What is running right now. A request to a dev server only counts once something of yours happens in it.
  const running = () => { const me = als.getStore(); if (me && me.wake) me.wake(); return me; };
  function enter(id, args) {
    const by = running(), now = clock();
    if (now - win > 100) tick(now);
    const f = fns[id];
    if (!f.sent) { f.sent = true; write('fn', id, f.rel, f.line, f.name); }
    const key = (by ? by.id : -1) + '>' + id, n = (used.get(key) || 0) + 1;
    used.set(key, n);
    const me = { id, call: null };
    if (n <= 25 || slow) {
      me.call = ++next;
      const given = [];
      for (const k in args) given.push(k + '=' + brief(args[k], k));
      write('step', 'calls', me.call, id, by ? by.call : null, by ? by.id : -1, now / 1000, 'MainThread', given.slice(0, 5).join(', '));
    } else missed.set(key, (missed.get(key) || 0) + 1);
    wait();
    return me;
  }
  function leave(me, kind, data) {
    if (me.call !== null) { write('step', kind, me.call, me.id, null, -1, clock() / 1000, 'MainThread', data); wait(); }
  }
  const cm = {
    s(id, args, f) {                                   // a normal function
      const me = enter(id, args);
      let v;
      try { v = als.run(me, f); } catch (e) { leave(me, 'fails', e?.constructor?.name || 'error'); throw e; }
      leave(me, 'gives back', brief(v));
      return v;
    },
    a(id, args, f) {                                   // an async function: done when its promise is
      const me = enter(id, args);
      return als.run(me, f).then((v) => { leave(me, 'gives back', brief(v)); return v; },
        (e) => { leave(me, 'fails', e?.constructor?.name || 'error'); throw e; });
    },
    g(id, args) { const me = enter(id, args); leave(me, 'gives back', 'started'); },
  };
  Object.defineProperty(globalThis, '__codemap', { value: cm, enumerable: false });

  // ── finding the functions in a file ──
  const STOP = new Set('if for while switch catch with function return typeof await do else new delete void in of case throw super'.split(' '));
  function mask(s) {                                   // same length, with strings, comments and regexes blanked out
    const out = s.split('');
    const fill = (a, b, c) => { for (let i = a; i < b; i++) if (c === '_' || s[i] !== '\n') out[i] = c; };
    const template = (i) => {
      for (i++; i < s.length; i++) {
        if (s[i] === '\\') i++;
        else if (s[i] === '`') return i + 1;
        else if (s[i] === '$' && s[i + 1] === '{') {
          let d = 1;
          for (i += 2; i < s.length && d; i++) {
            if (s[i] === '`') i = template(i) - 1;
            else if (s[i] === '"' || s[i] === "'") i = quote(i) - 1;
            else if (s[i] === '{') d++;
            else if (s[i] === '}') d--;
          }
          i--;
        }
      }
      return i;
    };
    const quote = (i) => { const q = s[i]; for (i++; i < s.length && s[i] !== q && s[i] !== '\n'; i++) if (s[i] === '\\') i++; return i + 1; };
    for (let i = 0; i < s.length;) {
      const c = s[i];
      let e = i + 1;
      if (c === '/' && s[i + 1] === '/') { e = s.indexOf('\n', i); if (e < 0) e = s.length; fill(i, e, ' '); }
      else if (c === '/' && s[i + 1] === '*') { e = s.indexOf('*/', i + 2) + 2; if (e < 2) e = s.length; fill(i, e, ' '); }
      else if (c === '"' || c === "'") { e = quote(i); fill(i, e, '_'); }
      else if (c === '`') { e = template(i); fill(i, e, '_'); }
      else if (c === '/') {
        const before = out.slice(Math.max(0, i - 30), i).join('').trimEnd();
        if (!before || /[(,=:[!&|?{;+\-*%~^<>]$/.test(before) || /\b(return|typeof|case|in|of|do|else|void|throw|await|yield)$/.test(before)) {
          const m = /^\/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n[])+\/[a-z]*/.exec(s.slice(i, i + 2000));
          if (m) { e = i + m[0].length; fill(i, e, '_'); }
        }
      }
      i = e;
    }
    return out.join('');
  }
  function names(list) {                               // parameter text -> the names it creates
    const out = [], parts = [];
    let d = 0, cur = '';
    for (const c of list) {
      if ('([{'.includes(c)) d++;
      if (')]}'.includes(c)) d--;
      if (c === ',' && !d) { parts.push(cur); cur = ''; } else cur += c;
    }
    parts.push(cur);
    for (let p of parts) {
      p = p.trim().replace(/^\.\.\./, '');
      if (/^[[{]/.test(p)) {
        const close = p.lastIndexOf(p[0] === '{' ? '}' : ']');
        for (const q of names(p.slice(1, close))) out.push(q);
        continue;
      }
      const m = /^([\w$]+)\s*:\s*([\s\S]+)$/.exec(p);
      if (m) { out.push(...names(m[2])); continue; }
      const id = /^([A-Za-z_$][\w$]*)/.exec(p);
      if (id) out.push(id[1]);
    }
    return out;
  }
  function plan(src, rel) {
    const m = mask(src), close = new Map(), open = new Map(), stack = [];
    for (let i = 0; i < m.length; i++) {
      if ('([{'.includes(m[i])) stack.push(i);
      else if (')]}'.includes(m[i])) { const o = stack.pop(); if (o === undefined) return null; close.set(o, i); open.set(i, o); }
    }
    if (stack.length) return null;
    const starts = [0];
    for (let i = 0; i < src.length; i++) if (src[i] === '\n') starts.push(i + 1);
    const line = (at) => { let a = 0, b = starts.length; while (b - a > 1) { const c = (a + b) >> 1; if (starts[c] <= at) a = c; else b = c; } return a + 1; };
    const classes = [];
    for (const c of m.matchAll(/\bclass\b\s*([\w$]*)[^{;()]*(?:\([^)]*\)[^{;()]*)?\{/g)) {
      const at = c.index + c[0].length - 1;
      const named = c[1] && c[1] !== 'extends' ? c[1] : /([\w$]+)\s*=\s*$/.exec(m.slice(Math.max(0, c.index - 80), c.index))?.[1] || '';
      classes.push([at, close.get(at), named]);
    }
    const owner = (at) => classes.filter(([a, b]) => a < at && at < b).pop();
    const back = (i) => { while (i > 0 && /\s/.test(m[i - 1])) i--; return i; };
    const word = (i) => /[\w$#]*$/.exec(m.slice(Math.max(0, i - 80), i))[0];
    const label = (at) => {                            // what is this function called, judging by what is to its left?
      const left = m.slice(Math.max(0, at - 200), at), real = src.slice(Math.max(0, at - 200), at);
      let r = /\.(get|post|put|delete|patch|all|use|on|once|addEventListener)\(\s*(['"`])([^'"`\n]*)\2\s*,(?:\s*[\w$.]+(?:\([^()]*\))?\s*,)*\s*$/.exec(real);
      if (r) return /^(on|once|addEventListener)$/.test(r[1]) ? `on '${r[3]}'` : `${r[1] === 'use' ? 'mount' : r[1].toUpperCase()} ${r[3]}`;
      r = /([\w$#]+)\s*[=:]\s*(?:[\w$.]+\(\s*)*$/.exec(left);
      if (r) return r[1] + '()';
      return /\bcreateServer\(\s*$/.test(left) ? 'every request' : null;
    };
    const found = [];
    const add = (name, at, params, a, b, how) => found.push({ name, at, params, a, b, ...how });
    for (const f of m.matchAll(/\bfunction\b\s*(\*?)\s*([\w$]*)\s*\(/g)) {
      const p = f.index + f[0].length - 1, q = close.get(p), b = q + 1 + /^\s*/.exec(m.slice(q + 1))[0].length;
      if (m[b] !== '{') continue;
      const isAsync = /\basync\s+$/.test(m.slice(Math.max(0, f.index - 12), f.index));
      const at = isAsync ? m.lastIndexOf('async', f.index) : f.index;
      const name = f[2] ? f[2] + '()' : label(at);
      if (name) add(name, at, src.slice(p + 1, q), b + 1, close.get(b), { block: true, isAsync, gen: !!f[1] });
    }
    for (const f of m.matchAll(/=>/g)) {
      let i = back(f.index), params, at;
      if (m[i - 1] === ')') { at = open.get(i - 1); params = src.slice(at + 1, i - 1); } else { const w = word(i); if (!w) continue; at = i - w.length; params = w; }
      const w = word(back(at)), isAsync = w === 'async';
      if (isAsync) at = back(at) - 5;
      const name = label(at);
      if (!name) continue;
      let a = f.index + 2;
      while (/\s/.test(m[a])) a++;
      if (m[a] === '{') add(name, at, params, a + 1, close.get(a), { block: true, isAsync });
      else {
        let b = a;
        for (; b < m.length; b++) {
          if ('([{'.includes(m[b])) { b = close.get(b); continue; }
          if (')]};,'.includes(m[b])) break;
          if (m[b] === '\n' && b > a && !/^\s*(?:[.?:&|+\-*\/%=<>([,^`]|in\b|instanceof\b)/.test(m.slice(b, b + 200)) &&
              !/(?:[.?:&|+\-*\/%=<>^,(!~]|\b(?:in|instanceof|await|typeof|new|void))$/.test(m.slice(Math.max(0, b - 40), b).trimEnd())) break;
        }
        while (/\s/.test(m[b - 1])) b--;
        if (b > a) add(name, at, params, a, b, { block: false, isAsync });
      }
    }
    for (const f of m.matchAll(/\)[ \t]*\{/g)) {       // methods: name(...) {
      const p = open.get(f.index), i = back(p), w = word(i), b = f.index + f[0].length - 1;
      if (!w || STOP.has(w) || /[.]\s*$/.test(m.slice(0, i - w.length).slice(-3))) continue;
      const left = m.slice(Math.max(0, i - w.length - 60), i - w.length), before = /([\w$*]*)\s*$/.exec(left)[1];
      if (/\b(function|get|set|class)\s*\*?\s*$/.test(left) || /\bfunction\b\s*$/.test(left)) continue;
      if (before && !/^(async|static|\*|async\*)$/.test(before)) continue;
      const own = owner(p);
      const called = /^_+$/.test(w) ? src.slice(i - w.length + 1, i - 1) : w;      // a quoted name
      add((own?.[2] ? own[2] + '.' : '') + called + '()', i - w.length, src.slice(p + 1, f.index), b + 1, close.get(b),
        { block: true, isAsync: /\basync\s*\*?\s*$/.test(left), gen: /\*\s*$/.test(left) });
    }
    const cuts = [];
    let n = fns.length;
    const made = [];
    for (const f of found) {
      const list = [...new Set(names(mask(f.params) === f.params ? f.params : f.params.replace(/\/\*[\s\S]*?\*\/|\/\/[^\n]*/g, ' ')))].filter((x) => x !== 'this');
      const body = m.slice(f.a, f.b), id = n++;
      made.push({ rel, line: line(f.at), name: f.name });
      const args = `{${list.join(',')}}`;
      // `var x = x || 1` would lose the parameter inside a wrapper, so those are only noted, not wrapped.
      const clash = f.gen || list.some((x) => new RegExp('\\bvar\\b[^;]*(?<![\\w$.])' + x.replace(/\$/g, '\\$') + '(?![\\w$])').test(body));
      if (!f.block) cuts.push([f.a, f, `__codemap.${f.isAsync ? 'a' : 's'}(${id},${args},${f.isAsync ? 'async' : ''}()=>(`], [f.b, f, '))']);
      else {
        const d = /^(?:\s*(['"])use [\w ]+\1\s*;?)*/.exec(src.slice(f.a, f.b))[0].length;
        const wrap = `;return __codemap.${f.isAsync ? 'a' : 's'}(${id},${args},${f.isAsync ? 'async' : ''}()=>{`;
        if (f.a + d === f.b && !clash) cuts.push([f.b, f, wrap + '})']);       // an empty body
        else if (clash) cuts.push([f.a + d, f, `;__codemap.g(${id},${args});`]);
        else cuts.push([f.a + d, f, wrap], [f.b, f, '})']);
      }
    }
    // At the same spot: close inner functions before outer ones, and close before opening.
    cuts.sort((x, y) => x[0] - y[0] || (y[2][0] === '}' || y[2] === '))') - (x[2][0] === '}' || x[2] === '))') ||
      ((x[2][0] === '}' || x[2] === '))') ? y[1].a - x[1].a : x[1].a - y[1].a));
    let out = '', at = 0;
    for (const [i, , text] of cuts) { out += src.slice(at, i) + text; at = i; }
    return { code: out + src.slice(at), made };
  }

  const mine = (file) => file && file.startsWith(ROOT) && !/\.timestamp-\d+-/.test(file) && !file.slice(ROOT.length).split(path.sep).slice(0, -1).some((d) => SKIP.has(d));
  function quietly(f) { const w = process.emitWarning; process.emitWarning = () => {}; try { return f(); } finally { process.emitWarning = w; } }
  function follow(src, file, esm) {
    const rel = file.slice(ROOT.length).split(path.sep).join('/');
    try {
      const p = plan(src, rel);
      if (!p || !p.made.length) return src;
      if (esm) { if (!vm.SourceTextModule) return src; quietly(() => new vm.SourceTextModule(p.code)); }
      else new vm.Script(Module.wrap(p.code.replace(/^#!/, '//')));
      fns.push(...p.made);
      return p.code;
    } catch { write('skip', rel); return src; }        // if the result isn't valid code, run the file untouched
  }
  const compile = Module.prototype._compile;
  const real = new Map();                              // see LESSER below
  Module.prototype._compile = function (content, file, ...rest) {
    if (real.has(file) && content === real.get(file)[0]) content = real.get(file)[1];
    if (typeof content === 'string' && mine(file) && rest[0] !== 'module') content = follow(content, file, false);
    return compile.call(this, content, file, ...rest);
  };
  // In these versions of Node, a normal script that's loaded by `import` gets a lesser `require` (without `require.cache`)
  // as soon as anyone listens in, and some packages then fail. So there, the script is loaded in the normal way instead.
  const [major, minor, patch] = process.versions.node.split('.').map(Number), older = (a, b) => minor < a || (minor === a && patch < b);
  const LESSER = (major === 22 && older(22, 3)) || major === 23 || (major === 24 && older(11, 1)) || (major === 25 && older(1, 0));
  if (Module.registerHooks) {
    Module.registerHooks({
      load(url, ctx, nextLoad) {
        const r = nextLoad(url, ctx);
        try {
          if (LESSER && r.source && r.format === 'commonjs' && url.startsWith('file:') && ctx.conditions && ctx.conditions.includes('import')) {
            const file = require('url').fileURLToPath(url.split('?')[0]), main = !process.mainModule && file === path.resolve(process.argv[1] || '');
            // Only the first part of this runs. The rest is there because Node looks through it for the names it exports.
            const text = typeof r.source === 'string' ? r.source : Buffer.from(r.source).toString();
            const whole = `if (!arguments[1].cache) { arguments[2].exports = process.getBuiltinModule('module')._load(${JSON.stringify(file)}, null, ${main}); return; } ${text.replace(/^\uFEFF?(#!)?/, (m) => (m.includes('#!') ? '//' : ''))}`;
            new vm.Script(Module.wrap(whole));
            real.set(file, [whole, text]);
            return { ...r, source: whole };
          }
          if (r.source && url.startsWith('file:') && (r.format === 'module' || r.format === 'module-typescript')) {
            const file = require('url').fileURLToPath(url.split('?')[0]);
            if (mine(file)) {
              let src = typeof r.source === 'string' ? r.source : Buffer.from(r.source).toString();
              if (r.format === 'module-typescript') src = quietly(() => Module.stripTypeScriptTypes(src));
              return { ...r, format: 'module', source: follow(src, file, true) };
            }
          }
        } catch {}
        return r;
      },
    });
  }

  // ── what gets stored ──
  const kept = new Map();
  function store(...what) {
    const me = als.getStore();
    if (!me || me.wake) return;
    const now = clock(), key = me.id + '|' + what[0] + '|' + (what[0] === 'sql' ? what[3].slice(0, 60) : what[1] + what[3]);
    let k = kept.get(key);
    if (!k || now - k.at > 100) { kept.set(key, k = { at: now, n: 0, late: k ? k.late : 0, what, me }); }
    k.n++; k.what = what; k.me = me;
    if (k.n <= 25 || slow) { write(what[0], me.call, me.id, ...what.slice(1), now / 1000, 1 + k.late); k.late = 0; } else k.late++;
  }
  process.on('exit', () => { for (const k of kept.values()) if (k.late) write(k.what[0], k.me.call, k.me.id, ...k.what.slice(1), clock() / 1000, k.late); });
  const sql = (system, where, text, params) => { try { if (typeof text === 'string') store('sql', system, String(where || ''), text.slice(0, 4000), (Array.isArray(params) ? params : params && typeof params === 'object' ? [...text.matchAll(/[:@$](\w+)/g)].map((m) => (m[0] in params ? params[m[0]] : params[m[1]])) : params === undefined ? [] : [params]).slice(0, 40).map((v) => brief(v, '', false))); } catch {} };
  const around = (o, name, before) => { const f = o && o[name]; if (typeof f !== 'function' || f.__cm) return; const g = function (...a) { try { before.call(this, ...a); } catch {} return f.apply(this, a); }; Object.defineProperties(g, { __cm: { value: 1 }, name: { value: f.name }, length: { value: f.length } }); try { o[name] = g; } catch {} };
  const base = (p) => (p && p !== ':memory:' ? path.basename(String(p)) : 'in memory');
  const redis = (name, args) => {
    const cmd = String(name).toUpperCase(), key = String(args[0] ?? '');
    const op = /^(DEL|UNLINK|HDEL|SREM|ZREM|LREM)$/.test(cmd) ? 'deletes' : /^(GET|MGET|HGET|HMGET|HGETALL|LRANGE|LLEN|SMEMBERS|SISMEMBER|ZRANGE|ZSCORE|EXISTS|TTL|LPOP|RPOP|BLPOP|BRPOP|KEYS|SCAN|XREAD)/.test(cmd) ? 'reads' : /^(SET|MSET|HSET|HMSET|LPUSH|RPUSH|SADD|ZADD|INCR|DECR|APPEND|EXPIRE|PUBLISH|XADD|HINCR)/.test(cmd) ? 'saves' : null;
    if (!op || !key) return;
    const group = key.replace(/(?<=[:/_\-.])(\d+|[0-9a-fA-F-]{8,})(?=$|[:/_\-.])/g, '*');
    store('keep', op, 'Redis', group, (group !== key ? key + ' ' : '') + (op === 'saves' ? args.slice(1, 3).map((v) => brief(v, /sess/i.test(key) ? 'secret' : key, false)).join(' ') : ''));
  };
  const libs = {
    pg(m) { for (const C of [m.Client]) around(C && C.prototype, 'query', function (q, v) { sql('Postgres', this.database, typeof q === 'string' ? q : q && q.text, Array.isArray(v) ? v : q && q.values); }); },
    mysql2(m) { const P = m.Connection && m.Connection.prototype; for (const k of ['query', 'execute']) around(P, k, function (q, v) { sql('MySQL', this.config && this.config.database, typeof q === 'string' ? q : q && q.sql, Array.isArray(v) ? v : q && q.values); }); },
    'better-sqlite3'(m) {
      around(m.prototype, 'exec', function (q) { sql('SQLite', base(this.name), q); });
      const prepare = m.prototype.prepare;
      m.prototype.prepare = function (q) {
        const st = prepare.call(this, q), where = base(this.name);
        for (const k of ['run', 'get', 'all', 'iterate']) around(st, k, (...a) => sql('SQLite', where, q, a.length === 1 && typeof a[0] === 'object' ? a[0] : a));
        return st;
      };
    },
    sqlite3(m) { for (const k of ['run', 'get', 'all', 'each', 'exec']) around(m.Database && m.Database.prototype, k, function (q, ...a) { a = a.filter((x) => typeof x !== 'function'); sql('SQLite', base(this.filename), q, a.length === 1 && typeof a[0] === 'object' ? a[0] : a); }); },
    'node:sqlite'(m) {
      around(m.DatabaseSync.prototype, 'exec', function (q) { sql('SQLite', '', q); });
      for (const k of ['run', 'get', 'all', 'iterate']) around(m.StatementSync.prototype, k, function (...a) { sql('SQLite', '', this.sourceSQL, a.length === 1 && a[0] && typeof a[0] === 'object' ? a[0] : a); });
    },
    ioredis(m) { const sent = new WeakSet();
      around((m.Redis || m.default || m).prototype, 'sendCommand', (c) => { if (!sent.has(c)) { sent.add(c); redis(c.name, c.args); } }); },
    mongodb(m) {
      for (const [k, op] of Object.entries({ insertOne: 'saves', insertMany: 'saves', updateOne: 'changes', updateMany: 'changes', replaceOne: 'changes', deleteOne: 'deletes', deleteMany: 'deletes', find: 'reads', findOne: 'reads', aggregate: 'reads' }))
        around(m.Collection && m.Collection.prototype, k, function (d) { store('keep', op, 'MongoDB ' + this.dbName, this.collectionName, brief(d)); });
    },
  };
  const seenLibs = new WeakSet(), load = Module._load;
  Module._load = function (name, ...rest) {
    const m = load.call(this, name, ...rest);
    if (m && (typeof m === 'object' || typeof m === 'function') && Object.hasOwn(libs, name) && !seenLibs.has(m)) { seenLibs.add(m); try { libs[name](m); } catch {} }
    return m;
  };
  if (Module.registerHooks) Module.registerHooks({       // `import pg from 'pg'` doesn't go through require
    resolve(name, ctx, next) {
      const r = next(name, ctx);
      if (Object.hasOwn(libs, name) && ctx.conditions && ctx.conditions.includes('import')) {
        try { const from = ctx.parentURL && ctx.parentURL.startsWith('file:') ? require('url').fileURLToPath(ctx.parentURL) : ROOT + 'x.js'; Module.createRequire(from)(name); } catch {}
      }
      return r;
    },
  });
  const DATA = /\.(json|csv|txt|ya?ml|toml|xml|md|html|tsv|parquet|jsonl|ini|env|xlsx|png|jpe?g|pdf|log|dat)$/i;
  const file = (p, writes, adds) => {
    if (p instanceof URL) p = require('url').fileURLToPath(p);
    if (typeof p !== 'string' || !als.getStore() || als.getStore().wake) return;
    const full = path.resolve(p), inside = full.startsWith(ROOT);
    if (/^\/(dev|proc|sys)\//.test(full) || full.startsWith(DIR) || /\.[cm]?[jt]sx?$/.test(full) || (inside ? full.slice(ROOT.length) : full).split(path.sep).slice(0, -1).some((d) => SKIP.has(d))) return;
    if (!writes && (!inside || !DATA.test(full))) return;
    store('keep', writes ? 'saves' : 'reads', inside ? 'file' : 'file in ' + path.dirname(full), inside ? full.slice(ROOT.length) : path.basename(full), adds ? 'adds to it' : '');
  };
  for (const o of [fs, fs.promises]) {
    for (const k of ['writeFile', 'writeFileSync', 'createWriteStream']) around(o, k, (p) => file(p, true));
    for (const k of ['appendFile', 'appendFileSync']) around(o, k, (p) => file(p, true, true));
    for (const k of ['readFile', 'readFileSync', 'createReadStream']) around(o, k, (p) => file(p, false));
  }
  Module.syncBuiltinESMExports();

  // ── talking to other programs ──
  function reach(host, port, label) { const me = running(); if (me) write('out', me.call, me.id, String(host), +port || 0, label, clock() / 1000); }
  const dc = require('diagnostics_channel'), clean = (p) => String(p || '/').split('?')[0].slice(0, 60);
  dc.subscribe('undici:request:create', ({ request }) => { try { const u = new URL(String(request.origin)); reach(u.hostname, u.port || (u.protocol === 'https:' ? 443 : 80), `${request.method} ${clean(request.path)}`); } catch {} });
  const http = require('http');
  // Node hands over a request's body outside the function that asked for it. Whoever listens first is who it belongs to.
  const Message = http.IncomingMessage.prototype, askers = new WeakMap(), { on, emit } = Message;
  const listens = function (name, f) { try { const me = als.getStore(); if (me && !askers.has(this)) askers.set(this, me); } catch {} return on.call(this, name, f); };
  Message.on = Message.addListener = listens;
  Message.emit = function (...a) { const me = als.getStore() ? undefined : askers.get(this); return me ? als.run(me, () => emit.apply(this, a)) : emit.apply(this, a); };
  const ports = new WeakMap(), send = http.ClientRequest.prototype.onSocket;
  http.ClientRequest.prototype.onSocket = function (...a) { try { reach(this.host, ports.get(a[0]) || (this.agent && this.agent.defaultPort) || (this.protocol === 'https:' ? 443 : 80), `${this.method} ${clean(this.path)}`); } catch {} return send.apply(this, a); };
  const cp = require('child_process'), launch = () => { const me = als.getStore(); if (me) write('launch', me.id); };
  for (const k of ['spawnSync', 'execSync', 'execFileSync']) { const f = cp[k]; cp[k] = function (...a) { launch(); return f.apply(this, a); }; }
  const spawn = cp.ChildProcess.prototype.spawn;
  cp.ChildProcess.prototype.spawn = function (...a) { launch(); return spawn.apply(this, a); };
  const net = require('net'), listen = net.Server.prototype.listen, connect = net.Socket.prototype.connect;
  net.Server.prototype.listen = function (...a) { this.once('listening', () => { const at = this.address(); if (at && at.port) write('listen', at.port); }); return listen.apply(this, a); };
  const KNOWN = new Set([5432, 3306, 6379, 27017, 1433, 5672, 9092, 11211, 9200]);
  net.Socket.prototype.connect = function (...a) { try { const o = Array.isArray(a[0]) ? a[0][0] : a[0]; const port = +(o && o.port !== undefined ? o.port : o); if (port) ports.set(this, port); if (KNOWN.has(port)) reach((o && o.host) || 'localhost', port, 'connects'); } catch {} return connect.apply(this, a); };
  // ── a dev server: also follow the scripts it sends to the browser ──
  if (env.CODEMAP_PAGE) try {
    let at = false, ended = false;
    const off = (why) => { if (!ended) { ended = true; write('browser', 'off', String(why).slice(0, 300)); } };
    const passes = fns.push({ rel: 'dev server', line: 0, name: 'passes it on' }) - 1;
    const vite = require(path.join(__dirname, 'browser_vite.cjs')), nextjs = require(path.join(__dirname, 'browser_next.cjs'));
    const page = {
      to: env.CODEMAP_PAGE, root: ROOT, mine, off, oldest: '22.15 or newer (23.5 for version 23)', cache: path.join(DIR, 'vite-' + process.pid),
      attached(name) { at = true; write('browser', 'on', name || 'vite'); },
      on: () => at,
      trouble(e) { off((e && e.message) || e); },
      skip(rel) { write('skip', rel); },
      quietly: (f) => als.exit(f),
      request(req, res, go) {
        const me = { id: passes, call: null };
        me.wake = () => {
          me.wake = null; me.call = ++next;
          const f = fns[passes];
          if (!f.sent) { f.sent = true; write('fn', passes, f.rel, f.line, f.name); }
          write('step', 'calls', me.call, passes, null, -1, clock() / 1000, 'MainThread', `${req.method} ${String(req.originalUrl || req.url).split('?')[0]}`.slice(0, 70));
          res.once('close', () => leave(me, 'gives back', 'status ' + res.statusCode));
        };
        als.run(me, go);
      },
    };
    if (path.basename(process.argv[1] || '') === 'browser_plain.cjs') globalThis.__codemapPlain = page;
    const isNext = !globalThis.__codemapPlain && nextjs.attach(page);
    if (isNext) {                                      // its server runs the same scripts, so they report here, too
      fns[passes].name = 'answers';
      const to = (me) => als.enterWith(me);
      Object.defineProperty(globalThis, '__codemapPage', { enumerable: false, value: {
        f: (rel, list) => { const first = fns.length; for (const [line, name] of list) fns.push({ rel, line, name }); return first; },
        i(id, args) { const up = als.getStore(), me = enter(id, args || {}); me.up = up; to(me); return me; },
        r(me, v) { me.v = v; return v; },
        x(me, e) { me.bad = [e]; return e; },
        o(me) { to(me.up); if (me.bad) leave(me, 'fails', util.types.isNativeError(me.bad[0]) ? me.bad[0].name : 'error'); else leave(me, 'gives back', brief(me.v)); me.v = undefined; },
        z(me, v) { to(me.up); return v; },
        k(me, v) { to(me); return v; },
        n() {}, q() {}, s() {}, t() {},
      } });
    }
    if (isNext || (!globalThis.__codemapPlain && vite.attach(page))) {
      const from = net.Server.prototype.listen;
      net.Server.prototype.listen = function (...a) { this.once('listening', () => { setTimeout(() => { if (!at) off('its settings are read in a way I don\'t know'); }, 500).unref(); }); return from.apply(this, a); };
    }
  } catch (e) { write('browser', 'off', String((e && e.message) || e).slice(0, 300)); }
  process.on('exit', () => { tick(clock()); if (fd !== null) write('bye'); });
})();
