/* The recorder built into C and C++ programs. Writes one line of JSON per thing that happens, in the same
   format as every other recorder (see live/feed.py). It must never crash or change the program it's in. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>
#ifdef __linux__
#include <sys/syscall.h>
#include <sys/uio.h>
#endif
#include "c_recorder.h"

#define QUIET __attribute__((no_sanitize("address", "undefined", "thread")))
#define DEPTH 512
#define SLOTS 8192
#define BURST 25                       /* full detail for this many calls per route, every tenth of a second */

struct frame { struct cm_scope *at; const char *sp; long call; int fn; };
static __thread struct frame stack[DEPTH];
static __thread int depth, busy, in_hook;
static __thread char args[600];
static __thread int nargs, args_len, thread_no;
static int out = -2, main_thread_no, threads;
static const char *dir;
static long calls;
static double slow;
static int64_t window;
static struct { int by, fn, n; } routes[SLOTS];
static volatile int lock_word;        /* our own lock: with a pthread one, the race check would think your threads take turns */

/* printf, write and friends take locks of their own inside. The race check would count those as your threads taking
   turns too, and miss real races, so it's told to look away while we work. */
#ifdef CM_RACES
extern void AnnotateIgnoreSyncBegin(const char *file, int line);
extern void AnnotateIgnoreSyncEnd(const char *file, int line);
#define WORK() AnnotateIgnoreSyncBegin(__FILE__, __LINE__)
#define REST() AnnotateIgnoreSyncEnd(__FILE__, __LINE__)
#else
#define WORK() ((void)0)
#define REST() ((void)0)
#endif

static int try_lock(void) { return !__sync_lock_test_and_set(&lock_word, 1); }
static void take_lock(void) { while (!try_lock()) usleep(20); }
static void drop_lock(void) { __sync_lock_release(&lock_word); }

static double now(void) { struct timeval t; gettimeofday(&t, 0); return t.tv_sec + t.tv_usec / 1e6; }
static int64_t ticks(void) {
  struct timespec t;
#ifdef CLOCK_MONOTONIC_COARSE
  clock_gettime(CLOCK_MONOTONIC_COARSE, &t);
#else
  clock_gettime(CLOCK_MONOTONIC, &t);
#endif
  return t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

static int escape(char *to, int room, const char *s, int n) {
  int k = 0;
  for (int i = 0; i < n && s[i] && k < room - 7; i++) {
    unsigned char c = s[i];
    if (c == '"' || c == '\\') { to[k++] = '\\'; to[k++] = c; }
    else if (c < 32 || c == 127) k += snprintf(to + k, room - k, "\\u%04x", c);
    else to[k++] = c;
  }
  to[k] = 0;
  return k;
}

static void put(const char *format, ...) {
  char line[1500];
  va_list v;
  va_start(v, format);
  int n = vsnprintf(line, sizeof line, format, v);
  va_end(v);
  if (n > 0 && n < (int)sizeof line && out >= 0) { ssize_t ignored = write(out, line, n); (void)ignored; }
}

static void open_log(void) {
  char path[700], name[300] = "program", clean[700];
  dir = getenv("CODEMAP_LIVE");
  if (!dir) { out = -1; return; }
  snprintf(path, sizeof path, "%s/%d-%ld.log", dir, (int)getpid(), (long)(now() * 1000));
  out = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0600);
  const char *given = getenv("CODEMAP_NAME");
  if (given) snprintf(name, sizeof name, "%s", given);
  escape(clean, sizeof clean, name, sizeof name);
  put("[\"hello\",%d,%d,\"%s\",\"%s\"]\n", (int)getpid(), (int)getppid(), getenv("CODEMAP_LANG") ? getenv("CODEMAP_LANG") : "C/C++", clean);
}

static void after_fork(void) { out = -2; drop_lock(); }

/* Every tenth of a second: report what was too fast to describe, and check the speed setting. */
static void tick(int64_t t) {
  take_lock();
  if (t - window > 100) {
    window = t;
    for (int i = 0; i < SLOTS; i++) {
      if (routes[i].n > BURST) put("[\"count\",%d,%d,%d]\n", routes[i].by, routes[i].fn, routes[i].n - BURST);
      routes[i].n = 0;
    }
    char path[700], text[32] = "";
    snprintf(path, sizeof path, "%s/speed", dir ? dir : "");
    int fd = open(path, O_RDONLY);
    if (fd >= 0) { ssize_t n = read(fd, text, 31); if (n > 0) slow = atof(text); close(fd); }
  }
  drop_lock();
}

