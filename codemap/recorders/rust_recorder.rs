//! The recorder built into Rust programs, as a small crate that each crate in the temporary copy depends on.
//! Writes one line of JSON per thing that happens, in the same format as every other recorder (see live/feed.py).
#![allow(warnings, clippy::all)]
use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::fmt::{Debug, Write as _};
use std::io::Write as _;
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU32, AtomicU64, AtomicUsize, Ordering::Relaxed};
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const BURST: u32 = 25; // full detail for this many calls per route, every tenth of a second
const SLOTS: usize = 4096;

pub struct Site { pub id: i32, pub line: u32, pub file: &'static str, pub name: &'static str, pub told: AtomicBool, pub costly: AtomicBool }

impl Site {
    pub const fn new(id: i32, line: u32, file: &'static str, name: &'static str) -> Site { Site { id, line, file, name, told: AtomicBool::new(false), costly: AtomicBool::new(false) } }
}

struct Log { file: std::fs::File, dir: String, pid: u32 }
struct Route { by: AtomicI64, me: AtomicI64, n: AtomicU32 }

static LOG: Mutex<Option<Log>> = Mutex::new(None);
static ON: AtomicBool = AtomicBool::new(false);
static CALLS: AtomicU64 = AtomicU64::new(1);
static FRAMES: AtomicU64 = AtomicU64::new(1);
static WINDOW: AtomicU64 = AtomicU64::new(0);
static SLOW_US: AtomicU64 = AtomicU64::new(0);
static ROUTES: [Route; SLOTS] = [const { Route { by: AtomicI64::new(0), me: AtomicI64::new(0), n: AtomicU32::new(0) } }; SLOTS];
static THREADS: AtomicU32 = AtomicU32::new(0);

thread_local! {
    static STACK: RefCell<Vec<(u64, u64, i32)>> = const { RefCell::new(Vec::new()) }; // (frame, call, function)
    static WHO: RefCell<String> = const { RefCell::new(String::new()) };
    static BUSY: Cell<bool> = const { Cell::new(false) };
}

fn now() -> f64 { SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0) }

fn escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 8);
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            c if (c as u32) < 32 || c as u32 == 127 => { let _ = write!(out, "\\u{:04x}", c as u32); }
            c => out.push(c),
        }
    }
    out
}

fn put(line: &str) {
    if let Ok(mut log) = LOG.lock() {
        let pid = std::process::id();
        if log.as_ref().map_or(true, |l| l.pid != pid) {
            let Ok(dir) = std::env::var("CODEMAP_LIVE") else { return };
            let path = format!("{}/{}-{}.log", dir, pid, (now() * 1000.0) as u64);
            let Ok(file) = std::fs::OpenOptions::new().create(true).append(true).open(path) else { return };
            let name = std::env::var("CODEMAP_NAME").unwrap_or_else(|_| "program".into());
            #[cfg(unix)] let up = std::os::unix::process::parent_id();
            #[cfg(not(unix))] let up = 0;
            let mut l = Log { file, dir, pid };
            let _ = l.file.write_all(format!("[\"hello\",{},{},\"Rust\",\"{}\"]\n", pid, up, escape(&name)).as_bytes());
            *log = Some(l);
        }
        if let Some(l) = log.as_mut() { let _ = l.file.write_all(line.as_bytes()); }
    }
}

/// Every tenth of a second: report what was too fast to describe, and check the speed setting.
fn tick(t: u64) {
    if WINDOW.swap(t, Relaxed) == t { return }
    for r in ROUTES.iter() {
        let n = r.n.swap(0, Relaxed);
        if n > BURST { put(&format!("[\"count\",{},{},{}]\n", r.by.load(Relaxed), r.me.load(Relaxed), n - BURST)); }
    }
    let dir = LOG.lock().ok().and_then(|l| l.as_ref().map(|l| l.dir.clone()));
    if let Some(d) = dir {
        let s = std::fs::read_to_string(format!("{}/speed", d)).ok().and_then(|s| s.trim().parse::<f64>().ok()).unwrap_or(0.0);
        SLOW_US.store((s * 1e6) as u64, Relaxed);
    }
    memory_report();
}

fn pause_here() {
    let mut left = SLOW_US.load(Relaxed);
    while left > 0 {
        let some = left.min(50_000);
        std::thread::sleep(Duration::from_micros(some));
        left -= some;
        if left > 0 { tick((now() * 10.0) as u64 + 1); if SLOW_US.load(Relaxed) == 0 { return } }
    }
}

