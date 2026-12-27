'use strict';
// Adds recording to the scripts a Vite dev server sends to the browser. It all happens in memory: no file is changed,
// and nothing here is loaded for a build. If any of it stops working, Vite carries on as if codemap weren't there.
const fs = require('fs'), path = require('path'), Module = require('module');

// ── adding recording to one script ──
const DIGITS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const vlq = (n) => { let s = ''; n = n < 0 ? (-n << 1) | 1 : n << 1; do { let d = n & 31; n >>>= 5; if (n) d |= 32; s += DIGITS[d]; } while (n); return s; };
function finder(text) {                                // position -> [line, column], both from 0
  const starts = [0];
  for (let i = text.indexOf('\n'); i >= 0; i = text.indexOf('\n', i + 1)) starts.push(i + 1);
  return (at) => { let a = 0, b = starts.length; while (b - a > 1) { const c = (a + b) >> 1; if (starts[c] <= at) a = c; else b = c; } return [a, at - starts[a]]; };
}
const FUNCTION = /^(FunctionDeclaration|FunctionExpression|ArrowFunctionExpression)$/;
const NOT_THEIRS = /^\$Refresh|^_hoisted|^__vite|^_sfc_/;
// When the page's part is missing, the script has to run just the same.
const ALONE = '{f(){return 0},i(){},r(m,v){return v},x(m,e){return e},o(){},z(m,v){return v},k(m,v){return v},n(){},q(){},s(){},t(){}}';

function names(p, out) {                               // a parameter -> the names it creates
  if (!p) return;
  if (p.type === 'Identifier') { if (p.name !== 'this') out.push(p.name); }
  else if (p.type === 'ObjectPattern') p.properties.forEach((q) => names(q.value || q.argument, out));
  else if (p.type === 'ArrayPattern') p.elements.forEach((q) => names(q, out));
  else if (p.type === 'AssignmentPattern') names(p.left, out);
  else if (p.type === 'RestElement') names(p.argument, out);
}
function nameOf(n, up, key, owner) {
  if (n.id && n.id.name) return n.id.name;
  const label = (k) => (k ? k.name || (typeof k.value === 'string' && !/[./\\]/.test(k.value) ? k.value : null) : null);
  if (up.type === 'VariableDeclarator' && key === 'init') return up.id.name || null;
  if (up.type === 'AssignmentExpression' && key === 'right') return up.left.name || label(up.left.property);
  if (key === 'value' && /^(Property|ObjectProperty)$/.test(up.type)) return up.kind && up.kind !== 'init' ? null : label(up.key);
  if (key === 'value' && /^(MethodDefinition|PropertyDefinition)$/.test(up.type)) return up.kind === 'get' || up.kind === 'set' ? null : (owner ? owner + '.' : '') + (label(up.key) || '?');
  if (up.type === 'CallExpression' && key === 'arguments' && up.arguments[0] === n && /^(memo|forwardRef|useCallback|debounce|throttle|observer)$/.test(label(up.callee) || label(up.callee.property) || '')) return up.assigned || null;
  return null;
}

/* code, its syntax tree and its source map -> the same code with recording added, on the same lines, and a map back.
   `more`: text to go first; `mark`, to tell scripts apart that share one set of names; `above`, lines of the file before this. */
