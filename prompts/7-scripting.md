# 7. Scripting languages

Read AGENTS.md and CONTRIBUTING.md first.

Add Bash, then Perl, Lua and PowerShell. Map first, then live. Commit each separately, and stop after Bash to show me before going on.

- Bash: find functions, sourced files and the programs a script starts. Go live with BASH_ENV and a DEBUG trap. Keep the script's own traps, exit codes, output and `set -e` behavior exactly the same. The most useful part is showing a script starting other programs codemap already follows, all on one map.
- Perl: use a debugger module loaded through PERL5OPT.
- Lua: use debug.sethook loaded through LUA_INIT.
- PowerShell: suggest an approach and its limits before building.
- For each one, compare output and exit codes with and without recording. They must match.
- Test on real scripts, not only samples.
