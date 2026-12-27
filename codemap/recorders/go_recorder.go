//go:build go1.21

// Package codemap_rec is the recorder built into Go programs, as a package in the temporary copy of the module.
// It writes one line of JSON per thing that happens, in the same format as every other recorder (see live/feed.py).
package codemap_rec

import (
	"os"
	"reflect"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unicode/utf8"
)

const burst = 25 // full detail for this many calls per route, every tenth of a second

type frame struct {
	call int64
	fn   int
	up   *frame
}
type route struct{ by, fn, n int }
type running struct { // which function a goroutine is in
	g    int64
	top  *frame
	next *running
}

// These are plain arrays, not maps, and every function that touches them is marked go:norace. See go_race.go.
var (
	mu     sync.Mutex
	out    *os.File
	dir    = os.Getenv("CODEMAP_LIVE")
	told   [1 << 15]int32
	routes [4096]route
	stacks [1024]*running
	calls  int64
	window atomic.Int64
	slow   atomic.Int64
	mainID int64
	secret = regexp.MustCompile(`(?i)pass(word|wd|phrase)?$|passw|secret|token|api_?key|private_?key|credential|auth(orization)?$|cookie|session_?id`)
)

func init() {
	if dir == "" {
		return
	}
	mainID = goid()
	name := os.Getenv("CODEMAP_NAME")
	if name == "" {
		name = "program"
	}
	f, err := os.OpenFile(dir+"/"+strconv.Itoa(os.Getpid())+"-"+strconv.FormatInt(time.Now().UnixMilli(), 10)+".log", os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		dir = ""
		return
	}
	out = f
	put("hello", os.Getpid(), os.Getppid(), "Go", name)
	go func() { // what was too fast to describe still gets counted when the program goes quiet
		for range time.Tick(200 * time.Millisecond) {
			quiet(true)
			mu.Lock()
			tick(time.Now().UnixMilli())
			mu.Unlock()
			quiet(false)
		}
	}()
}

// put writes one line. It builds the JSON by hand because encoding/json keeps shared state of its own.
//
//go:norace
func put(what ...any) {
	b := make([]byte, 0, 256)
	for i, w := range what {
		b = append(b, "[,"[min(i, 1)])
		switch v := w.(type) {
		case string:
			b = append(b, '"')
			for _, c := range v {
				switch {
				case c == '"' || c == '\\':
					b = append(b, '\\', byte(c))
				case c < 32 || c == 127:
					b = append(b, "\\u00"...)
					b = append(b, "0123456789abcdef"[c>>4], "0123456789abcdef"[c&15])
				default:
					b = utf8.AppendRune(b, c)
				}
			}
			b = append(b, '"')
		case int:
			b = strconv.AppendInt(b, int64(v), 10)
		case int64:
			b = strconv.AppendInt(b, v, 10)
		case float64:
			b = strconv.AppendFloat(b, v, 'f', 6, 64)
		default:
			b = append(b, "null"...)
		}
	}
	out.Write(append(b, "]\n"...))
}

// find gives the function this goroutine is in.
//
//go:norace
func find(g int64) *frame {
	mu.Lock()
	defer mu.Unlock()
	for r := stacks[g&1023]; r != nil; r = r.next {
		if r.g == g {
			return r.top
		}
	}
	return nil
}

//go:norace
func set(g int64, top *frame) {
	mu.Lock()
	defer mu.Unlock()
	at := &stacks[g&1023]
	for *at != nil && (*at).g != g {
		at = &(*at).next
	}
	if *at == nil {
		*at = &running{g: g}
	}
	if (*at).top = top; top == nil {
		*at = (*at).next
	}
}

func goid() int64 {
	var b [32]byte
	n := runtime.Stack(b[:], false)
	id, _ := strconv.ParseInt(strings.Fields(string(b[:n]))[1], 10, 64)
	return id
}

//go:norace
func count(by, id int) int {
	r := &routes[uint(by*31+id)%uint(len(routes))]
	if r.n == 0 {
		r.by, r.fn = by, id
	}
	r.n++
	return r.n
}

//go:norace
func isNew(id int) bool {
	at := uint(id) % uint(len(told))
	for told[at] != 0 && told[at] != int32(id) {
		at = (at + 1) % uint(len(told))
	}
	fresh := told[at] == 0
	told[at] = int32(id)
	return fresh
}

// tick runs every tenth of a second: it reports what was too fast to describe, and checks the speed setting.
//
//go:norace
func tick(t int64) {
	if t-window.Load() < 100 {
		return
	}
	window.Store(t)
	for i := range routes {
		if r := &routes[i]; r.n > 0 {
			if r.n > burst {
				put("count", r.by, r.fn, r.n-burst)
			}
			r.n = 0
		}
	}
	if b, err := os.ReadFile(dir + "/speed"); err == nil {
		s, _ := strconv.ParseFloat(strings.TrimSpace(string(b)), 64)
		slow.Store(int64(s * 1e9))
	}
}

