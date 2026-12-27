# Rules for working on codemap

These apply to everyone who changes this project, people and AI agents alike. [CONTRIBUTING.md](CONTRIBUTING.md) explains how the code fits together.

## The code

- Use Python's standard library only. `windows-curses` on Windows is the one exception.
- It must work on Python 3.8 and newer.

## The user's project

- Never change a user's project files. Anything built goes in a temporary copy.
- Maps and summaries never run code.
- Hide values with secret-looking names.
- Nothing leaves the user's computer.

## Recorders

- A recorder must never change what a program does, call its methods to describe a value, or let its own errors reach it.
- Adding code to a source file must not move any line.

## Languages

- Every new language needs tests, including one that proves no project file changed.
- Before calling a language done, test it on a real open source project, not only small samples.
- The language table in README.md must only claim what was actually tested. Update `codemap/help.txt` too.

## Before finishing

Run all the tests, then tidy up:

```
python -m unittest discover -s tests -t .
ruff check . && ruff format .
```