function instrument(code, tree, map, rel, more = {}) {
  const mark = more.mark || '', cm = '__cm' + mark, first = '__cmf' + mark, ready = '__cmg' + mark;
  const at = finder(code), origins = map && map.mappings ? new Module.SourceMap({ version: 3, names: [], ...map }) : null;
  const component = /\.(vue|svelte|astro)$/.exec(rel), own = path.basename(rel).replace(/\.\w+$/, '');
  const lineOf = (pos) => {
    if (pos == null) return null;
    const [l, c] = at(pos);
    if (!origins) return l + 1 + (more.above || 0);
    const e = origins.findEntry(l, c);
    return e && e.generatedLine === l && e.originalLine != null ? e.originalLine + 1 : null;
  };
  const cuts = [], made = [], stack = [];              // stack: the variable of each function we're inside, or null
  const cut = (pos, side, text) => cuts.push([pos, side, text, cuts.length]);
  const inside = () => { for (let i = stack.length - 1; i >= 0; i--) if (stack[i]) return stack[i].v || null; return null; };
  function body(n, open, close, wrap) {
    const b = n.body;
    if (b.type === 'BlockStatement') {
      const rules = (b.directives || b.body.filter((x) => x.directive)).slice(-1)[0];
      cut(rules ? rules.end : b.start + 1, 1, (rules ? ';' : '') + open);
      cut(b.end - 1, -1, close);
    } else {                                           // an arrow that gives back one expression
      const last = n.returnType || n.params[n.params.length - 1];
      cut(code.indexOf('=>', last ? last.end : n.start) + 2, 1, `{${open}return ${wrap || ''}(`);
      cut(n.end, -1, `)${wrap ? ')' : ''}${close}}`);
    }
  }
  function go(n, up, key, owner) {
    if (!n || typeof n.type !== 'string') return;
    let entered = false;
    if (up.type === 'VariableDeclarator' && n.type === 'CallExpression') n.assigned = up.id.name;
    if (/^Class(Declaration|Expression)$/.test(n.type)) owner = (n.id && n.id.name) || (up.type === 'VariableDeclarator' && up.id.name) || '';
    if (FUNCTION.test(n.type)) {
      entered = true;
      let name = nameOf(n, up, key, owner), line = name && (lineOf(n.start) || lineOf(n.id && n.id.start) || lineOf(up.key && up.key.start) || lineOf(n.body.start)), args = true;
      const part = component && ((name === '_sfc_render' && !line) || (n.params[0] && n.params[0].name === '$$anchor' && !inside()));
      if (part) { name = '<' + own + '>'; line = 1; args = false; }
      else if (name && !NOT_THEIRS.test(name)) name += '()';
      else name = null;
      n.params.forEach((p) => go(p, n, 'params', owner));      // these run before the body, so they're not inside it
      // Next.js moves functions like these somewhere else, and sends along whatever they use from around them.
      const apart = n.body.type === 'BlockStatement' && n.body.body.some((x) => /^use (server|cache)/.test(x.directive || ''));
      const from = apart ? null : inside(), v = '$cm' + stack.length + '_' + made.length;
      if (n.generator) stack.push(apart ? {} : null);
      else if (name && line) {
        const given = [];
        if (args) n.params.forEach((p) => names(p, given));
        body(n, `const ${v}=${ready}().i(${first}+${made.length},${given.length ? `{${[...new Set(given)].join(',')}}` : 'null'}${from ? ',' + from : ''});try{`,
          `}catch($e){throw ${cm}.x(${v},$e)}finally{${cm}.o(${v})}`, `${cm}.r(${v},`);
        made.push([line, name]);
        stack.push({ v, name });
      } else if ((from || n.async) && calls(n.body)) {  // a nameless callback: what it calls belongs to whoever made it
        const w = '$cn' + cuts.length;
        if (n.async) { body(n, `const ${w}=${ready}().s(${from || ''});try{`, `}finally{${cm}.t(${w})}`); stack.push({ v: w, silent: true }); }
        else { body(n, `const ${w}=${cm}.n(${from});try{`, `}finally{${cm}.q(${w})}`); stack.push({ v: from, quiet: true }); }
      } else stack.push(apart ? {} : null);
    } else {
      const me = stack[stack.length - 1];
      if (me && me.v && !me.quiet) {
        if (n.type === 'ReturnStatement' && n.argument && !me.silent) { cut(n.start + 6, 1, ` ${cm}.r(${me.v},(`); cut(n.argument.end, -1, '))'); }
        else if (n.type === 'AwaitExpression') { cut(n.start, 1, `${cm}.k(${me.v},`); cut(n.argument.start, 1, `${cm}.z(${me.v},(`); cut(n.end, -1, ')))'); }
        else if (n.type === 'CatchClause') cut(n.body.start + 1, 1, `${cm}.k(${me.v});`);
      }
    }
    for (const k in n) {
      if (entered && k !== 'body') continue;
      const c = n[k];
      if (Array.isArray(c)) { for (const x of c) if (x && typeof x === 'object') go(x, n, k, owner); } else if (c && typeof c === 'object' && k !== 'loc') go(c, n, k, owner);
    }
    if (entered) stack.pop();
  }
  go(tree, { type: '' }, '', '');
  if (!cuts.length) return null;
  // At the same spot: close before opening, inner functions first when closing and last when opening.
  cuts.sort((x, y) => x[0] - y[0] || x[1] - y[1] || (x[1] < 0 ? y[3] - x[3] : x[3] - y[3]));
  let out = '', p = 0, col = 0;
  const rows = [[]];
  const put = (s, from) => {
    const mark = (pos) => { const [l, c] = at(pos); rows[rows.length - 1].push([col, l, c]); };
    if (from !== undefined) mark(from);
    for (let i = s.indexOf('\n'), a = 0; ; a = i + 1, i = s.indexOf('\n', a)) {
      if (i < 0) { col += s.length - a; break; }
      rows.push([]); col = 0;
      if (from !== undefined && from + i + 1 < code.length) mark(from + i + 1);
    }
    out += s;
  };
  // A function can be called before its own file has run, when files import each other. So this is a function, too.
  const start = `${more.first || ''}var ${cm},${first};function ${ready}(){if(!${cm}){${cm}=globalThis.__codemapPage||${ALONE};${first}=${cm}.f(${ascii(rel)},${ascii(made)})}return ${cm}}`;
  const rules = (tree.directives || tree.body.filter((x) => x.directive)).slice(-1)[0];
  if (rules) cuts.unshift([rules.end, 1, ';' + start]); else put(start);
  for (const [pos, , text] of cuts) { put(code.slice(p, pos), p); put(text); p = pos; }
  put(code.slice(p), p);
  let sl = 0, sc = 0;
  const mappings = rows.map((r) => { let g = 0; return r.map(([a, l, c]) => { const s = vlq(a - g) + 'A' + vlq(l - sl) + vlq(c - sc); g = a; sl = l; sc = c; return s; }).join(','); }).join(';');
  return { code: out, made, map: { version: 3, sources: [path.basename(rel)], names: [], mappings } };
}
const ascii = (v) => JSON.stringify(v).replace(/[\u007f-\uffff]/g, (c) => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'));
function calls(n) {                                    // does this function set anything off?
  let found = false;
  (function look(x) {
    if (found || !x || typeof x !== 'object') return;
    if (/^(CallExpression|NewExpression|AwaitExpression)$/.test(x.type)) { found = true; return; }
    for (const k in x) if (k !== 'loc') { const c = x[k]; if (Array.isArray(c)) c.forEach(look); else if (c && typeof c === 'object') look(c); }
  })(n);
  return found;
}

// ── the plugin ──
const MARK = '/@codemap/', HERE = /^(::1|::ffff:127\.\d+\.\d+\.\d+|127\.\d+\.\d+\.\d+)$/;
const SCRIPT = /\.(?:[cm]?[jt]sx?|vue|svelte)$/;
const pageScript = () => fs.readFileSync(path.join(__dirname, 'browser_page.js'), 'utf8');

/* What both the plugin and the server for plain pages answer themselves: our script, and events on their way to codemap. */
function answer(req, res, state) {
  const url = String(req.url || '').split('?')[0], i = url.indexOf(MARK);
  if (i < 0) return false;
  const what = url.slice(i + MARK.length), local = HERE.test(req.socket.remoteAddress || '') && req.headers['sec-fetch-site'] !== 'cross-site';
  const done = (code, type, body) => { res.statusCode = code; if (type) res.setHeader('Content-Type', type); res.setHeader('Cache-Control', 'no-store'); res.end(body || ''); };
  if (what === 'page.js') {
    // Another device on the network, or another website, gets nothing from us. The app works there as usual.
    const where = { direct: state.to, same: url.slice(0, i) + MARK + state.to.split('/').pop(), relay: !!state.relay };
    done(200, 'text/javascript; charset=utf-8', local ? `try{${pageScript().replace('__WHERE__', () => JSON.stringify(where))}\n}catch{}` : '');
    return true;
  }
  if (what !== state.to.split('/').pop() || req.method !== 'POST') { done(404); return true; }
  if (!local) { done(403); return true; }
  const to = new URL(state.to), parts = [];
  let size = 0;
  req.on('data', (c) => { size += c.length; if (size <= 4000000) parts.push(c); });
  req.on('error', () => {});
  req.on('end', () => {
    if (size > 4000000) return done(413);
    state.quietly(() => {
      const on = require('http').request({ host: to.hostname, port: to.port, path: to.pathname, method: 'POST', headers: { 'Content-Type': 'text/plain', 'Content-Length': size, 'User-Agent': req.headers['user-agent'] || '' } }, (r) => { r.resume(); done(r.statusCode); });
      on.on('error', () => done(502));
      on.end(Buffer.concat(parts));
    });
  });
  return true;
}

function plugin(cm) {
  let importable = null;
  const state = { to: cm.to, relay: false, quietly: cm.quietly };
  const lost = (e) => { cm.trouble(e); return undefined; };
  const safe = (f) => function (...a) { try { const r = f.apply(this, a); return r && typeof r.then === 'function' ? r.catch(lost) : r; } catch (e) { return lost(e); } };
  const followed = (file) => file.startsWith(cm.root) && SCRIPT.test(file) && cm.mine(file);
  return {
    name: 'codemap', enforce: 'post', apply: (c, env) => env.command === 'serve' && !env.isPreview,
    config: safe(() => (cm.cache ? { cacheDir: cm.cache } : undefined)),   // so the project's own cache isn't thrown away
    configResolved: safe((c) => {
      const h = c.server && c.server.headers;
      if (h && Object.keys(h).some((k) => /^content-security-policy$/i.test(k))) state.relay = true;
    }),
    configureServer: safe((server) => {
      server.middlewares.use((req, res, next) => {
        let took = false;
        try { took = answer(req, res, state); } catch (e) { cm.trouble(e); }
        if (took) return;
        try {
          const real = res.setHeader;                  // a strict page only lets itself be talked to: go through it
          res.setHeader = function (k, v) { try { if (/^content-security-policy$/i.test(k)) state.relay = true; } catch {} return real.call(this, k, v); };
        } catch {}
        cm.request(req, res, next);
      });
      cm.attached();
    }),
    resolveId: safe((id) => (id === MARK + 'page.js' ? id : undefined)),
    load: safe((id) => (id === MARK + 'page.js' ? '/* answered by codemap */' : undefined)),
    transformIndexHtml: {
      order: 'pre',
      handler: safe((html) => {
        if (/http-equiv=["']?content-security-policy/i.test(html)) state.relay = true;
        return [{ tag: 'script', attrs: { src: (cm.base || '/').replace(/\/$/, '') + MARK + 'page.js' }, injectTo: 'head-prepend' }];
      }),
    },
    transform: safe(async function (code, id, options) {
      const [file, query] = id.split('?');
      if ((options && options.ssr) || (this.environment && this.environment.config && this.environment.config.consumer === 'server')) return undefined;
      if (!followed(path.normalize(file)) || /(^|&)(type=style|raw|url|worker|sharedworker)\b/.test(query || '')) return undefined;
      const rel = path.normalize(file).slice(cm.root.length).split(path.sep).join('/');
      try {
        // Pages that another program writes don't get our script through their HTML, so each file asks for it as well.
        if (importable === null) importable = !!(await this.resolve(MARK + 'page.js').catch(() => null));
        const got = instrument(code, this.parse(code), this.getCombinedSourcemap(), rel, { first: importable ? `import ${JSON.stringify(MARK + 'page.js')};` : '' });
        if (!got) return undefined;
        this.parse(got.code);                          // if what we made isn't valid, the script runs as it was
        return { code: got.code, map: got.map };
      } catch (e) { cm.skip(rel, e); return undefined; }
    }),
  };
}

// ── getting into Vite, without changing its settings file ──
const CLI = /[\\/](?:vite[\\/]bin[\\/]vite\.js|\.bin[\\/]vite)$/, SETTINGS = /[\\/]vite\.config\.[cm]?[jt]s(?:\.timestamp-[^/\\?]*)?(?:$|\?)|[\\/]browser_empty\.config\.mjs/;
const OURS = '?codemap-settings';

function attach(cm) {
  const args = process.argv.slice(2), word = args.find((a, i) => !a.startsWith('-') && !/^(-c|--config|--port|--mode|-m|-l|--logLevel|--base|--host|--open)$/.test(args[i - 1] || ''));
  if (!CLI.test(process.argv[1] || '')) return false;
  if (/^(build|preview|optimize)$/.test(word || '') || args.some((a) => /^(-h|--help|-v|--version)$/.test(a))) return false;
  if (!Module.registerHooks) { cm.off(`it needs Node ${cm.oldest}, and this is ${process.version}`); return false; }
  const add = (settings) => async (...a) => {
    const c = typeof settings === 'function' ? await settings.apply(undefined, a) : await settings;
    try { if (c && typeof c === 'object') { cm.base = c.base && /^\//.test(c.base) ? c.base : '/'; return { ...c, plugins: [...(Array.isArray(c.plugins) ? c.plugins : c.plugins ? [c.plugins] : []), plugin(cm)] }; } } catch (e) { cm.trouble(e); }
    return c;
  };
  globalThis.__codemapSettings = add;
  Module.registerHooks({
    load(url, ctx, next) {
      let ours = false;
      try { ours = url.startsWith('file:') && SETTINGS.test(url) && !url.endsWith(OURS); } catch {}
      if (ours) return { format: 'module', shortCircuit: true, source: `import * as m from ${JSON.stringify(url + OURS)};export default globalThis.__codemapSettings(m.default&&m.default.__esModule?m.default.default:m.default);` };
      return next(url.endsWith(OURS) ? url.slice(0, -OURS.length) : url, ctx);
    },
  });
  const load = Module._load;                           // older versions of Vite read some settings files this way
  Module._load = function (name, ...rest) {
    const m = load.call(this, name, ...rest);
    try { if (typeof name === 'string' && SETTINGS.test(name) && m) return { __esModule: true, default: add(m.__esModule ? m.default : m) }; } catch (e) { cm.trouble(e); }
    return m;
  };
  try {                                                // no settings file at all: give it an empty one of ours
    const from = path.resolve(word && !/^(dev|serve)$/.test(word) ? word : args.filter((a) => !a.startsWith('-'))[1] || '.');
    const dir = fs.existsSync(from) && fs.statSync(from).isDirectory() ? from : process.cwd();
    if (!args.some((a) => /^(-c|--config)(=|$)/.test(a)) && !['js', 'mjs', 'ts', 'cjs', 'mts', 'cts'].some((e) => fs.existsSync(path.join(dir, 'vite.config.' + e))))
      process.argv.push('--config', path.join(__dirname, 'browser_empty.config.mjs'));
  } catch (e) { cm.trouble(e); }
  return true;
}
module.exports = { attach, instrument, answer, plugin, MARK };
