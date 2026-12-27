# The recorder that runs inside your R programs. R reads this file when it starts, before Rprofile.site and
# .Rprofile, which it then reads itself as always. Only base R is available this early.
#
# R tells nobody when a function is called, so your project's functions get two extra steps at the top: one says
# it was called, one leaves a note for when it's done. They're added in memory, as R reads the code or turns
# `function(...)` into a function. No extra call shows up in sys.call(), parent.frame() or a traceback.
if (nzchar(Sys.getenv("CODEMAP_LIVE")) && is.null(get0(".codemap_enter", baseenv()))) local({
  DIR <- Sys.getenv("CODEMAP_LIVE")
  ROOT <- paste0(sub("/+$", "", chartr("\\", "/", Sys.getenv("CODEMAP_ROOT"))), "/")
  SKIP <- c(strsplit(Sys.getenv("CODEMAP_SKIP"), ",", fixed = TRUE)[[1L]], ".Rproj.user", ".Rcheck")
  SECRET <- "pass(word|wd|phrase)?$|passw|secret|token|api[._]?key|private[._]?key|credential|auth(orization)?$|cookie|session[._]?id"
  HIDDEN <- "\u2022\u2022\u2022"
  MORE <- "\u2026"
  BURST <- 25L
  ODD <- "[^ !#-\\[\\]-~]"
  NOTHING <- new.env(FALSE, emptyenv())
  FUNCTION <- get("function", baseenv())
  assign("function", FUNCTION)             # ours are made the ordinary way
  # Your code can give any name a meaning of its own, even `{` or `::`. Where it could matter we use R's own functions
  # themselves, and not their names.
  MISSING <- get("missing", baseenv()); SUBSTITUTE <- get("substitute", baseenv())
  read <- parse
  AS_CODE <- deparse                      # before it learns to hide what we add
  QUOTES <- c("quote", "bquote", "substitute", "expression", "~", "expr", "exprs", "quo", "quos", "enquo", "enexpr")
  INFIX <- c("+", "-", "*", "/", "^", "==", "!=", "<", ">", "<=", ">=", "&&", "||", "&", "|", ":", "~", "<-", "$", "@", "::")

  # what is running now, outermost first: frame number, the frame, call number, function, what it was given
  depth <- integer(); frames <- list(); calls <- list(); fns <- integer(); given <- list(); top <- 0L
  used <- new.env(); missed <- new.env(); told <- new.env()
  window <- 0; slow <- 0; count <- 0L; pid <- -1L; path <- ""
  known <- NULL; quick <- new.env(); own <- new.env(); about <- list(); before <- list()
  gone <- FALSE; busy <- FALSE                           # R can run your code in the middle of ours: a finalizer, say. Then we stay out of it
  redefined <- c(`{` = FALSE, on.exit = FALSE, `function` = FALSE, .Internal = FALSE)

  # Our own errors end here. All but one: a time limit your program set can run out while we're busy, and R says so
  # by raising an error in whatever is running. That one is passed on.
  overdue <- NULL
  safely <- function(x, otherwise) tryCatch(x, error = function(e) {
    said <- conditionMessage(e)
    if (said %in% c(gettext("reached elapsed time limit", domain = "R"), gettext("reached CPU time limit", domain = "R")) ||
        startsWith(said, "reached session ")) overdue <<- said
    otherwise
  }, warning = function(w) otherwise)
  pass_on <- function(n) if (!is.null(overdue)) {
    said <- overdue; overdue <<- NULL
    stop(simpleError(said, if (n > 0L) sys.call(n)))
  }

  # -- writing --
  text <- function(s) {
    s <- enc2utf8(s)
    if (!grepl(ODD, s, perl = TRUE)) return(paste0("\"", s, "\""))
    if (!validUTF8(s)) return("\"?\"")
    n <- utf8ToInt(s)
    out <- vapply(n, function(k) {
      if (k == 34L || k == 92L) paste0("\\", intToUtf8(k))
      else if (k >= 32L && k < 127L) intToUtf8(k)
      else if (k < 65536L) sprintf("\\u%04x", k)
      else sprintf("\\u%04x\\u%04x", 55296L + (k - 65536L) %/% 1024L, 56320L + (k - 65536L) %% 1024L)
    }, "")
    paste0("\"", paste(out, collapse = ""), "\"")
  }

  now <- function() unclass(Sys.time())
  out <- function(...) {
    line <- paste0("[", paste(..., sep = ","), "]\n")   # first: working this out can open the file
    cat(line, file = path, sep = "", append = TRUE)
  }
  or_null <- function(x) if (is.null(x)) "null" else as.character(x)

  hello <- function() {                   # also after a fork: parallel::mclapply copies this whole process
    pid <<- Sys.getpid()
    path <<- file.path(DIR, sprintf("%d-%.0f.log", pid, now() * 1000))
    told <<- new.env(); missed <<- new.env()
    argv <- commandArgs()
    script <- sub("^--file=", "", argv[startsWith(argv, "--file=")])
    after <- commandArgs(TRUE)
    name <- if (length(script)) script[1L] else "R"
    out("\"hello\"", pid, 0, "\"R\"", text(substr(paste(c(name, after), collapse = " "), 1L, 200L)))
  }

  tell <- function(id) {
    if (pid != Sys.getpid()) hello()
    key <- as.character(id)
    if (id >= 0L && is.null(told[[key]])) {
      told[[key]] <- TRUE
      f <- about[[id + 1L]]
      out("\"fn\"", id, text(f$file), f$line, text(f$name))
    }
    id
  }

  tick <- function(t) {
    window <<- t
    late <- missed
    used <<- new.env(); missed <<- new.env()
    for (key in names(late)) {
      a <- late[[key]]
      out("\"count\"", tell(a[1L]), tell(a[2L]), a[3L])
    }
    # Look first: even a warning that nobody sees makes R itself use `::`, and that could be yours.
    if (!dir.exists(DIR)) { gone <<- TRUE; stop("codemap has finished") }
    speed <- file.path(DIR, "speed")
    s <- if (file.exists(speed)) safely(as.numeric(readLines(speed, warn = FALSE)[1L]), 0) else 0
    slow <<- if (length(s) == 1L && !is.na(s)) s else 0
  }

  # -- describing a value, without running a single method of its class --
  brief <- function(v, name = "", deep = TRUE) {
    if (nzchar(name) && !is.null(v) && grepl(SECRET, name, ignore.case = TRUE, perl = TRUE)) return(HIDDEN)
    kind <- typeof(v)
    if (kind == "NULL") return("NULL")
    if (is.object(v)) {
      cls <- attr(v, "class", exact = TRUE)
      if (!is.character(cls) || length(cls) == 0L) return(kind)
      if ("data.frame" %in% cls && kind == "list")
        return(sprintf("%s %d x %d", cls[[1L]], abs(.row_names_info(v, 2L)), length(attr(v, "names", exact = TRUE))))
      return(cls[[1L]])
    }
    size <- attr(v, "dim", exact = TRUE)
    if (length(size) > 1L) return(paste(if (length(size) == 2L) "matrix" else "array", paste(size, collapse = " x ")))
    if (kind %in% c("closure", "builtin", "special")) return("function")
    if (kind %in% c("symbol", "language")) return(code(v))
    if (kind == "raw") return(paste(length(v), "bytes"))
    if (!kind %in% c("logical", "integer", "double", "complex", "character", "list")) return(kind)
    n <- length(v)
    if (n == 0L) return(paste0(if (kind == "double") "numeric" else kind, "(0)"))
    if (n > 1L && !deep || kind == "list" && !deep) return(sprintf("%s of %d", kind, n))
    names <- names(v)
    first <- vapply(seq_len(min(n, 3L)), function(i) {
      nm <- if (is.null(names) || is.na(names[[i]])) "" else names[[i]]
      x <- if (kind == "list") brief(.subset2(v, i), nm, FALSE) else if (nzchar(nm) && grepl(SECRET, nm, ignore.case = TRUE, perl = TRUE)) HIDDEN else one(.subset2(v, i))
      if (nzchar(nm)) paste0(nm, "=", x) else x
    }, "")
    if (n == 1L && kind != "list") return(first)
    paste0(if (kind == "list") "list(" else "c(", paste(first, collapse = ", "), if (n > 3L) sprintf(", %s %d in all", MORE, n), ")")
  }

  one <- function(x) {
    if (is.na(x)) return("NA")
    if (is.character(x)) {
      if (Encoding(x) == "bytes" || !validUTF8(enc2utf8(x))) return("text")
      if (nchar(x) > 28L) x <- paste0(substr(x, 1L, 27L), MORE)
      return(paste0("\"", gsub("\n", "\\n", x, fixed = TRUE), "\""))
    }
    substr(as.character(x), 1L, 24L)
  }

  code <- function(e, level = 0L) {
    if (is.symbol(e)) return(as.character(e))
    if (!is.call(e)) return(brief(e, "", FALSE))
    if (is.object(e)) return("formula")
    head <- if (is.symbol(e[[1L]])) as.character(e[[1L]]) else if (is.call(e[[1L]])) code(e[[1L]], level + 1L) else "function"
    if (head == "function" || head == "{") return(if (head == "{") "{...}" else "function")
    if (level > 2L) return(MORE)
    names <- names(e)
    n <- length(e)
    args <- if (n > 1L) vapply(2L:min(n, 5L), function(i) {
      if (identical(e[[i]], quote(expr = ))) return("")
      nm <- if (is.null(names)) "" else names[[i]]
      x <- if (nzchar(nm) && grepl(SECRET, nm, ignore.case = TRUE, perl = TRUE)) HIDDEN else code(e[[i]], level + 1L)
      if (nzchar(nm)) paste(nm, "=", x) else x
    }, "") else character()
    if (head %in% INFIX && n == 3L) return(paste(args, collapse = if (head %in% c("$", "@", "::", ":", "^")) head else paste0(" ", head, " ")))
    if (head %in% c("-", "!", "+") && n == 2L) return(paste0(head, args))
    if (head == "(") return(paste0("(", args[1L], ")"))
    if (head %in% c("[", "[[")) return(paste0(args[1L], head, paste(args[-1L], collapse = ", "), if (head == "[") "]" else "]]"))
    paste0(head, "(", paste(args, collapse = ", "), if (n > 5L) ", ...", ")")
  }

  # An argument is a promise: nobody works it out before it's needed, and looking at it the usual way would.
  # This copies the promise itself, and then asks only how it was written.
  peek <- function(name, env) {
    box <- new.env(FALSE, emptyenv())
    ready <- safely({ .Internal(importIntoEnv(box, name, env, name)); TRUE }, FALSE)
    # A number that a loop is counting with is kept in a special way that can't be copied. It's never a promise.
    if (!ready) return(get(name, envir = env, inherits = FALSE))
    eval(as.call(list(quote(substitute), as.name(name), box)), baseenv())
  }

  written <- function(x, name, env) {
    if (is.symbol(x)) {
      from <- as.character(x)
      if (grepl(SECRET, name, ignore.case = TRUE, perl = TRUE) || grepl(SECRET, from, ignore.case = TRUE, perl = TRUE)) return(HIDDEN)
      at <- env
      while (!identical(at, emptyenv()) && !identical(at, baseenv())) {
        if (exists(from, envir = at, inherits = FALSE)) {
          if (bindingIsActive(x, at)) return(from)
          k <- if (top > 0L) which(vapply(frames[seq_len(top)], identical, NA, at)) else integer()
          v <- peek(from, at)
          if (is.symbol(v) || is.call(v)) {   # not worked out yet, or handed down: what did the caller say?
            old <- if (length(k)) given[[k[length(k)]]][from] else NA_character_
            return(if (is.null(old) || is.na(old)) from else unname(old))
          }
          return(brief(v, name))
        }
        at <- parent.env(at)
      }
      return(from)
    }
    if (grepl(SECRET, name, ignore.case = TRUE, perl = TRUE)) return(HIDDEN)
    if (is.call(x)) substr(code(x), 1L, 60L) else brief(x, name)
  }

  arguments <- function(names, env, from) {
    said <- character()
    for (name in names) {
      if (length(said) >= 6L) break
      if (name == "...") {
        dots <- eval(as.call(list(SUBSTITUTE, quote(list(...)))), env)
        for (i in seq_along(dots)[-1L]) {
          if (length(said) >= 6L) break
          nm <- if (is.null(names(dots))) "" else names(dots)[[i]]
          x <- if (identical(dots[[i]], quote(expr = ))) "" else written(dots[[i]], nm, from)
          said <- c(said, if (nzchar(nm)) structure(x, names = nm) else structure(x, names = "..."))
        }
      } else if (!isTRUE(eval(as.call(list(MISSING, as.name(name))), env))) {
        said <- c(said, structure(written(peek(name, env), name, from), names = name))
      }
    }
    said
  }

  # -- a function starts, a function is done --
  close_from <- function(k, t) {          # these left without saying so
    while (top >= k) {
      call <- calls[[top]]
      if (!is.null(call)) out("\"step\"", "\"gives back\"", call, tell(fns[top]), "null", -1, sprintf("%.6f", t), "\"\"", "\"\"")
      drop_top()
    }
  }

  drop_top <- function() {
    frames[top] <<- list(NULL); given[top] <<- list(NULL)
    top <<- top - 1L
  }

  entered <- function(id, n, env) {
    t <- now()
    if (t - window > 0.1) tick(t)
    while (top > 0L && (depth[top] >= n || !identical(sys.frame(depth[top]), frames[[top]]))) close_from(top, t)
    by <- 0L                              # who called: whoever wrote the call, not whoever needed the answer
    if (top > 0L) {
      at <- n; tries <- 0L
      while (at > 0L && by == 0L && tries < 60L) {
        up <- sys.parent(3L + tries); tries <- tries + 1L
        if (up >= at) break
        at <- up
        by <- match(at, depth[seq_len(top)], 0L)
      }
      if (by == 0L) by <- top
    }
    caller <- if (by) fns[by] else -1L
    key <- paste(caller, id)
    seen <- used[[key]]
    used[[key]] <- seen <- if (is.null(seen)) 1L else seen + 1L
    call <- NULL
    said <- NULL
    if (seen <= BURST || slow > 0) {
      f <- about[[id + 1L]]
      from <- sys.parent(3L)
      said <- safely(arguments(f$args, env, if (from > 0L) sys.frame(from) else globalenv()), NULL)
      count <<- count + 1L
      call <- count
      shown <- if (length(said)) paste0(ifelse(names(said) == "...", "", paste0(names(said), "=")), said) else character()
      out("\"step\"", "\"calls\"", call, tell(id), if (by) or_null(calls[[by]]) else "null", tell(caller), sprintf("%.6f", t),
          "\"MainThread\"", text(paste(c(shown[seq_len(min(5L, length(shown)))], if (length(shown) > 5L) MORE), collapse = ", ")))
    } else {
      old <- missed[[key]]
      missed[[key]] <- if (is.null(old)) c(caller, id, 1L) else old + c(0L, 0L, 1L)
    }
    top <<- top + 1L
    depth[top] <<- n; frames[[top]] <<- env; calls[top] <<- list(call); fns[top] <<- id; given[top] <<- list(said)
    if (slow > 0) Sys.sleep(slow)
  }

  left <- function(id, n, env, value) {
    k <- top
    while (k > 0L && !(depth[k] == n && identical(frames[[k]], env))) k <- k - 1L
    if (k == 0L) return()
    t <- now()
    if (k < top) close_from(k + 1L, t)
    call <- calls[[k]]
    if (!is.null(call)) {
      failed <- identical(value, NOTHING)
      said <- if (failed) "" else safely(brief(value), "?")
      out("\"step\"", if (failed) "\"fails\"" else "\"gives back\"", call, tell(id), "null", -1, sprintf("%.6f", t), "\"\"", text(said))
    }
    drop_top()
    if (slow > 0 && !is.null(call)) Sys.sleep(slow)
  }

  enter <- function(id) {
    if (busy || gone) return(invisible())
    busy <<- TRUE; on.exit(busy <<- FALSE)
    n <- sys.parent(); env <- parent.frame()
    safely(entered(id, n, env), NULL)
    pass_on(n)
    invisible()
  }

  leave <- function(id) {
    if (busy || gone) return(invisible())
    value <- returnValue(NOTHING)
    busy <<- TRUE; on.exit(busy <<- FALSE)
    n <- sys.parent(); env <- parent.frame()
    safely(left(id, n, env, value), NULL)
    pass_on(n)
    invisible()
  }

  # -- your project's functions: where each one is, read from the files --
  look <- function() {
    known <<- new.env()
    todo <- sub("/$", "", ROOT); found <- character(); seen <- 0L
    while (length(todo) && length(found) < 3000L && seen < 5000L) {
      d <- todo[1L]; todo <- todo[-1L]; seen <- seen + 1L
      inside <- list.files(d, all.files = FALSE, no.. = TRUE)
      full <- file.path(d, inside)
      is_r <- grepl("\\.[rR]$", inside)
      found <- c(found, full[is_r])
      rest <- full[!is_r & !inside %in% SKIP & !grepl("\\.[A-Za-z0-9]{1,5}$", inside)]
      if (length(rest)) todo <- c(todo, rest[dir.exists(rest)])
    }
    for (f in found) safely({
      if (file.size(f) < 1e6) {
        lines <- readLines(f, warn = FALSE)
        for (name in names(redefined)) if (any(grepl(DEFINES[[name]], lines, perl = TRUE, useBytes = TRUE))) redefined[[name]] <<- TRUE
        source <- read(f, keep.source = TRUE, encoding = "UTF-8")
        refs <- attr(source, "srcref")
        for (i in seq_along(source)) walk(source[[i]], substring(f, nchar(ROOT) + 1L), refs[[i]][[1L]], if (tolower(basename(f)) == "server.r") "server" else "", "")
      }
    }, NULL)
  }

  # Signs that a project has its own `{`, on.exit or `function`. `{` is taken for redefined if its name is written down
  # at all: then it costs speed in loops, as R's compiler doesn't look inside, and nothing else.
  DEFINES <- c(.Internal = "[\"'`]\\.Internal\\\\?[\"'`]|\\.Internal\\s*(<-|<<-|=(?!=))|->>?\\s*\\.Internal",
               `{` = "[\"'`]\\{\\\\?[\"'`]",
               on.exit = "(^|[^.\\w])on\\.exit[\"'`\\\\]*\\s*(<-|<<-|=(?!=)|,|\\)\\s*$)|->>?\\s*[\"'`]?on\\.exit",
               `function` = "[\"'`]function[\"'`\\\\]*\\s*(<-|<<-|=(?!=))|->>?\\s*[\"'`]function|(assign|makeActiveBinding|delayedAssign)\\s*\\(\\s*[\"'`]function")
  standard <- function(name, env) {       # is this R's own, seen from there? Without working out anyone's promise
    while (!identical(env, emptyenv()) && !identical(env, .AutoloadEnv) && !identical(env, baseenv()) && !identical(env, .BaseNamespaceEnv)) {
      if (exists(name, envir = env, inherits = FALSE)) return(FALSE)
      env <- parent.env(env)
    }
    TRUE
  }

  plainly <- function(e) paste(AS_CODE(e, width.cutoff = 500L, backtick = TRUE, control = c("keepNA", "keepInteger")), collapse = "\n")
  rough <- function(e) if (head_of(e) == "function") paste(c(names(e[[2L]]), length(e[[3L]])), collapse = ",") else as.character(length(e))

  register <- function(e, file, line, name, args) {
    id <- length(about)
    about[[id + 1L]] <<- list(file = file, line = line, name = name, args = args)
    key <- plainly(e)
    known[[key]] <<- c(known[[key]], id)
    quick[[rough(e)]] <<- TRUE
  }

  head_of <- function(e) {
    h <- e[[1L]]
    if (is.symbol(h)) as.character(h)
    else if (is.call(h) && length(h) == 3L && (identical(h[[1L]], quote(`::`)) || identical(h[[1L]], quote(`:::`)))) as.character(h[[3L]])
    else ""
  }

  # Shiny's blocks of code, which it turns into functions later. Others are only taken for one if they fill an output.
  BLOCKS <- c("reactive", "eventReactive", "observe", "observeEvent", "renderText", "renderPrint", "renderPlot", "renderTable",
              "renderUI", "renderImage", "renderCachedPlot", "renderDataTable", "renderDT", "renderPlotly", "renderLeaflet")
  is_block <- function(head, name = "") head %in% BLOCKS || startsWith(name, "output$") && grepl("^render[A-Z_]", head)

  walk <- function(e, file, line, name, cls) {
    if (!is.call(e)) return()
    head <- head_of(e)
    if (head %in% QUOTES) return()
    if (head == "function") {
      for (it in intersect(names(e[[2L]]), names(redefined))) redefined[[it]] <<- TRUE
      if (nzchar(name)) {
        own[[name]] <<- TRUE
        register(e, file, line, paste0(if (nzchar(cls)) paste0(cls, "."), name, "()"), names(e[[2L]]))
      }
      return(walk(e[[3L]], file, line, "", ""))
    }
    if (head %in% c("<-", "<<-", "=", ":=") && length(e) == 3L) {
      to <- e[[2L]]
      name <- if (is.symbol(to) || is.character(to)) as.character(to) else if (is.call(to) && head_of(to) %in% c("$", "@")) code(to) else ""
      if (head_of2(e[[3L]]) == "function" && grepl("[$]", name) && !startsWith(name, "output$")) name <- sub("$", ".", name, fixed = TRUE)
      return(walk(e[[3L]], file, line, name, cls))
    }
    names <- names(e)
    if (is_block(head, name)) {
      what <- if (head == "observeEvent" && length(e) > 1L) paste("when", code(e[[2L]]), "changes")
              else if (!nzchar(name) || head == "observe") head else if (startsWith(name, "output$")) name else paste0(name, "()")
      register(e, file, line, what, character())
      name <- ""
    }
    if (head %in% c("R6Class", "setRefClass")) {
      cls <- if (length(e) > 1L && is.character(e[[2L]])) e[[2L]] else name
    } else if (head == "setMethod" && length(e) > 3L) {
      sig <- e[[3L]]
      if (is.call(sig) && length(sig) > 1L) sig <- sig[[2L]]
      return(walk(e[[4L]], file, line, if (is.character(e[[2L]])) e[[2L]] else "", if (is.character(sig)) sig[[1L]] else ""))
    }
    refs <- if (head == "{") attr(e, "srcref") else NULL
    keeps <- nzchar(cls) || head %in% c("list", "c", "shinyApp", "runApp")
    for (i in seq_along(e)[-1L]) {
      if (identical(e[[i]], quote(expr = ))) next
      at <- if (is.null(refs) || i > length(refs)) line else refs[[i]][[1L]]
      nm <- if (head == "shinyServer") "server" else if (keeps && !is.null(names) && nzchar(names[[i]])) names[[i]] else ""
      if (head == "(") nm <- name
      if (is.call(e[[i]]) && head_of2(e[[i]]) == "function" && length(e[[i]]) > 3L) at <- e[[i]][[4L]][[1L]]
      walk(e[[i]], file, at, nm, cls)
    }
  }
  head_of2 <- function(e) if (is.call(e)) head_of(e) else ""

  find <- function(e) {
    if (redefined[[".Internal"]]) return(NULL)
    if (is.null(quick[[rough(e)]])) return(NULL)
    ids <- known[[plainly(e)]]
    if (is.null(ids)) return(NULL)
    if (length(ids) > 1L) {               # the same function written twice: go by its place, or take turns
      ref <- if (head_of(e) == "function" && length(e) > 3L) e[[4L]] else NULL
      if (!is.null(ref)) {
        same <- ids[vapply(ids, function(i) about[[i + 1L]]$line == ref[[1L]], NA)]
        if (length(same)) return(same[[1L]])
      }
      known[[plainly(e)]] <<- c(ids[-1L], ids[1L])
    }
    ids[[1L]]
  }

  # -- adding the two steps --
  # They look us up by name and do nothing if we aren't there, in case your program saves a function and loads
  # it again some other day. Plain code only, as other tools walk through function bodies too.
  # What .Internal() is given isn't looked up where your code is, so all of this rests on a single name.
  # If a project has a .Internal of its own, nothing is added to it: it runs as always, and we don't see it.
  internally <- function(call) as.call(list(quote(.Internal), call))
  from_base <- function(name, otherwise = NULL, kind = "function", env = from_base("base", NULL, "environment", internally(quote(getNamespaceRegistry()))))
    internally(as.call(list(quote(get0), name, env, kind, FALSE, otherwise)))
  step <- function(which, id) as.call(list(from_base(which, from_base("invisible")), id))
  is_from <- function(e, name)
    is.call(e) && length(e) == 2L && identical(e[[1L]], quote(.Internal)) &&
      is.call(e[[2L]]) && length(e[[2L]]) == 6L && identical(e[[2L]][[2L]], name)
  is_step <- function(e, which = ".codemap_enter") is.call(e) && length(e) == 2L && is_from(e[[1L]], which)

  uses <- function(body, names) any(names %in% all.names(body))

  with_steps <- function(body, id) {
    first <- list(step(".codemap_enter", id))
    if (!uses(body, c("Tailcall", "Exec"))) first <- c(first, as.call(list(from_base("on.exit"), step(".codemap_leave", id))))
    if (redefined[["{"]]) return(as.call(c(from_base("{"), first, if (is.null(body)) list(NULL) else body)))
    if (is.call(body) && identical(body[[1L]], quote(`{`))) {
      rest <- as.vector(body, "list")[-1L]
      new <- as.call(c(quote(`{`), first, if (length(rest)) rest else list(NULL)))
      marks <- attributes(body)
      if (!is.null(marks$srcref)) marks$srcref <- marks$srcref[c(1L, rep(1L, length(first)), seq_along(marks$srcref)[-1L], if (!length(rest)) 1L)]
      attributes(new) <- marks
      new
    } else as.call(c(quote(`{`), first, if (is.null(body)) list(NULL) else body))
  }

  change <- function(e, id = NULL) {
    if (!is.call(e)) return(e)
    head <- head_of(e)
    if (head %in% QUOTES) return(e)
    if (head == "function") {
      if (is.call(e[[3L]]) && length(e[[3L]]) > 1L && is_step(e[[3L]][[2L]])) return(e)
      id <- find(e)
      body <- e[[3L]]
      # R only sees a tail call as one if it's in a block that is written as `{`, so then there's no room for our steps
      if (redefined[["{"]] && uses(body, c("Tailcall", "Exec"))) id <- NULL
      if (is.call(body)) {
        first <- body
        while (is.call(first) && identical(first[[1L]], quote(`{`)) && length(first) == 2L) first <- first[[2L]]
        if (head_of2(first) %in% c("UseMethod", "standardGeneric")) return(e)   # others check for exactly this
      }
      new <- change(body, id)
      if (!is.null(id)) {
        before[[id + 1L]] <<- list(body)
        new <- with_steps(new, id)
      }
      if (!is.null(new)) e[[3L]] <- new
      return(e)
    }
    if ((head %in% BLOCKS || grepl("^render[A-Z_]", head)) && isNamespaceLoaded("shiny") && is.null(own[[head]])) {
      mine <- find(e)
      at <- if (head %in% c("observeEvent", "eventReactive")) 3L else 2L
      if (!is.null(names(e))) {
        named <- match(c("handlerExpr", "valueExpr", "expr", "x"), names(e), 0L)
        named <- named[named > 0L]
        if (length(named)) at <- named[[1L]] else if (nzchar(names(e)[[min(at, length(e))]])) mine <- NULL
      }
      if (!is.null(mine) && length(e) >= at && !identical(e[[at]], quote(expr = )) && !uses(e, c("quoted", "env"))) {
        for (i in seq_along(e)[-1L]) if (is.call(e[[i]]) && i != at) e[[i]] <- change(e[[i]], id)
        before[[mine + 1L]] <<- list(e[[at]])
        e[[at]] <- with_steps(change(e[[at]], mine), mine)
        return(e)
      }
    }
    for (i in seq_along(e)) if (is.call(e[[i]])) e[[i]] <- change(e[[i]], id)
    if (head == "on.exit" && !is.null(id) && !(redefined[["on.exit"]] && is.symbol(e[[1L]]))) {   # on.exit(x) throws away what was there before, our note too
      given <- if (is.null(names(e))) rep("", length(e)) else names(e)
      rest <- given[-1L]
      add <- match("add", given, 0L)
      if (!add && sum(rest == "") > 1L) add <- which(given == "")[3L]
      if (!add || identical(e[[add]], FALSE)) {
        at <- match("expr", given, 0L)
        if (!at && any(rest == "")) at <- which(given == "")[2L]
        if (at && !is.na(at)) e[[at]] <- as.call(list(from_base("{"), e[[at]], step(".codemap_leave", id)))
        else e <- as.call(c(as.vector(e, "list"), step(".codemap_leave", id)))
      }
    }
    e
  }

  ready <- function() if (is.null(known)) look()

  parsed <- function(all) {               # what parse() gives back, whoever asked for it
    if (busy) return(all)
    busy <<- TRUE; on.exit(busy <<- FALSE)
    all <- safely({
      ready()
      if (redefined[["function"]]) return(all)     # yours might do anything with the code it's given
      for (i in seq_along(all)) if (is.call(all[[i]])) {
        new <- change(all[[i]])
        if (!identical(new, all[[i]])) all[[i]] <- new
      }
      all
    }, all)
    pass_on(0L)
    all
  }

  make <- function(formals, body, srcref) {
    e <- sys.call(); env <- parent.frame()
    new <- e
    if (!busy) {
      busy <<- TRUE; on.exit(busy <<- FALSE)
      new <- safely({
        ready()
        now_own <- FALSE
        for (name in c("{", "on.exit", ".Internal")) if (!redefined[[name]] && !standard(name, env)) redefined[[name]] <<- now_own <- TRUE
        change(if (now_own) undo(e) else e)        # it may have been given its steps before we knew
      }, e)
      busy <<- FALSE
      pass_on(0L)
    }
    new[[1L]] <- FUNCTION
    eval(new, env)
  }

  # -- a program that looks at its own functions sees what was written --
  undo <- function(e) {
    if (is.expression(e) && !is.object(e)) {
      for (i in seq_along(e)) if (is.call(e[[i]])) e[[i]] <- undo(e[[i]])
      return(e)
    }
    if (!is.call(e)) return(e)
    if (length(e) > 1L && is_step(e[[2L]])) {
      old <- before[[e[[2L]][[2L]] + 1L]][[1L]]
      return(if (is.call(old)) undo(old) else old)
    }
    for (i in seq_along(e)) if (is.call(e[[i]])) {
      new <- undo(e[[i]])
      if (is.null(new)) e[i] <- list(NULL) else e[[i]] <- new
    }
    e
  }

  as_written <- function(f) {
    if (is.call(f) || is.expression(f)) return(safely(undo(f), f))
    if (typeof(f) != "closure") return(f)
    body <- as_is(f)
    if (!is.call(body) || length(body) < 2L || !is_step(body[[2L]])) return(f)
    old <- before[[body[[2L]][[2L]] + 1L]]
    if (is.null(old)) return(f)
    marks <- attributes(f)
    new <- as.function.default(c(formals(f), old), environment(f))
    attributes(new) <- marks
    new
  }
  as_is <- body
  replace <- function(name, value) {
    base <- baseenv()
    locked <- bindingIsLocked(name, base)
    if (locked) unlockBinding(name, base)
    assign(name, value, envir = base)
    if (locked) lockBinding(name, base)
  }
  first_step <- function(name, arg) {
    f <- get(name, baseenv())
    all <- body(f)
    add <- eval(as.call(list(quote(substitute), quote(if (is.call(a) || is.function(a) || is.expression(a)) a <- fix(a)), list(a = as.name(arg), fix = as_written))))
    body(f) <- as.call(c(quote(`{`), add, all))
    f
  }

  around <- function(name, tidy) {        # the same function, with its answer tidied up
    f <- get(name, baseenv())
    body(f) <- as.call(list(tidy, body(f), quote(parent.frame())))
    f
  }
  without_notes <- function(e) {
    ours <- function(x) is_step(x, ".codemap_leave")
    if (ours(e)) return(NULL)
    if (!is.call(e) || !identical(e[[1L]], quote(`{`)) && !is_from(e[[1L]], "{")) return(e)
    parts <- as.vector(e, "list")[-1L]
    mine <- vapply(parts, ours, NA)
    kept <- lapply(parts, without_notes)[!mine]
    if (length(kept) == 0L) NULL else if (length(kept) == 1L) kept[[1L]] else as.call(c(quote(`{`), kept))
  }
  around_parse <- function(f) {           # source() has its own way to call the parser
    go <- function(e) {
      if (!is.call(e)) return(e)
      if (identical(e[[1L]], quote(.Internal)) && is.call(e[[2L]]) && identical(e[[2L]][[1L]], quote(parse))) return(as.call(list(parsed, e)))
      for (i in seq_along(e)) if (is.call(e[[i]])) e[[i]] <- go(e[[i]])
      e
    }
    body(f) <- go(body(f))
    f
  }

  tryCatch({
    changed <- list(deparse = first_step("deparse", "expr"), dput = first_step("dput", "x"), print.function = first_step("print.function", "x"))
    changed$body <- around("body", function(b, asks) {
      if (!is.call(b) || length(b) < 2L || !is_step(b[[2L]])) return(b)
      # R itself, making it faster, and Shiny, which builds new functions from old ones: with ours still in
      if (environmentName(topenv(asks)) %in% c("compiler", "shiny", "rlang")) return(b)
      if (exists("value", envir = asks, inherits = FALSE) && identical(topenv(asks), .BaseNamespaceEnv)) return(b)   # `formals<-`
      before[[b[[2L]][[2L]] + 1L]][[1L]]
    })
    changed$sys.on.exit <- sys.on.exit      # it looks at who called it, so it has to finish first
    body(changed$sys.on.exit) <- as.call(list(quote(`{`), call("<-", quote(e), as_is(sys.on.exit)), as.call(list(without_notes, quote(e)))))
    changed$parse <- around("parse", function(e, asks) parsed(e))
    changed$source <- around_parse(source)
    # R compiles a function when it has been used a little. For ours that has to be now: later on, methods of yours
    # for as.list() or your own `:::` would be used for it.
    if (Sys.getenv("R_ENABLE_JIT") != "0") {
      us <- environment()
      for (name in ls(us)) if (typeof(us[[name]]) == "closure" && !name %in% c("read", "AS_CODE", "as_is")) us[[name]] <- compiler::cmpfun(us[[name]])
      changed <- lapply(changed, compiler::cmpfun)
    }
    assign(".codemap_enter", enter, envir = baseenv())
    assign(".codemap_leave", leave, envir = baseenv())
    for (name in names(changed)) replace(name, changed[[name]])
    # Everyone's search() ends with "Autoloads" and then base R. This is found first, and isn't in anyone's way.
    assign("function", make, envir = .AutoloadEnv)
    reg.finalizer(environment(), function(e) safely(if (!gone && pid == Sys.getpid()) { tick(now()); out("\"bye\"") }, NULL), onexit = TRUE)
  }, error = function(e) NULL)
}, new.env(TRUE, baseenv()))              # right on top of base R, where nothing you define can get in between
if (nzchar(Sys.getenv("CODEMAP_R_TESTS"))) source(Sys.getenv("CODEMAP_R_TESTS"))
