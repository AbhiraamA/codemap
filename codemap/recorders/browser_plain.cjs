'use strict';
// A small web server for plain pages: `codemap watch index.html`. It sends what's in the page's folder, and adds recording
// to the page's own scripts on their way out. Only this computer can reach it, and no file is changed.
const fs = require('fs'), path = require('path'), http = require('http');
const { instrument, answer } = require('./browser_vite.cjs');
const cm = globalThis.__codemapPlain;                  // from node_recorder.cjs. Without it, this only sends files
const TYPES = {
  html: 'text/html', htm: 'text/html', js: 'text/javascript', mjs: 'text/javascript', css: 'text/css', json: 'application/json', map: 'application/json',
  svg: 'image/svg+xml', png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', gif: 'image/gif', webp: 'image/webp', avif: 'image/avif', ico: 'image/x-icon',
  woff: 'font/woff', woff2: 'font/woff2', ttf: 'font/ttf', txt: 'text/plain', xml: 'text/xml', pdf: 'application/pdf', wasm: 'application/wasm',
  mp3: 'audio/mpeg', wav: 'audio/wav', mp4: 'video/mp4', webm: 'video/webm', webmanifest: 'application/manifest+json',
};
const page = fs.realpathSync(process.argv[2]), folder = path.dirname(page) + path.sep;
let parser = null, scripts = 0;
try { parser = require('internal/deps/acorn/acorn/dist/acorn'); } catch { if (cm) cm.off(`the parser inside Node ${process.version} isn't where I expect it`); }
if (cm && parser) cm.attached('page server');

function parse(code) {                                 // a page's script can be of the old kind or a module
  try { return parser.parse(code, { ecmaVersion: 'latest', sourceType: 'script' }); } catch { return parser.parse(code, { ecmaVersion: 'latest', sourceType: 'module' }); }
}
function record(code, file, above) {
  if (!cm || !parser || !cm.mine(file)) return code;
  const rel = file.slice(cm.root.length).split(path.sep).join('/');
  try {
    const got = instrument(code, parse(code), null, rel, { mark: '_' + ++scripts, above });
    if (!got) return code;
    parse(got.code);
    return got.code;
  } catch { cm.skip(rel); return code; }
}
const SCRIPT = /(<script\b(?:[^>"']|"[^"]*"|'[^']*')*>)([\s\S]*?)(<\/script\s*>)/gi;
function html(text, file) {
  if (!cm || !parser) return text;
  const out = text.replace(SCRIPT, (all, open, code, close, at) => {
    if (/\ssrc\s*=/i.test(open) || !code.trim() || !/\stype\s*=\s*["']?(module|text\/javascript|application\/javascript)\b/i.test(open) && /\stype\s*=/i.test(open)) return all;
    const got = record(code, file, text.slice(0, at + open.length).split('\n').length - 1);
    return /<\/script/i.test(got) ? all : open + got + close;
  });
  const ours = '<script src="/@codemap/page.js"></script>', m = /<head\b[^>]*>/i.exec(out) || /<html\b[^>]*>/i.exec(out) || /<!doctype[^>]*>/i.exec(out);
  return m ? out.slice(0, m.index + m[0].length) + ours + out.slice(m.index + m[0].length) : ours + out;
}

const state = cm && { to: cm.to, relay: false, quietly: cm.quietly };
const server = http.createServer((req, res) => {
  try {
    if (cm && answer(req, res, state)) return undefined;
    const no = (code) => { res.statusCode = code; res.end(String(code)); };
    if (!/^(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$/.test(req.headers.host || '')) return no(403);
    if (req.method !== 'GET' && req.method !== 'HEAD') return no(405);
    let file = path.join(folder, decodeURIComponent(req.url.split('?')[0]));
    if (fs.existsSync(file) && fs.statSync(file).isDirectory()) file = path.join(file, 'index.html');
    if (!fs.existsSync(file)) return no(404);
    file = fs.realpathSync(file);                      // a link inside the folder can't lead out of it
    if (!file.startsWith(folder) || file.slice(folder.length).split(path.sep).some((d) => d[0] === '.')) return no(404);
    const kind = path.extname(file).slice(1).toLowerCase(), type = TYPES[kind] || 'application/octet-stream';
    let body = fs.readFileSync(file);
    if (type === 'text/html' || type === 'text/javascript') {
      const text = body.toString('utf8');
      if (!text.includes('\ufffd')) body = Buffer.from(type === 'text/html' ? html(text, file) : record(text, file));
    }
    res.setHeader('Content-Type', type === 'text/javascript' || type === 'text/css' ? type + '; charset=utf-8' : type);
    res.setHeader('Cache-Control', 'no-store');
    return res.end(req.method === 'HEAD' ? undefined : body);
  } catch { res.statusCode = 500; return res.end(); }
});
let port = +process.env.PORT || 8000;
const last = process.env.PORT ? port : port + 50;
server.on('error', (e) => { if (e.code === 'EADDRINUSE' && port < last) server.listen(++port, '127.0.0.1'); else { console.error(e.message); process.exit(1); } });
server.on('listening', () => console.log(`Open http://localhost:${port}/${path.basename(page) === 'index.html' ? '' : encodeURIComponent(path.basename(page))}`));
server.listen(port, '127.0.0.1');
