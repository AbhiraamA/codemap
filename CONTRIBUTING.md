# Working on codemap

The rules every change has to follow are in [AGENTS.md](AGENTS.md).

Codemap uses only Python's standard library, so there's nothing to install:

```
python -m codemap                              run it from this folder
python -m unittest discover -s tests -t .      run the tests
python tools/single_file.py                    make dist/codemap.pyz
ruff check . && ruff format .                  tidy up before you commit
```

Tests for a language are skipped if its compiler isn't installed. Elixir and Erlang need Erlang 27 or newer.

## How it fits together

```
codemap/
  cli.py menu.py          what you typed, or picked, and where it goes
  project.py model.py     a project: its files, its functions, and the links between them
  readers/                source code  ->  functions and calls. Never runs anything
  views/                  functions and calls  ->  maps, trees and lists
  compiled/               builds a temporary copy of C, C++, C#, Rust, Go, Java and Kotlin programs with recording added
  recorders/              the code that runs inside the programs being watched, one per language (Java and Kotlin share one)
  live/                   starts programs, collects what the recorders say, draws the live screens
  trace/                  the older run-then-report command
  agent/                  record, show and compare: the same recording, saved and answered as short text for coding agents
```

`python -m codemap` works on this folder too. It's a good way to look around.

### What happens during `codemap watch`

1. `live/launch.py` works out each command. If it needs building, `compiled/build.py` does that first.
2. Programs start with settings that make their language load a recorder.
3. Each recorder writes lines of JSON to a private temporary folder.
4. `live/feed.py` reads them into one stream of steps, and joins programs that call each other.
5. `live/watcher.py` draws the map. `timing.py`, `storage.py` and `memory.py` are the `t`, `d` and `m` screens.

### What happens during `codemap record`

The same up to step 4. Then `agent/saved.py` collects the steps instead of a map, and saves them as one file with a number (`agent/runs.py`). `agent/answers.py` answers `show`, and `agent/compare.py` compares. Every answer is built once, as lines and as data for `--json`. What a run can't tell is worked out in `gaps` in `agent/record.py`: when a recorder can't see something, say so there. `agent/guide.md` is what `codemap agent` prints.

### What a recorder writes

One JSON list per line, in a file of its own named `<process id>-<time>.log`:

```
["hello", pid, parent pid, language, command]
["fn", number, file, line, name]                                         before its first use
["step", "calls", call, fn, parent call, parent fn, time, thread, arguments]
["step", "gives back" | "fails" | "yields" | "waits", call, fn, null, -1, time, thread, value]
["count", parent fn, fn, how many]                                       calls too fast to describe one by one
["memory", fn, times allocated, bytes, blocks still held, bytes still held]
["listen", port]    ["out", call, fn, host, port, label, time]    ["launch", fn]    ["bye"]
["sql", ...]        ["keep", ...]                                        see live/feed.py
```

It also reads a file named `speed`: how many seconds to pause at each step.

### Rules for recorders

- Never change what the program does. Don't call its methods to describe a value, and don't let an error of yours reach it.
- Hide values with secret-looking names.
- Describe at most 25 calls per route every tenth of a second, and count the rest.
- Don't take the program's locks, or make its threads look as if they take turns. That hides real races.

### Adding a language that's built first

1. Write a recorder in `recorders/`.
2. Add a file in `compiled/` with `params`, `skip`, `offset`, `start` and `END`. `compiled/go.py` is the shortest one to copy. If one piece of code at the start of each function isn't enough, give it `find` and `pieces` instead, like `compiled/csharp.py` and `compiled/kotlin.py`.
3. Say how to build it in `compiled/build.py`.
4. Add a test with a bug planted in it. It has to show that lines don't move and no project file changes.

If the compiler rejects something we added, `Copy.give_way` leaves that one function alone and builds again. For C# and Kotlin it first tries that function without looking at what it's given.