func pause() {
	for left := slow.Load(); left > 0; left -= 5e7 {
		time.Sleep(time.Duration(min(left, 5e7)))
		mu.Lock()
		tick(time.Now().UnixMilli())
		mu.Unlock()
		if slow.Load() == 0 {
			return
		}
	}
}

func nothing() {}

// In is deferred at the top of every function: it notes the start now, and what it returns notes the end.
//
//go:norace
func In(id int, file string, line int, name string, names string, args ...any) func() {
	if dir == "" {
		return nothing
	}
	quiet(true)
	defer quiet(false)
	g := goid()
	top := find(g)
	by := -1
	if top != nil {
		by = top.fn
	}
	mu.Lock()
	tick(time.Now().UnixMilli())
	if isNew(id) {
		put("fn", id, file, line, name)
	}
	detail := count(by, id) <= burst || slow.Load() > 0
	me := &frame{fn: id, up: top}
	if detail {
		calls++
		me.call = calls
	}
	mu.Unlock()
	set(g, me)
	if detail {
		who := "MainThread"
		if g != mainID {
			who = "goroutine-" + strconv.FormatInt(g, 10)
		}
		var up any
		if top != nil && top.call > 0 {
			up = top.call
		}
		put("step", "calls", me.call, id, up, by, float64(time.Now().UnixMicro())/1e6, who, describe(names, args))
		pause()
	}
	return func() {
		quiet(true)
		defer quiet(false)
		kind, data := "gives back", ""
		if detail && panicking() {
			kind, data = "fails", "panic"
		}
		set(g, top)
		if detail {
			put("step", kind, me.call, id, nil, -1, float64(time.Now().UnixMicro())/1e6, "", data)
			pause()
		}
	}
}

func describe(names string, args []any) string {
	var parts []string
	for i, n := range strings.Split(names, ",") {
		if i >= len(args) || i >= 5 {
			break
		}
		if secret.MatchString(n) {
			parts = append(parts, n+"=•••")
		} else {
			parts = append(parts, n+"="+brief(reflect.ValueOf(args[i]), true))
		}
	}
	return strings.Join(parts, ", ")
}

// brief never calls the program's own methods, so looking can't change anything.
func brief(v reflect.Value, deep bool) string {
	switch v.Kind() {
	case reflect.Invalid:
		return "nil"
	case reflect.String:
		s := []rune(v.String())
		if len(s) > 28 {
			return strconv.Quote(string(s[:27]) + "…")
		}
		return strconv.Quote(string(s))
	case reflect.Bool:
		return strconv.FormatBool(v.Bool())
	case reflect.Int, reflect.Int8, reflect.Int16, reflect.Int32, reflect.Int64:
		return strconv.FormatInt(v.Int(), 10)
	case reflect.Uint, reflect.Uint8, reflect.Uint16, reflect.Uint32, reflect.Uint64:
		return strconv.FormatUint(v.Uint(), 10)
	case reflect.Float32, reflect.Float64:
		return strconv.FormatFloat(v.Float(), 'g', 6, 64)
	case reflect.Slice, reflect.Map, reflect.Array:
		if v.Kind() != reflect.Array && v.IsNil() {
			return "nil"
		}
		return v.Type().String() + " (" + strconv.Itoa(v.Len()) + " items)"
	case reflect.Pointer, reflect.Interface:
		if v.IsNil() {
			return "nil"
		}
		if v.Elem().Kind() == reflect.Struct {
			if v.Type().String() == "*http.Request" {
				return v.Elem().FieldByName("Method").String() + " " + v.Elem().FieldByName("URL").Elem().FieldByName("Path").String()
			}
			return v.Elem().Type().Name()
		}
		return v.Type().String()
	case reflect.Struct:
		if !deep {
			return v.Type().Name()
		}
		var some []string
		for i := 0; i < v.NumField() && len(some) < 3; i++ {
			switch v.Field(i).Kind() {
			case reflect.String, reflect.Bool, reflect.Int, reflect.Int64, reflect.Float64:
				n := v.Type().Field(i).Name
				if secret.MatchString(n) {
					some = append(some, n+"=•••")
				} else {
					some = append(some, n+"="+brief(v.Field(i), false))
				}
			}
		}
		return v.Type().Name() + "(" + strings.Join(some, ", ") + ")"
	}
	return v.Type().String()
}

// panicking tells whether the function that is ending was stopped by a panic. It only looks: calling recover() here
// would change how the program behaves.
func panicking() bool {
	var pcs [12]uintptr
	frames := runtime.CallersFrames(pcs[:runtime.Callers(3, pcs[:])])
	for {
		f, more := frames.Next()
		if f.Function == "runtime.gopanic" {
			return true
		}
		if !strings.HasPrefix(f.Function, "runtime.") || !more {
			return false
		}
	}
}
