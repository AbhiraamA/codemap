# 6. R, Elixir and Erlang

Read AGENTS.md and CONTRIBUTING.md first.

Add R, then Elixir and Erlang together. Map first, then live. Commit R separately. Start by checking that R, Elixir, Erlang and rebar3 are installed, and say what's missing.

- R: find functions, calls, source() and library(). Go live with a startup profile that wraps only the project's own functions. Arguments in R aren't calculated until they're used, so describing one must never force it. Handle S3, S4, R6 and Shiny apps.
- Elixir and Erlang: find modules, functions and calls, including pipes. Go live with the Erlang VM's built-in tracing, limited to the project's modules, with a cap so a busy app isn't flooded.
- Show GenServers and message passing between processes on the map, since that's how these apps really work. Group processes that run the same code.
- Support Rscript, `mix run`, `mix test`, iex, Phoenix and rebar3.
- Test on a real R package, a Shiny app, a Phoenix app and an Erlang project.