static void pause_here(void) {
  double left = slow;
  while (left > 0) { usleep((left < 0.05 ? left : 0.05) * 1e6); left -= 0.05; if (left > 0) { window = 0; tick(ticks()); if (slow <= 0) return; } }
}

static void memory_start(void);
static void ready(void);
static void memory_report(void);
static void look_for_leaks(void);
static void finish(void) { busy = 1; if (out >= 0) { window = 0; tick(ticks() + 1000); memory_report(); put("[\"bye\"]\n"); } busy = 0; }

/* A server is stopped from outside, so it never reaches its normal end. Report first, then stop as it would have. */
static void stopped(int sig) {
  signal(sig, SIG_DFL);
  if (try_lock()) { drop_lock(); finish(); look_for_leaks(); }
  raise(sig);
}
static void on_stop(int sig) {
  struct sigaction was, now_ = {0};
  if (sigaction(sig, 0, &was) == 0 && was.sa_handler == SIG_DFL && !(was.sa_flags & SA_SIGINFO)) { now_.sa_handler = stopped; sigaction(sig, &now_, 0); }
}

static void begin(void) {
  take_lock();
  if (out == -2) {
    static int once;
    open_log();
    if (!once) { once = 1; atexit(finish); pthread_atfork(0, 0, after_fork); memory_start(); on_stop(SIGTERM); on_stop(SIGINT); }
  }
  drop_lock();
}

QUIET void cm_enter(struct cm_scope *s, struct cm_site *site) {
  s->call = 0; s->detail = 0;
  if (busy) return;
  busy = 1; in_hook = 0;
  WORK();
  if (out == -2) begin();
  if (!thread_no) { thread_no = __sync_add_and_fetch(&threads, 1); if (!main_thread_no) main_thread_no = thread_no; ready(); }
  const char *sp = __builtin_frame_address(0);
  while (depth > 0 && depth <= DEPTH && stack[depth - 1].sp < sp) depth--;      /* frames a longjmp skipped over */
  if (out >= 0) {
    int64_t t = ticks();
    if (t - window > 100) tick(t);
    int by = depth > 0 && depth <= DEPTH ? stack[depth - 1].fn : -1;
    unsigned at = ((unsigned)by * 31u + (unsigned)site->id) % SLOTS;
    int n = __sync_add_and_fetch(&routes[at].n, 1);
    if (n == 1) { routes[at].by = by; routes[at].fn = site->id; }
    if (!site->told) { site->told = 1; put("[\"fn\",%d,\"%s\",%d,\"%s\"]\n", site->id, site->file, site->line, site->name); }
    if (n <= BURST || slow > 0) { s->detail = 1; s->call = __sync_add_and_fetch(&calls, 1); args_len = nargs = 0; args[0] = 0; }
  }
  if (depth < DEPTH) { stack[depth].at = s; stack[depth].sp = sp; stack[depth].call = s->call; stack[depth].fn = site->id; }
  depth++;
  REST();
  busy = 0;
}

static void add(const char *name, const char *value) {
  if (nargs++ > 4 || args_len > 480) return;
  args_len += snprintf(args + args_len, sizeof args - args_len, "%s%s=", nargs > 1 ? ", " : "", name);
  args_len += escape(args + args_len, sizeof args - args_len, value, 80);
}

/* Reads memory that may not be there, without crashing. */
QUIET static int peek(char *to, const char *from, int n) {
#ifdef __linux__
  for (int size = n; size > 0; size = size > 8 ? size / 2 : size - 1) {
    struct iovec a = {to, size}, b = {(void *)from, size};
    if (syscall(SYS_process_vm_readv, getpid(), &a, 1, &b, 1, 0) == size) return size;
    if (errno == EPERM || errno == ENOSYS) break;
  }
#endif
  static int fds[2] = {-1, -1};
  if (fds[0] < 0 && pipe(fds)) return 0;
  int got = 0;
  take_lock();
  while (got < n && write(fds[1], from + got, 1) == 1 && read(fds[0], to + got, 1) == 1) got++;
  drop_lock();
  return got;
}

