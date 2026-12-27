"""`codemap trace app.py`: runs a Python program and reports on it."""

import os
import subprocess
import sys
import threading
import types

from ..live.replay import Replay
from ..ui import clean, dim, say
from ..views.screen import in_terminal
from ..window import relaunch
from .report import report_python
from .tracer import PyTracer


def run_python(root, argv, o):
    module = argv[0] == "-m"
    if module and len(argv) < 2:
        sys.exit("Which module? For example: trace -m pytest")
    if not module and not os.path.isfile(argv[0]):
        sys.exit("I can't find %s. Run this from the folder you'd normally run it from." % clean(argv[0]))
    switch_python(root)
    tracer = PyTracer(root, o.live, o.depth, o.map)
    if module:
        import runpy

        sys.path.insert(0, os.getcwd())
        sys.argv = [argv[1]] + argv[2:]
        start = lambda: runpy.run_module(argv[1], run_name="__main__", alter_sys=True)
    else:
        path = os.path.abspath(argv[0])
        sys.path[0] = os.path.dirname(os.path.realpath(path))
        sys.argv = argv[:]
        main = types.ModuleType("__main__")
        main.__file__, main.__builtins__ = path, __builtins__
        tracer.main_file = os.path.relpath(os.path.realpath(path), os.path.realpath(root)).replace(os.sep, "/")
        with open(path, "rb") as fh:
            code = compile(fh.read(), path, "exec")
        sys.modules["__main__"] = main
        start = lambda: exec(code, main.__dict__)
    status, failure = 0, None
    import signal

    try:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    except (ValueError, OSError, AttributeError):
        pass
    tracer.start()
    try:
        start()
        for t in threading.enumerate():
            if t is not threading.current_thread() and not t.daemon:
                t.join()
    except SystemExit as e:
        status = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
    except KeyboardInterrupt:
        status = 130
    except BaseException as e:
        status, failure = 1, e
    tracer.stop()
    sys.stdout.flush()
    if failure:
        import traceback

        tb = failure.__traceback__
        while tb and tb.tb_frame.f_globals.get("__name__") == __name__:
            tb = tb.tb_next
        traceback.print_exception(type(failure), failure, tb)
    sys.stderr.flush()
    show_replay(tracer, root, o)
    report_python(tracer, root, " ".join(argv), failure, o)
    sys.stdout.flush()
    if any(t.daemon for t in threading.enumerate() if t is not threading.current_thread()):
        os._exit(status)
    sys.exit(status)


def switch_python(root):
    """Use the project's own virtualenv, so its packages can be imported."""
    if os.environ.get("CODEMAP_SWITCHED") or sys.prefix != getattr(sys, "base_prefix", sys.prefix):
        return
    for d in (os.getcwd(), root):
        for v in (".venv", "venv", "env"):
            exe = os.path.join(
                d, v, "Scripts" if os.name == "nt" else "bin", "python" + (".exe" if os.name == "nt" else "")
            )
            if os.path.isfile(exe):
                print(dim("Using the project's own Python: " + os.path.relpath(exe)), file=sys.stderr)
                env = dict(os.environ, CODEMAP_SWITCHED="1")
                try:
                    sys.exit(subprocess.run(relaunch(exe) + sys.argv[1:], env=env).returncode)
                except KeyboardInterrupt:
                    sys.exit(130)


def show_replay(tracer, root, o):
    if not tracer.steps:
        return
    r = Replay(tracer, root)
    if not r.steps:
        return
    if sys.stdin.isatty() and sys.stdout.isatty() and not o.print:
        try:
            import curses  # noqa: F401

            return in_terminal(r.main)
        except ImportError:
            say(dim("For the moving version on Windows: pip install windows-curses"))
    r.print_log(60 if not o.all else 10**9)