fn quietly<R>(or: R, f: impl FnOnce() -> R) -> R {
    BUSY.try_with(|b| if b.replace(true) { None } else { Some(()) }).ok().flatten().map(|_| { let r = f(); let _ = BUSY.try_with(|b| b.set(false)); r }).unwrap_or(or)
}

fn enter(site: &'static Site) -> (u64, u64, bool) {
    quietly((0, 0, false), || {
        let by = STACK.try_with(|s| s.borrow().last().map_or(-1, |f| f.2)).unwrap_or(-1);
        let r = &ROUTES[(by.wrapping_mul(31).wrapping_add(site.id)) as u32 as usize % SLOTS];
        let mut n = r.n.fetch_add(1, Relaxed) + 1;
        if n <= BURST || n % 16 == 0 { // reading the clock costs more than everything else here, so not on every call
            let t = (now() * 10.0) as u64;
            if t != WINDOW.load(Relaxed) { put(""); tick(t); n = r.n.fetch_add(1, Relaxed) + 1; }
        }
        if n == 1 { r.by.store(by as i64, Relaxed); r.me.store(site.id as i64, Relaxed); }
        if !site.told.swap(true, Relaxed) { put(&format!("[\"fn\",{},\"{}\",{},\"{}\"]\n", site.id, site.file, site.line, site.name)); }
        let detail = n <= BURST || SLOW_US.load(Relaxed) > 0;
        let call = if detail { CALLS.fetch_add(1, Relaxed) } else { 0 };
        let frame = FRAMES.fetch_add(1, Relaxed);
        let _ = STACK.try_with(|s| s.borrow_mut().push((frame, call, site.id)));
        (frame, call, detail)
    })
}

fn go(site: &'static Site, frame: u64, call: u64, args: &str) {
    quietly((), || {
        let (up, by) = STACK.try_with(|s| {
            let s = s.borrow();
            let at = s.iter().rposition(|f| f.0 == frame).unwrap_or(0);
            if at > 0 { (s[at - 1].1, s[at - 1].2) } else { (0, -1) }
        }).unwrap_or((0, -1));
        let who = WHO.try_with(|w| {
            let mut w = w.borrow_mut();
            if w.is_empty() {
                let n = THREADS.fetch_add(1, Relaxed);
                *w = match std::thread::current().name() { Some("main") => "MainThread".into(), Some(x) => x.to_string(), None => format!("thread-{}", n) };
            }
            escape(&w)
        }).unwrap_or_default();
        let up = if up == 0 { "null".to_string() } else { up.to_string() };
        put(&format!("[\"step\",\"calls\",{},{},{},{},{:.6},\"{}\",\"{}\"]\n", call, site.id, up, by, now(), who, escape(args)));
        pause_here();
    })
}

fn leave(id: i32, frame: u64, call: u64, failed: bool) {
    quietly((), || {
        let _ = STACK.try_with(|s| { let mut s = s.borrow_mut(); if let Some(at) = s.iter().rposition(|f| f.0 == frame) { s.remove(at); } });
        if call > 0 {
            put(&format!("[\"step\",\"{}\",{},{},null,-1,{:.6},\"\",\"{}\"]\n", if failed { "fails" } else { "gives back" }, call, id, now(), if failed { "panic" } else { "" }));
            pause_here();
        }
        if id == 0 || STACK.try_with(|s| s.borrow().is_empty()).unwrap_or(false) { tick((now() * 10.0) as u64 + 2); }
    })
}

fn is_on() -> bool {
    if ON.load(Relaxed) { return true }
    let on = std::env::var_os("CODEMAP_LIVE").is_some();
    if on { ON.store(true, Relaxed) }
    on
}