QUIET static void quoted(const char *name, const char *text, unsigned long size) {
  char raw[40], v[48];
  int n = peek(raw, text, size < 28 ? (int)size : 28), k = 0;
  while (k < n && raw[k]) k++;
  while (k > 0 && k == 28 && ((unsigned char)raw[k - 1] & 0xC0) == 0x80) k--;       /* don't cut a letter in half */
  if (k == 28 && (unsigned char)raw[27] >= 0xC0) k--;
  for (int i = 0; i < k; i++) if ((unsigned char)raw[i] >= 0x80) raw[i] = '?';
  if (n == 0 && size) snprintf(v, sizeof v, "unreadable");
  else snprintf(v, sizeof v, "\"%.*s%s\"", k, raw, k == n && size > 28 ? "..." : "");
  add(name, v);
}

QUIET void cm_text(const char *name, const char *text, unsigned long size) { int was = busy; busy = 1; WORK(); quoted(name, text, size); REST(); busy = was; }

QUIET void cm_arg(const char *name, const void *p, int kind, const char *type) {
  char v[80];
  int was = busy;
  busy = 1;
  WORK();
  switch (kind) {
    case 1: snprintf(v, sizeof v, "%s", *(const char *)p ? "true" : "false"); break;
    case 2: { char c = *(const char *)p; if (c >= 32 && c < 127) snprintf(v, sizeof v, "'%c'", c); else snprintf(v, sizeof v, "%d", c); break; }
    case 13: snprintf(v, sizeof v, "%d", *(const signed char *)p); break;
    case 14: snprintf(v, sizeof v, "%u", *(const unsigned char *)p); break;
    case 23: snprintf(v, sizeof v, "%d", *(const short *)p); break;
    case 24: snprintf(v, sizeof v, "%u", *(const unsigned short *)p); break;
    case 43: snprintf(v, sizeof v, "%d", *(const int *)p); break;
    case 44: snprintf(v, sizeof v, "%u", *(const unsigned *)p); break;
    case 83: snprintf(v, sizeof v, "%lld", (long long)*(const int64_t *)p); break;
    case 84: snprintf(v, sizeof v, "%llu", (unsigned long long)*(const uint64_t *)p); break;
    case 5: snprintf(v, sizeof v, "%g", *(const float *)p); break;
    case 6: snprintf(v, sizeof v, "%g", *(const double *)p); break;
    case 7: { const char *s = *(const char *const *)p; if (s) { quoted(name, s, 29); REST(); busy = was; return; } snprintf(v, sizeof v, "null"); break; }
    case 8: snprintf(v, sizeof v, *(const void *const *)p ? "%.60s" : "null", type); break;
    case 9: snprintf(v, sizeof v, "%lu items", *(const unsigned long *)p); break;
    default: snprintf(v, sizeof v, strchr(type, '*') && p && !*(const void *const *)p ? "null" : "%.60s", type);
  }
  add(name, v);
  REST();
  busy = was;
}

QUIET void cm_go(struct cm_scope *s, struct cm_site *site) {
  int was = busy, top = depth - 2;
  busy = 1;
  WORK();
  char up[24] = "null", who[24] = "MainThread";
  int by = -1;
  if (top >= 0 && top < DEPTH) { by = stack[top].fn; if (stack[top].call) snprintf(up, sizeof up, "%ld", stack[top].call); }
  if (thread_no != main_thread_no) snprintf(who, sizeof who, "thread-%d", thread_no);
  put("[\"step\",\"calls\",%ld,%d,%s,%d,%.6f,\"%s\",\"%s\"]\n", s->call, site->id, up, by, now(), who, args);
  if (slow > 0) pause_here();
  REST();
  busy = was;
}

QUIET void cm_leave(struct cm_scope *s) {
  if (busy) return;
  busy = 1; in_hook = 0;
  WORK();
  int at = depth <= DEPTH ? depth - 1 : -1;
  while (at >= 0 && stack[at].at != s) at--;
  if (at >= 0) depth = at; else if (depth > DEPTH) depth--;
  if (s->detail && out >= 0) {
    put("[\"step\",\"gives back\",%ld,%d,null,-1,%.6f,\"\",\"\"]\n", s->call, at >= 0 ? stack[at].fn : -1, now());
    if (slow > 0) pause_here();
  }
  REST();
  busy = 0;
}

/* ── which function is holding how much memory ──
   Available when the memory checks are on: AddressSanitizer tells us about every malloc and free. */
#ifdef CM_CHECKED
extern int __sanitizer_install_malloc_and_free_hooks(void (*)(const volatile void *, size_t), void (*)(const volatile void *));
extern void __lsan_do_leak_check(void);
#define BLOCKS (1 << 18)
#define HOLDERS 4096
static struct { uintptr_t at; uint32_t size, who; } blocks[BLOCKS];      /* `at` is stored flipped: a plain address would look like someone still using it */
static struct { int fn; long made, bytes, live, live_bytes; } held[HOLDERS];
static volatile int mem_lock;
static int64_t mem_told;

