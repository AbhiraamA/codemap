/* Every C and C++ file in the temporary copy is compiled with this in front. It includes nothing, so it can't change
   how the file it's added to behaves. The work is done in c_recorder.c. */
#ifndef CODEMAP_RECORDER_H
#define CODEMAP_RECORDER_H

#ifdef __cplusplus
extern "C" {
#endif
struct cm_site { int id, line; const char *file, *name; int told; };      /* one per function */
struct cm_scope { long call; int detail; };                               /* one per running call */
void cm_enter(struct cm_scope *, struct cm_site *);
void cm_arg(const char *name, const void *value, int kind, const char *type);
void cm_text(const char *name, const char *text, unsigned long size);
void cm_go(struct cm_scope *, struct cm_site *);
void cm_leave(struct cm_scope *);
#ifdef __cplusplus
}
#endif

/* What kind of value is this? 1 bool, 2 char, 3 signed, 4 unsigned (with its size), 5 float, 6 double, 7 text, 0 other */
#ifdef __cplusplus
extern "C++" {
struct cm_auto {                                      /* leaves when the function does, exceptions included */
  cm_scope s;
  explicit cm_auto(cm_site *site) { cm_enter(&s, site); }
  ~cm_auto() { cm_leave(&s); }
};
#define CM_KIND(T, k) inline void cm_show(const char *n, T const &v, const char *t, int) { cm_arg(n, &v, k, t); }
CM_KIND(bool, 1) CM_KIND(char, 2) CM_KIND(signed char, 13) CM_KIND(unsigned char, 14) CM_KIND(short, 23) CM_KIND(unsigned short, 24)
CM_KIND(int, 43) CM_KIND(unsigned, 44) CM_KIND(long, 83) CM_KIND(unsigned long, 84) CM_KIND(long long, 83) CM_KIND(unsigned long long, 84)
CM_KIND(float, 5) CM_KIND(double, 6) CM_KIND(char *, 7) CM_KIND(const char *, 7)
template <class T> inline void cm_show(const char *n, T *const &v, const char *t, int) { cm_arg(n, &v, 8, t); }
/* std::string, string_view and anything else shaped like them */
template <class T> inline auto cm_show(const char *n, const T &v, const char *, int) -> decltype(cm_text(n, v.data(), v.size())) { cm_text(n, v.data(), v.size()); }
template <class T> inline auto cm_show(const char *n, const T &v, const char *t, long) -> decltype((void)(unsigned long)v.size()) { unsigned long s = v.size(); cm_arg(n, &s, 9, t); }
template <class T> inline void cm_show(const char *n, const T &, const char *t, ...) { cm_arg(n, 0, 0, t); }
}
#define CM_SHOW(n, v, t) cm_show(n, v, t, 0)
#define CM_ENTER(id, line, file, name) static struct cm_site cm_here = {id, line, file, name, 0}; cm_auto cm_now(&cm_here);
#define CM_ARGS(code) if (cm_now.s.detail) { code cm_go(&cm_now.s, &cm_here); }
#else
#define CM_KIND_OF(v) _Generic((v), _Bool: 1, char: 2, signed char: 13, unsigned char: 14, short: 23, unsigned short: 24, int: 43, \
  unsigned: 44, long: 83, unsigned long: 84, long long: 83, unsigned long long: 84, float: 5, double: 6, char *: 7, const char *: 7, default: 0)
#define CM_SHOW(n, v, t) cm_arg(n, &(v), CM_KIND_OF(v), t)
#define CM_ENTER(id, line, file, name) static struct cm_site cm_here = {id, line, file, name, 0}; \
  struct cm_scope cm_now __attribute__((cleanup(cm_leave))); cm_enter(&cm_now, &cm_here);
#define CM_ARGS(code) if (cm_now.detail) { code cm_go(&cm_now, &cm_here); }
#endif
#endif