/// Held by each function while it runs. Dropping it, even in a panic, is how we know the function ended.
pub struct Now { site: &'static Site, frame: u64, call: u64 }
impl Now {
    #[inline]
    pub fn new(site: &'static Site, args: impl FnOnce(&mut Args)) -> Now {
        if !is_on() { return Now { site, frame: 0, call: 0 } }
        let (frame, call, detail) = enter(site);
        if detail { go(site, frame, call, &given(site, args).0); }
        Now { site, frame, call }
    }
}
impl Drop for Now { fn drop(&mut self) { if self.frame > 0 { leave(self.site.id, self.frame, self.call, std::thread::panicking()) } } }

/// Wraps the body of an `async fn`. It only counts as running while it's being polled, so work that takes turns
/// on one thread doesn't get mixed up.
pub struct Follow<F> { body: F, given: Args, site: &'static Site, now: Option<Now> }
impl<F> Follow<F> {
    pub fn new(site: &'static Site, given: Args, body: F) -> Self { Follow { body, given, site, now: None } }
}
/// Describes an async function's arguments before its body takes them over.
pub fn given(site: &'static Site, args: impl FnOnce(&mut Args)) -> Args {
    let mut a = Args(String::new(), 0);
    if is_on() && !site.costly.load(Relaxed) {
        let t = std::time::Instant::now();
        quietly((), || args(&mut a));
        if t.elapsed() > Duration::from_micros(300) { site.costly.store(true, Relaxed); } // something huge: once was enough
    }
    a
}
impl<F: std::future::Future> std::future::Future for Follow<F> {
    type Output = F::Output;
    fn poll(self: std::pin::Pin<&mut Self>, cx: &mut std::task::Context<'_>) -> std::task::Poll<F::Output> {
        let me = unsafe { self.get_unchecked_mut() }; // `body` is never moved out
        match &me.now {
            None => { let given = std::mem::take(&mut me.given.0); me.now = Some(Now::new(me.site, |a| a.0 = given)); }
            Some(n) => { let f = (n.frame, n.call, n.site.id); if f.0 > 0 { let _ = STACK.try_with(|s| s.borrow_mut().push(f)); } }
        }
        let got = unsafe { std::pin::Pin::new_unchecked(&mut me.body) }.poll(cx);
        if got.is_ready() { me.now = None; } else if let Some(n) = &me.now {
            let _ = STACK.try_with(|s| { let mut s = s.borrow_mut(); if let Some(at) = s.iter().rposition(|f| f.0 == n.frame) { s.remove(at); } });
        }
        got
    }
}
/// Tells the compiler what an async body returns, without ever running.
pub fn never<T>() -> T { unreachable!() }

/// Text that stops growing at a limit, so describing a huge value stays cheap.
struct Short(String, usize);
impl std::fmt::Write for Short {
    fn write_str(&mut self, s: &str) -> std::fmt::Result {
        for c in s.chars() { if self.1 == 0 { return Err(std::fmt::Error) } self.0.push(c); self.1 -= 1; }
        Ok(())
    }
}
pub struct Args(String, usize);
impl Args {
    pub fn add(&mut self, name: &str, value: String) {
        self.1 += 1;
        if self.1 > 5 { return }
        if self.1 > 1 { self.0.push_str(", ") }
        self.0.push_str(name); self.0.push('='); self.0.push_str(&value);
    }
}
/// `(&&Show(&x)).text("Type")` describes a list by its first few items, prints anything else that can be printed,
/// and otherwise just names the type. The compiler picks the first of the three that fits.
pub struct Show<'a, T: ?Sized>(pub &'a T);
pub trait Items { fn text(&self, kind: &str) -> String; }
fn items<T: Debug>(v: &[T]) -> String {
    if std::any::type_name::<T>() == "u8" { // bytes are usually text
        let some: Vec<u8> = v.iter().take(28).map(|b| unsafe { *(b as *const T as *const u8) }).collect();
        let text = String::from_utf8_lossy(&some).into_owned();
        if !text.chars().take(24).any(|c| c == '\u{fffd}' || (c as u32) < 9) { return format!("{:?}{}", text, if v.len() > 28 { format!("… {} bytes", v.len()) } else { String::new() }) }
        return format!("{} bytes", v.len());
    }
    let mut s = String::from("[");
    for (i, x) in v.iter().take(3).enumerate() { if i > 0 { s.push_str(", ") } s.push_str(&short(x, 20)); }
    s + &(if v.len() > 3 { format!(", … {} in all]", v.len()) } else { "]".into() })
}
macro_rules! lists { ($($t:ty),*) => { $(impl<T: Debug> Items for &Show<'_, $t> { fn text(&self, _: &str) -> String { items(&self.0[..]) } })* } }
lists!(&[T], &mut [T], Vec<T>, &Vec<T>, &mut Vec<T>, Box<[T]>);
impl<T: Debug, const N: usize> Items for &Show<'_, [T; N]> { fn text(&self, _: &str) -> String { items(&self.0[..]) } }
impl<T: Debug, const N: usize> Items for &Show<'_, &[T; N]> { fn text(&self, _: &str) -> String { items(&self.0[..]) } }

pub trait Printable { fn text(&self, kind: &str) -> String; }
impl<T: Debug + ?Sized> Printable for &&Show<'_, T> { fn text(&self, _: &str) -> String { short(self.0, 48) } }
fn short<T: Debug + ?Sized>(x: &T, most: usize) -> String {
    let mut s = Short(String::new(), most);
    if write!(s, "{:?}", x).is_err() { s.0.push('…') }
    hide(&s.0)
}
/// `User { name: "a", password: "b" }` -> `User { name: "a", password: ••• }`
fn hide(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut rest = s;
    while let Some(at) = rest.find(": ") {
        let (before, after) = (&rest[..at], &rest[at + 2..]);
        let name = before.rsplit(|c: char| !(c.is_alphanumeric() || c == '_')).next().unwrap_or("").to_lowercase();
        out.push_str(before);
        out.push_str(": ");
        rest = after;
        if ["passw", "secret", "token", "api_key", "apikey", "private_key", "credential", "cookie", "session_id"].iter().any(|w| name.contains(w)) || name.ends_with("pass") || name.ends_with("auth") {
            out.push_str("•••");
            let (mut quoted, mut deep, mut end) = (false, 0, after.len());
            for (i, c) in after.char_indices() {
                match c {
                    '"' => quoted = !quoted,
                    '(' | '[' | '{' if !quoted => deep += 1,
                    ')' | ']' | '}' if !quoted => { if deep == 0 { end = i; break } deep -= 1 }
                    ',' if !quoted && deep == 0 => { end = i; break }
                    _ => {}
                }
            }
            rest = &after[end..];
        }
    }
    out.push_str(rest);
    out
}
pub trait Unprintable { fn text(&self, kind: &str) -> String; }
impl<T: ?Sized> Unprintable for Show<'_, T> { fn text(&self, kind: &str) -> String { kind.to_string() } }

// ── which function is holding how much memory ──
struct Held { made: u64, bytes: u64, live: i64, live_bytes: i64 }
static HELD: Mutex<Option<(HashMap<i32, Held>, HashMap<usize, (i32, usize)>)>> = Mutex::new(None);
fn allocated(at: usize, size: usize) {
    quietly((), || {
        let who = STACK.try_with(|s| s.try_borrow().ok().and_then(|s| s.last().map(|f| f.2))).ok().flatten();
        let Some(who) = who else { return };
        if let Ok(mut g) = HELD.try_lock() {
            let (held, blocks) = g.get_or_insert_with(Default::default);
            let h = held.entry(who).or_insert(Held { made: 0, bytes: 0, live: 0, live_bytes: 0 });
            h.made += 1; h.bytes += size as u64; h.live += 1; h.live_bytes += size as i64;
            blocks.insert(at, (who, size));
        }
    })
}
fn freed(at: usize) {
    quietly((), || {
        if let Ok(mut g) = HELD.try_lock() {
            if let Some((held, blocks)) = g.as_mut() {
                if let Some((who, size)) = blocks.remove(&at) { if let Some(h) = held.get_mut(&who) { h.live -= 1; h.live_bytes -= size as i64; } }
            }
        }
    })
}
fn memory_report() {
    let lines: Vec<String> = HELD.try_lock().ok().and_then(|g| g.as_ref().map(|(held, _)| held.iter()
        .map(|(id, h)| format!("[\"memory\",{},{},{},{},{}]\n", id, h.made, h.bytes, h.live, h.live_bytes)).collect())).unwrap_or_default();
    for l in lines { put(&l) }
}
/// Put in front of the normal allocator in programs that don't choose their own.
pub struct Counting;
unsafe impl std::alloc::GlobalAlloc for Counting {
    unsafe fn alloc(&self, l: std::alloc::Layout) -> *mut u8 { let p = unsafe { std::alloc::System.alloc(l) }; if ON.load(Relaxed) && !p.is_null() { allocated(p as usize, l.size()); } p }
    unsafe fn dealloc(&self, p: *mut u8, l: std::alloc::Layout) { if ON.load(Relaxed) { freed(p as usize); } unsafe { std::alloc::System.dealloc(p, l) } }
}
