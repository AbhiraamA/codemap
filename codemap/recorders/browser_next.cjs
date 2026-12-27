'use strict';
// Experimental: Next.js, only while `next dev` is running. Next has no official way in, so this changes one of its own
// functions in memory. When that function isn't where it was, Next runs as usual and codemap says it couldn't follow it.
const fs = require('fs'), path = require('path'), Module = require('module'), http = require('http');
const { instrument, answer, MARK } = require('./browser_vite.cjs');
const SOURCE = /\.[cm]?[jt]sx?$/;

// ── the part that Next runs on each of the project's scripts (it's a webpack loader, which Turbopack understands too) ──
module.exports = function (code) {
  const file = this.resourcePath;
  try {
    const root = process.env.CODEMAP_ROOT.replace(/[\\/]+$/, '') + path.sep, skip = new Set(process.env.CODEMAP_SKIP.split(','));
    if (!file.startsWith(root) || !SOURCE.test(file) || /\.d\.[cm]?ts$/.test(file) || file.slice(root.length).split(path.sep).slice(0, -1).some((d) => skip.has(d))) return code;
    const parser = require(require.resolve('next/dist/compiled/babel/parser', { paths: [this.rootContext || process.cwd(), process.cwd()] }));
    const plugins = ['estree', 'typescript', 'decorators', 'importAttributes'].concat(/\.[cm]?ts$/.test(file) ? [] : ['jsx']);
    const parse = (text) => parser.parse(text, { sourceType: 'module', allowReturnOutsideFunction: true, plugins }).program;
    const got = instrument(code, parse(code), null, file.slice(root.length).split(path.sep).join('/'));
    if (!got) return code;
    parse(got.code);
    this.callback(null, got.code, { ...got.map, sources: [file], sourcesContent: [code] });
    return undefined;
  } catch { return code; }
};

const CLI = /[\\/](?:next[\\/]dist[\\/]bin[\\/]next|\.bin[\\/]next)$/, WANTED = 'async function loadConfig(';

module.exports.attach = function (cm) {
  const words = process.argv.slice(2).filter((a) => !a.startsWith('-'));
  if (CLI.test(process.argv[1] || '')) {
    if (/^(build|start|export|info|lint|telemetry|typegen|upgrade|experimental-\S+)$/.test(words[0] || '') || process.argv.some((a) => /^(-h|--help|-v|--version)$/.test(a))) return false;
    process.env.CODEMAP_NEXT = '1';                    // the programs it starts do the actual work
  } else if (!process.env.CODEMAP_NEXT) return false;
  const state = { to: cm.to, relay: false, quietly: cm.quietly };
  const seen = new WeakSet();
  globalThis.__codemapNext = async (load, args) => {
    const c = await load(...args);
    try {
      if (!c || typeof c !== 'object' || seen.has(c) || !Object.isExtensible(c) || !/dev/.test(String(args[0]))) return c;
      seen.add(c);
      const rules = { ...(c.turbopack && c.turbopack.rules) };
      for (const k of ['*.tsx', '*.ts', '*.jsx', '*.js', '*.mjs']) if (!rules[k]) rules[k] = { loaders: [__filename] };
      c.turbopack = { ...c.turbopack, rules };
      const theirs = c.webpack;
      c.webpack = (config, options) => {
        const out = theirs ? theirs(config, options) : config;
        try { out.module.rules.push({ test: SOURCE, exclude: /node_modules/, enforce: 'pre', use: [{ loader: __filename }] }); } catch (e) { cm.trouble(e); }
        return out;
      };
      c.compress = false;                              // so our one line can go into the page
      cm.attached('next');
    } catch (e) { cm.trouble(e); }
    return c;
  };
  const compile = Module.prototype._compile;
  Module.prototype._compile = function (text, file, ...rest) {
    try {
      if (/[\\/]next[\\/]dist[\\/]server[\\/]config\.js$/.test(file)) {
        if (text.split(WANTED).length === 2) text = text.replace(WANTED, 'async function loadConfig(...a){return globalThis.__codemapNext(__codemapLoad,a)}async function __codemapLoad(');
        else cm.off("this version of Next.js reads its settings in a way I don't know");
      }
    } catch (e) { cm.trouble(e); }
    return compile.call(this, text, file, ...rest);
  };

  const emit = http.Server.prototype.emit;
  http.Server.prototype.emit = function (name, req, res) {
    if (name !== 'request' || !cm.on()) return emit.apply(this, arguments);
    try { if (answer(req, res, state)) return true; mark(res, state); } catch (e) { cm.trouble(e); }
    let r;
    cm.request(req, res, () => { r = emit.apply(this, arguments); });
    return r;
  };
  return true;
};

/* Puts the page's part of the recorder first in each page that's sent. */
function mark(res, state) {
  let looked = false;
  const { write, end, setHeader } = res, tag = `<script src="${MARK}page.js"></script>`;
  const add = (chunk, encoding) => {
    if (looked || !chunk || typeof chunk === 'function') return chunk;
    looked = true;
    try {
      if (!/^text\/html/.test(String(res.getHeader('content-type') || '')) || res.getHeader('content-encoding')) return chunk;
      const text = typeof chunk === 'string' ? chunk : Buffer.from(chunk).toString('latin1'), m = /<head\b[^>]*>/i.exec(text);
      if (!m) return chunk;
      if (!res.headersSent) res.removeHeader('content-length'); else if (res.getHeader('content-length')) return chunk;
      const out = text.slice(0, m.index + m[0].length) + tag + text.slice(m.index + m[0].length);
      return typeof chunk === 'string' ? out : Buffer.from(out, 'latin1');
    } catch { return chunk; }
  };
  res.setHeader = function (k, v) { try { if (/^content-security-policy$/i.test(k)) state.relay = true; } catch {} return setHeader.call(this, k, v); };
  res.write = function (chunk, ...rest) { return write.call(this, add(chunk), ...rest); };
  res.end = function (chunk, ...rest) { return end.call(this, add(chunk), ...rest); };
}
