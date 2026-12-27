"""R: reading it, and running it with recording."""

import os
import subprocess
import unittest

from codemap.project import Project

from .helpers import ProjectTest, needs


def has_package(name):
    try:
        r = subprocess.run(["Rscript", "--vanilla", "-e", "library(%s)" % name], capture_output=True, timeout=120)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class RCode(ProjectTest):
    FILES = {
        "main.R": """
            source("R/store.R")
            source(file.path("R", "shapes.R"))
            price <- function(qty) qty * 10
            create <- function(who, qty = 1) {
              # not a call: nothing(
              save_order(who, total = price(qty), password = "hunter2")
            }
            main <- function() {
              print(create("ana", 3))
              print(vapply(list(circle(2), square(3)), area, numeric(1)))
              acc <- Account$new(balance = 1)
              acc$deposit(5)
              describe(new("Person", name = "bo"))
            }
            if (sys.nframe() == 0) main()
            """,
        "R/store.R": """
            save_order <- function(who, total, password) {
              tidy <- \\(x) trimws(x)
              paste(tidy(who), total)
            }
            """,
        "R/shapes.R": """
            circle <- function(r) structure(list(r = r), class = "circle")
            square <- function(s) structure(list(s = s), class = "square")
            area <- function(shape, ...) UseMethod("area")
            area.circle <- function(shape, ...) pi * shape$r^2
            area.square <- function(shape, ...)
              shape$s^2
            Account <- setRefClass("Account", fields = list(balance = "numeric"), methods = list(
              deposit = function(x) { check(x); balance <<- balance + x; invisible(.self) },
              check = function(x) stopifnot(is.numeric(x))))
            setClass("Person", representation(name = "character"))
            setGeneric("describe", function(x) standardGeneric("describe"))
            setMethod("describe", signature(x = "Person"), function(x) cat(x@name, "\\n"))
            """,
    }

    def test_map(self):
        self.check(self.codemap("graph", "--print"), "main.R", "R/store.R", "R/shapes.R")
        out = self.codemap("flow", "main")
        self.check(out, "create()", "save_order()", "tidy()", "price()", "area.circle()", "Person.describe()")
        self.check(out, "Account.deposit()", "Account.check()", without=["nothing"])

    def test_map_of_a_shiny_app(self):
        self.write("app.R", """
            library(shiny)
            double <- function(n) n * 2
            server <- function(input, output) {
              data <- reactive({ double(input$n) })
              output$txt <- renderText({ data() })
              observeEvent(input$go, { double(1) })
            }
            shinyApp(fluidPage(), server)
            """)  # fmt: skip
        out = self.codemap("map")
        self.check(out, "Shiny app", "output$txt", "→ data()", "when input$go changes", "→ double()")
        p = Project(self.dir)
        data = next(fn for fn in p.files["app.R"].fns if fn.name == "data")
        self.assertEqual(["double()"], [to.title for to, *_ in data.out])

    def test_map_of_a_package(self):
        self.write("pkg/DESCRIPTION", "Package: tidyish\n")
        self.write("pkg/R/a.R", 'one <- function(x) two(x)\nStack <- R6::R6Class("Stack", public = list(\n'
                   "  push = function(x) private$keep(x)), private = list(keep = function(x) one(x)))\n")  # fmt: skip
        self.write("pkg/R/b.R", "two <- function(x) x\n")
        self.write("use.R", "library(tidyish)\ns <- Stack$new()\ns$push(tidyish::one(1))\n")
        p = Project(self.dir)
        calls = {(a.title, b.title) for f in p.files.values() for a in f.fns for b, *_ in a.out}
        self.assertLessEqual({("one()", "two()"), ("Stack.push()", "Stack.keep()"), ("Stack.keep()", "one()")}, calls)
        self.assertLessEqual({("(top level)", "Stack.push()"), ("(top level)", "one()")}, calls)

    @needs("Rscript")
    def test_watch(self):
        before = self.everything()
        out = self.codemap("watch", "--print", "--all", "main.R")
        self.assertEqual(before, self.everything())
        self.check(out, "ana 30", 'who="ana", qty=3', 'who="ana", total=price(qty), password=•••', without=["hunter2"])
        self.check(out, "area.circle() ╌╌▷ main()  12.56", "main() ──▶ Account.deposit()  x=5", "──▶ Account.check()")
        self.check(out, "create() ──▶ price()", "price() ╌╌▷ create()  30", "main() ──▶ Person.describe()")

    # Everything below prints what a program could notice: with recording on it has to print the same.
    NOSY = r"""
        cat(sys.nframe(), search(), "\n")
        lazy <- function(x, y = stop("default"), ...) {
          cat(missing(x), missing(y), nargs(), ...length(), "\n"); deparse(substitute(x))
        }
        print(lazy(stop("forced"))); print(lazy()); print(lazy(1, z = stop("in the dots")))
        order <- function(a, b) { cat("in\n"); b; a; invisible(b) }
        order({cat("a\n"); 1}, {cat("b\n"); 2}); print(order({cat("a\n"); 1}, {cat("b\n"); 2}))
        pick <- function(type = c("one", "two"), n) { type <- match.arg(type); if (missing(n)) "no n" else type }
        print(pick()); print(pick("two", 1)); print(try(pick("bad"), silent = TRUE))
        calls <- function(...) {
          print(sys.call()); print(match.call()); print(sys.nframe()); print(length(sys.calls()))
          print(environmentName(parent.frame())); print(names(list(...)))
        }
        calls(1 + 1, z = 2)
        outside <- function(q) {
          calls(q); inside <- function() { print(sys.call(-1)); print(body(sys.function())); parent.frame() }
          identical(inside(), environment())
        }
        print(outside(5))
        leaves <- function() {
          on.exit(cat("bye 1\n")); on.exit(cat("bye 2\n"), add = TRUE); print(sys.on.exit()); cat("body\n"); 7
        }
        print(leaves())
        changes <- function() {
          on.exit(cat("gone\n")); on.exit(cat("gone too\n")); on.exit(); on.exit({cat("last\n")}, FALSE); "v"
        }
        print(changes())
        fail <- function(n) { if (n == 0) stop("deep"); warning("w", n); fail(n - 1) }
        print(withCallingHandlers(
          tryCatch(fail(2), error = function(e) { print(conditionCall(e)); conditionMessage(e) }),
          warning = function(w) { print(conditionCall(w)); invokeRestart("muffleWarning") }))
        makeActiveBinding("active", function() { cat("TOUCHED active\n"); 1 }, environment())
        delayedAssign("late", {cat("TOUCHED late\n"); 9})
        unused <- function(x) "not used"; pass <- function(x) unused(x)
        print(unused(active)); print(pass(late)); print(pass(stop("never")))
        print.touchy <- format.touchy <- str.touchy <- toString.touchy <- function(x, ...) { cat("TOUCHED\n"); "x" }
        length.touchy <- names.touchy <- dim.touchy <- function(x) { cat("TOUCHED\n"); NULL }
        `$.touchy` <- `[[.touchy` <- `[.touchy` <- as.character.touchy <- function(x, ...) { cat("TOUCHED\n"); 1 }
        format.numeric <- as.character.numeric <- length.numeric <- function(x, ...) { cat("TOUCHED\n"); "z" }
        take <- function(it, password) { force(it); it }
        one <- structure(list(a = 1), class = "touchy")
        v <- take(one, "hunter2"); v <- take(list(one, one)); v <- take(3.5); v <- take(c(token = "hunter3"))
        setClass("Four", representation(x = "numeric"))
        setMethod("show", "Four", function(object) cat("SHOWN\n"))
        setMethod("length", "Four", function(x) { cat("TOUCHED\n"); 1L })
        v <- take(new("Four", x = 1)); v
        kind <- function(x) UseMethod("kind"); kind.default <- function(x) "default"
        kind.a <- function(x) c("a", NextMethod())
        print(kind(structure(1, class = "a"))); print(utils::isS3stdGeneric(kind))
        print(deparse(take)); dput(take); str(take); print(as.list(take)); print(attributes(take)); print(take)
        print(quote(function(x) x)); print(deparse(quote(function(x) x)))
        times <- function(n) if (n <= 1) 1 else n * Recall(n - 1); print(times(6))
        deep <- function(n) if (n == 0) 0 else 1 + deep(n - 1); print(deep(1000))
        quiet <- function() invisible(3); quiet(); empty <- function() {}; empty(); print(empty())
        early <- function(x) { if (x) return(invisible("early")); for (i in 1:3) if (i == 2) return(i); 9 }
        early(TRUE); early(FALSE); print(callCC(function(k) { k(5); 6 })); print(ls())
        set.seed(1); draw <- function() runif(1); print(draw()); print(length(showConnections()))
        endless <- function(n) endless(n + 1); print(tryCatch(endless(1), error = function(e) "too deep"))
        limited <- tryCatch({ setTimeLimit(elapsed = 0.3); repeat take(1) }, error = function(e) conditionMessage(e))
        setTimeLimit(); print(limited)
        end <- function() stop("the end"); top <- function() end(); top()
        cat("never printed\n")
        """

    @needs("Rscript")
    def test_changes_nothing_a_program_can_notice(self):
        self.write("nosy.R", self.NOSY)
        before = self.everything()
        alone, watched, notes = self.alone_and_watched("Rscript", "nosy.R")
        self.assertEqual(before, self.everything())
        plain = lambda text: [l for l in text.split("\n") if not l.startswith("<")]  # <environment: 0x1234...>
        self.assertEqual(plain(alone[0]), plain(watched[0]))
        self.assertEqual(alone[1:], watched[1:])
        self.assertIn("too deep", alone[0])
        self.assertNotIn("TOUCHED", alone[0])
        self.assertNotIn("hunter", str(notes))
        seen = {n[4] for n in notes if n[0] == "fn"}
        self.assertLessEqual({"lazy()", "leaves()", "kind.a()", "fail()", "take()", "inside()"}, seen)
        given = [n[8] for n in notes if n[0] == "step" and n[1] == "calls"]
        self.assertLessEqual({'x=stop("forced")', "x=active", "x=late", "it=c(token = •••)"}, set(given))

    # Programs that give R's own names a meaning of their own. What we add must not end up in theirs, and the recorder
    # itself mustn't either. Most of these say so when they're called.
    OWN_NAMES = {
        "colons": r"""
            `::` <- function(pkg, name) {
              p <- as.character(substitute(pkg)); n <- as.character(substitute(name)); getExportedValue(p, n)
            }
            add <- function(a, b) a + b
            cat(add(1, 2), stats::median(c(1, 5, 9)), "\n")
            """,
        "one_by_one": r"""
            # defined in the global environment, one at a time, each telling the truth but counting
            hits <- 0L; log <- character()
            `::` <- function(pkg, name) { log <<- c(log, "::"); getExportedValue(as.character(substitute(pkg)), as.character(substitute(name))) }
            get0 <- function(...) stop("my get0"); invisible <- function(x) stop("my invisible"); baseenv <- function() stop("my baseenv")
            base <- 5; substitute2 <- substitute
            add <- function(a, b, ...) { on.exit(log <<- c(log, "left")); a + b }
            print(add(1, 2)); print(add(add(1, 1), 2, 3, zz = stop("never")))
            one <- function(x) x
            `(` <- function(x) { log <<- c(log, "("); x }
            paren <- function(x) (x + 1) * 2
            print(paren(3))
            `if` <- function(a, b, c) { log <<- c(log, "if"); ifelse(a, b, c) }
            cond <- function(x) if (x > 1) "big" else "small"
            print(cond(3)); print(cond(0))
            on.exit <- function(expr, add = FALSE) { log <<- c(log, paste("on.exit", deparse(substitute2(expr)), nargs())); .Primitive("invisible")(NULL) }
            leaves <- function(x) { on.exit(cat("never shown\n")); on.exit(one(2), add = TRUE); x }
            print(leaves(9))
            print(sys.on.exit())
            print(log); print(body(leaves)); print(leaves)
            fails <- function(x) { one(x); stop("oops ", x) }
            print(tryCatch(fails(1), error = function(e) list(conditionMessage(e), conditionCall(e))))
            top <- function() fails(2); top()
            """,
        "attached": r"""
            # every one of these says so when it's called
            plainly <- function(x) x
            base_of <- function(n) get(n, baseenv())
            hits <- new.env()
            say <- function(n) assign(n, 1L + mget(n, envir = hits, ifnotfound = 0L)[[1L]], envir = hits)
            report <- function(where) for (n in sort(ls(hits, all.names = TRUE))) cat(where, n, get(n, hits), "\n")
            early <- function(x) { on.exit(cat("early done\n")); for (i in 1:2) x <- x + i; x }
            print(early(1))
            NAMES <- c("::", "get0", "get", "invisible", "baseenv", "base", "substitute", "missing", "quote", "eval", "exists",
              "sys.call", "sys.parent", "parent.frame", "sys.function", "returnValue", "environment", "identical", "(", "if", "&&", "!",
              "==", "[[", "[", "$", "<-", "<<-", "=", "c", "list", "paste", "paste0", "for", "while", "tryCatch", "match",
              "vapply", "is.null", "is.call", "as.call", "as.name", "typeof", "length", "names", "body", "stop", "return", "repeat",
              "seq_len", "seq_along", "cat2", "sprintf", "now", "enter", "step", "busy", "top", "id", "env")
            body_of <- function(n) as.call(list(quote(`{`), call("say", n), call("stop", paste("called my", n))))
            mine <- lapply(NAMES, function(n) { f <- function(...) NULL; body(f) <- bquote(ANGRY(.(n))); f })
            names(mine) <- NAMES
            STOP <- stop; CAT <- cat; ANGRY <- function(n) STOP("called my ", n, " in ", CAT("ANGRY", n, "\n"))
            target <- function(a, password, ...) UseMethod("target")
            target.default <- function(a, password, ...) sum(a)
            simple <- function(a, b = 2) a + b
            lazy <- function(a, unused) a
            quick <- function(n) n
            as.list.call <- `as.list.{` <- as.list.language <- as.character.name <- as.character.call <- length.call <- function(x, ...) ANGRY("method")
            as.list.function <- unique.integer <- rep.integer <- rep.character <- format.character <- function(x, ...) ANGRY("method2")
            inner <- function(a) { on.exit(cat("inner done", a, "\n")); simple(a) }
            attach(mine, warn.conflicts = FALSE)              # as a package would
            cat("begin\n"); cat("attached", simple(1), lazy(3, ANGRY("forced")), inner(4), target(5, "hunter2"), "\n")
            cat("end\n")
            """,
        "brace": r"""
            seen <- 0L
            before <- function(x) { y <- x + 1; y }
            print(before(1))
            `{` <- function(...) .Primitive("{")(seen <<- seen + 1L, cat("mine", nargs(), "\n"), for (n in seq_len(nargs())) v <- eval(sys.call()[[n + 1L]], parent.frame()), v)
            print(before(1))
            two <- function(x) { y <- x; y * 2 }
            bare <- function(x) x + 1
            none <- function() NULL
            nest <- function(x) { f <- function(z) { z + 1; z + 2 }; f({ x }) }
            empty <- function() `{`()
            print(two(4)); print(bare(4)); print(none()); print(nest(5)); print(seen)
            print(two); print(body(nest)); two
            loc <- function(`{`, on.exit = 3, `function` = 1) `{` + on.exit
            print(loc(4))
            quiet <- function(x) { .Primitive("invisible")(x) }
            quiet(3); print(withVisible(quiet(3))$visible)
            """,
        "scopes": r"""
            arg <- function(on.exit, `{` = 3, get0 = stop("forced"), invisible = stop("forced2"), base = 1) on.exit(5) + 1
            print(arg(function(x) x * 10))
            inside <- function(x) {
              `{` <- function(a, b) "my brace"; on.exit <- function(...) "my exit"; `::` <- function(a, b) "my colons"
              invisible <- get0 <- baseenv <- substitute <- function(...) stop("mine")
              g <- function(y) { 1; 2 }
              h <- function() on.exit(3)
              k <- function() base::sum
              list(g(1), h(), k(), {1; 2})
            }
            str(inside(1))
            e <- new.env(); local({ `{` <- function(...) "env brace"; w <- function(q) { q; q } }, e); print(e$w(1))
            library(stats); ok <- function(x) { on.exit(cat("x\n")); for (i in 1:3) x <- x + 1; x }
            print(ok(1))
            reg <- function(e) cat("finalized", ok(1), "\n")
            for (i in 1:3) { z <- new.env(); reg.finalizer(z, reg); rm(z); noise <- gc() }
            """,
        "function": r"""
            fine <- function(x) { x + 1 }
            print(fine(1))
            eval(quote(`function` <- function(args, body, ...) { b <- substitute(body); list("made", length(b), b) }))
            z <- function(x) { x; 1 }
            str(z[1:2]); print(z[[3]]); print(fine(2))
            """,
        "saved": r"""
            `{` <- function(...) .Primitive("list")(...)[[...length()]]
            h <- function(x) { on.exit(cat("left\n")); x; x + 1 }; k <- function(x) x * 2
            e <- new.env(parent = baseenv()); environment(h) <- e; environment(k) <- e
            print(serialize(k, NULL)[1:4]); print(unserialize(serialize(k, NULL))(4)); print(body(h)); print(identical(body(k), quote(x * 2)))
            """,
        "tail_calls": r"""
            braces <- "{"; one <- function(x) x
            loop <- function(n) if (n == 0) "done" else Tailcall(loop, n - 1)
            print(one(if (getRversion() >= "4.4.0") loop(20000) else "done"))
            """,
        "internal": r"""
            .Internal <- function(call) stop("my internal")
            f <- function(x) { on.exit(cat("bye\n")); x }
            print(f(2)); print(body(f))
            """,
        "finalizers": r"""
            count <- 0L; up <- function(n) { count <<- count + 1L; n }
            work <- function(i) { e <- new.env(); reg.finalizer(e, function(e) up(1L)); up(c(a = i, b = 2)) }
            gctorture2(40L); for (i in 1:60) work(i); gctorture2(0L); again <- gc(); print(count)
            """,
    }  # fmt: skip

    @needs("Rscript")
    def test_names_you_can_redefine(self):
        for name, text in self.OWN_NAMES.items():
            self.write("%s/%s.R" % (name, name), text)
        before, project = self.everything(), self.dir
        for name in self.OWN_NAMES:
            with self.subTest(name):
                self.dir = os.path.join(project, name)  # what one project redefines says nothing about another
                try:
                    alone, watched, notes = self.alone_and_watched("Rscript", name + ".R")
                finally:
                    self.dir = project
                plain = lambda text: [l for l in text.split("\n") if not l.startswith(("<environment", "<bytecode"))]
                self.assertEqual(plain(alone[0]), plain(watched[0]))
                self.assertEqual(alone[1:], watched[1:])
                self.assertEqual(1 if name == "one_by_one" else 0, alone[2], alone[1])
                # Everything we add rests on .Internal. A project with one of its own runs as always, without being seen.
                self.assertEqual(name != "internal", any(n[0] == "step" for n in notes))
        self.assertEqual(before, self.everything())

    @needs("Rscript")
    def test_a_function_saved_while_watched_works_without_codemap(self):
        saved = os.path.join(self.cache, "saved.rds")
        for name, brace in (("plain", ""), ("own", "`{` <- function(...) .Primitive('list')(...)[[...length()]]\n")):
            code = brace + 'f <- function(x) { on.exit(cat("left\\n")); x + 1 }\nenvironment(f) <- baseenv()\n'
            self.write("save.R", code + "saveRDS(f, commandArgs(TRUE))\nprint(f(1))\n")
            out = self.codemap("watch", "--print", "--all", "Rscript", "save.R", saved)
            self.check(out, "f()  x=1")
            load = "f <- readRDS('%s'); environment(f) <- globalenv(); `::` <- `get0` <- function(...) stop('no'); print(f(4))"
            r = subprocess.run(["Rscript", "-e", load % saved], capture_output=True, timeout=120)
            self.assertEqual((0, "left\n[1] 5\n"), (r.returncode, r.stdout.decode()), r.stderr)

    @needs("Rscript")
    @unittest.skipUnless(has_package("callr"), "needs the R package callr")
    def test_tools_that_walk_through_your_functions(self):
        # callr looks through a function's code before it sends it to another R, and only expects plain code there.
        self.write("away.R", "print(callr::r(function() { g <- function(x) x; g(3) }))\n")
        alone, watched, _ = self.alone_and_watched("Rscript", "away.R")
        self.assertEqual(alone, watched)
        self.assertEqual(0, alone[2], alone[1])

    @needs("Rscript")
    def test_your_own_profile_still_runs(self):
        self.write(".Rprofile", """
            cat("mine", sys.nframe(), environmentName(environment()), "\\n")
            options(digits = 3)
            helper <- function(x) x + pi
            .First <- function() cat("first\\n")
            .Last <- function() cat("last\\n")
            """)  # fmt: skip
        self.write("site.R", 'cat("site", environmentName(environment()), "\\n")\n')
        self.write("a.R", "print(helper(1))\nprint(ls())\n")
        old = os.environ.get("R_PROFILE")
        os.environ["R_PROFILE"] = os.path.join(self.dir, "site.R")
        try:
            alone, watched, _ = self.alone_and_watched("Rscript", "a.R")
        finally:
            del os.environ["R_PROFILE"]
            if old is not None:
                os.environ["R_PROFILE"] = old
        self.assertEqual(alone, watched)
        for said in ("mine 0", "site", "first", "4.14", "last"):
            self.assertIn(said, alone[0])

    @needs("Rscript")
    def test_many_processes_at_once(self):
        self.write("many.R", """
            library(parallel)
            tiny <- function(k) k
            work <- function(i) { for (k in 1:300) tiny(k); i * 2 }
            print(unlist(mclapply(1:60, work, mc.cores = 6)))
            helpers <- makeCluster(3, setup_strategy = "sequential")
            clusterExport(helpers, c("work", "tiny"))
            print(unlist(parLapply(helpers, 1:30, work)))
            stopCluster(helpers)
            for (i in 1:20000) tiny(i)
            """)  # fmt: skip
        alone, watched, notes = self.alone_and_watched("Rscript", "many.R")
        self.assertEqual(alone, watched)
        self.assertGreater(sum(n[0] == "hello" for n in notes), 5)
        number = {n[1] for n in notes if n[0] == "fn" and n[4] == "tiny()"}
        described = sum(n[0] == "step" and n[1] == "calls" and n[3] in number for n in notes)
        self.assertGreater(sum(n[3] for n in notes if n[0] == "count" and n[2] in number), 15000)
        self.assertLess(described, 15000)  # the rest is only counted

    @needs("Rscript")
    @unittest.skipUnless(has_package("R6"), "needs the R package R6")
    def test_r6(self):
        self.write("six.R", """
            Stack <- R6::R6Class("Stack",
              public = list(items = NULL,
                initialize = function(...) self$push(...),
                push = function(x) { private$check(x); self$items <- c(self$items, x); invisible(self) }),
              private = list(check = function(x) stopifnot(is.numeric(x))),
              active = list(size = function() length(self$items)))
            s <- Stack$new(1)
            s$push(2)
            print(s$size)
            """)  # fmt: skip
        out = self.codemap("watch", "--print", "--all", "six.R")
        self.check(out, "[1] 2", "Stack.initialize() ──▶ Stack.push()", "Stack.push() ──▶ Stack.check()  x=1")
        self.check(out, "Stack.size() ╌╌▷ ▶ six.R  2")

    @needs("Rscript")
    @unittest.skipUnless(has_package("shiny"), "needs the R package shiny")
    def test_shiny(self):
        self.write("app.R", """
            library(shiny)
            double <- function(n) n * 2
            renderThing <- function(x) x
            print(renderThing({ 5 }))
            server <- function(input, output, session) {
              data <- reactive({ on.exit(cat("worked it out\\n")); double(input$n) })
              output$txt <- renderText({ paste("value", data()) })
              observeEvent(input$go, cat("clicked", input$go, "\\n"))
            }
            testServer(server, {
              session$setInputs(n = 2); print(output$txt)
              session$setInputs(go = 1); print(data)
            })
            """)  # fmt: skip
        alone, watched, notes = self.alone_and_watched("Rscript", "app.R")
        self.assertEqual(alone, watched)
        self.assertIn("value 4", alone[0])
        names = {n[1]: n[4] for n in notes if n[0] == "fn"}
        steps = {(names.get(n[5]), names[n[3]]) for n in notes if n[0] == "step" and n[1] == "calls"}
        self.assertLessEqual({("output$txt", "data()"), ("data()", "double()"), (None, "when input$go changes")}, steps)