/* On a Mac, a thread's first use of a __thread variable allocates memory, which would bring us back here forever.
   So our hooks stay out until cm_enter has used them on this thread, and step aside while they're set up again as it ends.
   APART keeps the compiler from looking those variables up early, before not_ready() has had its say. */
#define APART __attribute__((noinline))
#ifdef __APPLE__
static pthread_key_t ready_key;
static int ready_made;
static void ready_gone(void *was) { (void)was; }                     /* having one makes the system clear the key first */
static void ready(void) { if (ready_made) pthread_setspecific(ready_key, &ready_key); }
QUIET APART static void wake(void) { *(volatile int *)&in_hook = in_hook; }
QUIET static int not_ready(void) {
  if (!ready_made || !pthread_getspecific(ready_key)) return 1;
  pthread_setspecific(ready_key, 0);
  wake();
  pthread_setspecific(ready_key, &ready_key);
  return 0;
}
#else
static void ready(void) {}
static int not_ready(void) { return 0; }
#endif

QUIET static int holder(int fn) {
  unsigned i = (unsigned)fn % (HOLDERS - 1) + 1;
  for (int k = 0; k < 64; k++, i = i % (HOLDERS - 1) + 1) { if (held[i].fn == fn) return i; if (!held[i].made) { held[i].fn = fn; return i; } }
  return 0;
}
QUIET APART static void count_malloc(const volatile void *p, size_t size) {
  if (busy || in_hook || depth <= 0) return;
  in_hook = 1;
  int fn = stack[(depth <= DEPTH ? depth : DEPTH) - 1].fn;
  while (__sync_lock_test_and_set(&mem_lock, 1)) {}
  int h = holder(fn);
  held[h].made++; held[h].bytes += size;
  unsigned i = ((uintptr_t)p >> 4) * 2654435761u % BLOCKS;
  for (int k = 0; k < 32; k++, i = (i + 1) % BLOCKS)
    if (blocks[i].at <= 1) { blocks[i].at = ~(uintptr_t)p; blocks[i].size = size; blocks[i].who = h; held[h].live++; held[h].live_bytes += size; break; }
  __sync_lock_release(&mem_lock);
  int64_t t = ticks();
  if (t - mem_told > 400) { mem_told = t; memory_report(); }
  in_hook = 0;
}
QUIET static void on_malloc(const volatile void *p, size_t size) { if (p && !not_ready()) count_malloc(p, size); }
QUIET APART static void count_free(const volatile void *p) {
  if (in_hook) return;
  in_hook = 1;
  while (__sync_lock_test_and_set(&mem_lock, 1)) {}
  unsigned i = ((uintptr_t)p >> 4) * 2654435761u % BLOCKS;
  for (int k = 0; k < 32 && blocks[i].at; k++, i = (i + 1) % BLOCKS)
    if (blocks[i].at == ~(uintptr_t)p) { held[blocks[i].who].live--; held[blocks[i].who].live_bytes -= blocks[i].size; blocks[i].at = 1; break; }
  __sync_lock_release(&mem_lock);
  in_hook = 0;
}
QUIET static void on_free(const volatile void *p) { if (p && !not_ready()) count_free(p); }
/* Writing a report takes memory too. That isn't yours, so don't count it. */
extern void __asan_set_error_report_callback(void (*)(const char *));
void __asan_on_error(void) { in_hook = 1; }
void __ubsan_on_report(void) { in_hook = 1; }                        /* this one doesn't say when it's done: see cm_enter and cm_leave */
static void reported(const char *text) { (void)text; in_hook = 0; }
static void memory_start(void) {
#ifdef __APPLE__
  ready_made = pthread_key_create(&ready_key, ready_gone) == 0;
#endif
  __asan_set_error_report_callback(reported);
  __sanitizer_install_malloc_and_free_hooks(on_malloc, on_free);
}
static void look_for_leaks(void) {
#ifdef __linux__
  __lsan_do_leak_check();
#endif
}
static void memory_report(void) {
  for (int i = 1; i < HOLDERS; i++)
    if (held[i].made) put("[\"memory\",%d,%ld,%ld,%ld,%ld]\n", held[i].fn, held[i].made, held[i].bytes, held[i].live, held[i].live_bytes);
}
#else
static void memory_start(void) {}
static void ready(void) {}
static void memory_report(void) {}
static void look_for_leaks(void) {}
#endif
