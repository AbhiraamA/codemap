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

## C, C++, C#, Rust, Go, Java and Kotlin

These are built before they run, so tell codemap how to build them:

```
codemap watch main.cpp                    one file, plus the files it includes
codemap watch cargo run                   also: go run .    java Main.java    cargo test    go test ./...
codemap watch dotnet run                  also: dotnet test    App.cs
codemap watch ./gradlew run               also: ./gradlew test    Main.kt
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

## Web pages

```
codemap watch index.html                  a plain web page
codemap watch npm run dev                 a Vite project (React, Vue, Svelte), or Next.js
```

Open the page in your browser and use it. You see each click, the functions it runs in the page, the requests it makes to your server and what gets stored. Only the dev server is recorded, never what you build. **Next.js support is experimental.**

## For coding agents (experimental)

In a small test on six small projects, agents fixed every bug with or without it, and were slower with it. It may help more on large projects, but that's untested.

An agent can't use the live map, so it gets the same recording as short text:

```
codemap record app.py                     runs it, and prints what ran, what failed, what was slow, what got stored
codemap record --start server.py          for a server. Use it, then: codemap record --stop   (or: record --for 20)
codemap show function Cart.total          who called it, with what, what it gave back, how long
codemap show errors                       also: slow, stored, memory, request, output, gaps
codemap compare 3 4                       what changed between two runs, to check a fix
```

Every answer is about 100 lines at most, gives the file and line, and says what it left out and what wasn't recorded. `--json` gives data instead. The last 10 runs are kept in codemap's private cache folder, never in your project; `codemap record --delete all` removes them.

`codemap agent` prints a guide for the agent. `codemap agent --install` adds that guide to Claude Code on this computer as a skill.

## What it can see

| | Map | Every function, live | Memory by function | Memory bugs | Thread races | What gets stored |
|---|---|---|---|---|---|---|
| Python, Node (JavaScript, TypeScript) | Yes | Yes | | | | Yes |
| C, C++ | Yes | Yes | Yes | Yes | Yes | |
| Rust | Yes | Yes | Yes | | | |
| Go | Yes | Yes | | | Yes | |
| Java, Kotlin, C#, PHP, Ruby | Yes | Yes | | | | |
| R | Yes | Yes | | | | |
| Elixir, Erlang | Yes | Yes, tested with Erlang 28 | | | | |
| Web pages: plain HTML, Vite (React, Vue, Svelte), Next.js (experimental) | Yes | Yes | | | | localStorage, sessionStorage, IndexedDB |

A blank means it isn't covered.

How this was tested:

- Every live language in the table has an automated test. They run on Linux and macOS for every change. On Windows, the map, Python and Node are tested.
- These real projects were also run on a Mac: cJSON (C), tinyxml2 (C++), strsim (Rust), shlex (Go), a sorting program from TheAlgorithms (Java), node-semver (Node), tabulate (Python) and mustache (Ruby). None of their files changed. PHP hasn't been tried on a real project yet.
- On Linux, Express's test suite (Node) passes while recorded with this version. Flask's (Python) has one failure, which also happens without codemap. LevelDB (C++) and ripgrep (Rust) passed with version 2.0.
- C# and Kotlin were run on a Mac with real projects: an ASP.NET Core app and the tests of MediatR, Polly and Spectre.Console (C#); a Ktor sample, Spring Petclinic, and the tests of hoplite and okio (Kotlin). None of their files changed, and results matched a normal run, except three okio tests that need the project folder to be named okio.
- R, Elixir and Erlang were run on a Mac with real projects: withr, R6, rprojroot and three Shiny examples (R); Livebook, mime and gen_stage (Elixir); poolboy and recon (Erlang). Some of poolboy's own tests fail now and then, with or without codemap, and may do so a little more often while watched.
- Web pages are tested with small sample projects in Chrome and Firefox on Linux, and in Chrome and Safari on macOS. These real projects were also run on a Mac in Chrome: Excalidraw, shadcn-admin, Vitesse, SvelteKit's RealWorld app, 2048 and tailwind-nextjs-starter-blog (Next.js). Excalidraw, shadcn-admin, Vitesse and 2048 were also run in Firefox. Vite 5 to 8 and Next.js 15 and 16 were tried.
- For storage, SQLite and files were tested, and Postgres and Redis were tested on Linux against real servers, from both Python and Node. There is also code to follow MySQL and MongoDB, but it hasn't been tested against real servers.

## Limits

- **Real values are shown.** Names like `password` and `token` are hidden, but other personal data isn't. Use test data when sharing your screen.
- **Nothing leaves your computer,** and codemap doesn't change your project's files. The program you're watching can still write its own.
- **Saved runs hold real values too.** They stay in a folder only you can read, until 10 newer runs replace them or you delete them.
- **Watched programs run slower,** so use the times to compare steps, not as exact speeds.
- **It can't see** scripts in pages served by Flask, Django or Express, or Rust crates marked `no_std`.
- **Web pages:** following a Vite page needs Node 22.15 or newer (23.5 for version 23). With an older one your app still runs, but the page isn't followed.
- **Safari** can drop the first letter typed into a box on a page that has just loaded. In automated tests that happened in 6 of 120 tries with codemap and 1 of 120 without, and never when typing began a second after loading.
- **Elixir and Erlang:** if a program stops itself with `halt`, codemap can miss what ran just before. If the computer is very busy, codemap can't always tell which function started a process or sent it a message, and then it leaves that link out instead of guessing. Recording also uses some of the Erlang VM's memory, so a test that measures the VM's total memory can fail.
- **R** programs run much slower while they're watched.
- **Kotlin** is followed in Gradle projects and single files, not Maven or Android. In multiplatform projects, only the JVM parts are.
- **On Windows with Python older than 3.13,** very short calls can't be timed exactly.
- **On Windows,** the map, Python and Node work directly. The automated tests there check printed output, and nobody has tried the moving screens yet. C, C++, C#, Rust, Go, Java and Kotlin need [WSL](https://learn.microsoft.com/windows/wsl/install). Watching R, Elixir, Erlang and web pages hasn't been tested on Windows.
- A `?` on the map marks a best guess.

## Something broke?

Codemap saves a small problem file and tells you where it is. Open an issue and paste it in, after checking it for anything private.

Want to change something? See [CONTRIBUTING.md](CONTRIBUTING.md) and [AGENTS.md](AGENTS.md).

[MIT license](LICENSE)
