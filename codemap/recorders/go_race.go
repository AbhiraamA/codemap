//go:build race

package codemap_rec

import "runtime"

// quiet hides the recorder's own locking from Go's race detector. Otherwise two goroutines that both pass through
// here would look as if they took turns, and a real race between them would go unnoticed.
func quiet(on bool) {
	if on {
		runtime.RaceDisable()
	} else {
		runtime.RaceEnable()
	}
}
