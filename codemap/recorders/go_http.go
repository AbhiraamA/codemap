//go:build go1.21

package codemap_rec

// Only added to programs that use net/http.

import (
	"net/http"
	"net/url"
	"strconv"
	"time"
)

func init() {
	if dir == "" {
		return
	}
	if t, ok := http.DefaultTransport.(*http.Transport); ok { // called for each request, by the goroutine making it
		usual := t.Proxy
		t.Proxy = func(r *http.Request) (*url.URL, error) {
			outgoing(r)
			if usual == nil {
				return nil, nil
			}
			return usual(r)
		}
	}
}

// outgoing notes a request this program makes to another.
func outgoing(r *http.Request) {
	quiet(true)
	defer quiet(false)
	if f := find(goid()); f != nil {
		port := r.URL.Port()
		if port == "" {
			port = map[string]string{"https": "443"}[r.URL.Scheme]
		}
		if port == "" {
			port = "80"
		}
		p, _ := strconv.Atoi(port)
		put("out", f.call, f.fn, r.URL.Hostname(), p, r.Method+" "+r.URL.Path, float64(time.Now().UnixMicro())/1e6)
	}
}
