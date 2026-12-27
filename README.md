# codemap

See how a codebase fits together, and watch what it does when it runs, all in your terminal.

![A web request moving through programs in several languages, live](images/live.png)

## Install

You need [Python](https://www.python.org/downloads/) 3.8 or newer. Then, with [pipx](https://pipx.pypa.io):

```
pipx install git+https://github.com/AbhiraamA/codemap
```

or with [uv](https://docs.astral.sh/uv/):

```
uv tool install git+https://github.com/AbhiraamA/codemap
```

No installer? Download `codemap.pyz` from the [releases page](https://github.com/AbhiraamA/codemap/releases) and run `python codemap.pyz`. It's one file.

## 30-second start

Go to any project's folder and type:

```
codemap
```

You get a short menu:

1. **See the map.** Boxes and lines you walk through with the arrow keys. This only reads the code.
2. **Watch it run.** It works out how to start the project, starts it, and the map lights up as things happen.
3. **Quick summary.** What starts the project and what everything depends on.
4. **Search and read.** Find any file or function, with its source.

> **Watching a project runs its code.** Only do it with code you trust. The map and the summary never run anything.

Already know what you want?

```
codemap watch npm run dev                                     watch any command
codemap watch @frontend npm run dev + @backend python app.py  several programs on one map
codemap graph create_user                                     map of one function
codemap flow create_user                                      everything it sets off, as a tree
codemap --window                                              open in its own window, out of your editor
codemap --help                                                all the rest
```

`--window` works with every command. Over SSH or in Codespaces there's no screen to open a window on. In VS Code, right-click the terminal's tab and pick "Move Terminal into New Window" instead.

## Keys

While you're watching, use your app as usual, then press:

| Key | What you get |
|---|---|
| `t` | What's slow, and why |
| `d` | What gets saved, and how it got there |
| `m` | Memory problems, and which functions are holding memory |
| space | Step back through what just happened |
| `s` | Slow motion |
| `z` | Switch between functions and files |
| arrows | Look around |
| `f` | Follow the action again |
| `q` | Stop everything and quit |

On the map: arrows follow the lines, enter goes inside a box, `b` goes back, `o` shows the source, `h` shows the whole map, `q` quits.

One request, followed from Node through Python into Rust (`t`):

![The slowest request, step by step](images/slow.png)

Memory bugs in a C++ program, found while it runs (`m`):

![Memory problems, where they came from, and what is holding memory](images/memory.png)

Where the data ended up (`d`):

![What gets stored, and the trip it took](images/stored.png)

## C, C++, Rust, Go and Java

These are built before they run, so tell codemap how to build them:

```
codemap watch main.cpp                    one file, plus the files it includes
codemap watch cargo run                   also: go run .    java Main.java    cargo test    go test ./...
codemap watch make then ./server 8080     how to build it, "then" what to run
codemap watch cmake -S . -B build then cmake --build build then ./build/app
```

Codemap makes a temporary copy, adds a line of recording to each function there, and builds that. **Your own files are never changed.** The copy is kept in your cache folder, so the next build is quick.

C and C++ programs are also checked while they run, using the checks built into GCC and Clang. You're told in plain words about:

- memory used after it was freed, or freed twice
- memory that was never freed (Linux only)
- reading or writing past the end of an array
- null pointers, numbers that don't fit their type, division by zero

Add `--races` to look for threads using the same memory at the same time instead (C, C++ and Go). Add `--no-checks` to skip the checks and run faster.

## What it can see

| | Map | Every function, live | Memory by function | Memory bugs | Thread races | What gets stored |
|---|---|---|---|---|---|---|
| Python, Node (JavaScript, TypeScript) | Yes | Yes | | | | Yes |
| C, C++ | Yes | Yes | Yes | Yes | Yes | |
| Rust | Yes | Yes | Yes | | | |
| Go | Yes | Yes | | | Yes | |
| Java, PHP, Ruby | Yes | Yes | | | | |
| Kotlin, C# | Yes | With [OpenTelemetry](https://opentelemetry.io) | | | | With OpenTelemetry |

A blank means it isn't covered.

How this was tested:

- Every live language in the table has an automated test, except Kotlin and C#. They run on Linux and macOS for every change. On Windows, the map, Python and Node are tested.
- These real projects were also run on a Mac: cJSON (C), tinyxml2 (C++), strsim (Rust), shlex (Go), a sorting program from TheAlgorithms (Java), node-semver (Node), tabulate (Python) and mustache (Ruby). None of their files changed. PHP hasn't been tried on a real project yet.
- For Kotlin and C#, maps were drawn of two real projects: okio (Kotlin) and MediatR (C#). Codemap can't record their functions live. It only shows what OpenTelemetry reports, and that was checked with a hand-made message, not a real Kotlin or C# program.
- For storage, SQLite and files were tested, and Postgres and Redis were tested on Linux against real servers, from both Python and Node. There is also code to follow MySQL and MongoDB, but it hasn't been tested against real servers.

## Limits

- **Real values are shown.** Names like `password` and `token` are hidden, but other personal data isn't. Use test data when sharing your screen.
- **Nothing leaves your computer,** and codemap doesn't change your project's files. The program you're watching can still write its own.
- **Watched programs run slower,** so use the times to compare steps, not as exact speeds.
- **It can't see** code running in the browser, server code that tools like Next.js rewrite, or Rust crates marked `no_std`.
- **On Windows,** the map, Python and Node work directly. The automated tests there check printed output, and nobody has tried the moving screens yet. C, C++, Rust, Go and Java need [WSL](https://learn.microsoft.com/windows/wsl/install).
- A `?` on the map marks a best guess.

## Something broke?

Codemap saves a small problem file and tells you where it is. Open an issue and paste it in, after checking it for anything private.

Want to change something? See [CONTRIBUTING.md](CONTRIBUTING.md) and [AGENTS.md](AGENTS.md).

[MIT license](LICENSE)
