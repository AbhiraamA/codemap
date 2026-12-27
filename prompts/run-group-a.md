# Group A: three agents at once

Use this after prompt 1 is finished and merged to main, with this prompts folder committed too.

Start 3 subagents in parallel in the background, each with worktree isolation and its own branch:

- browser: do prompts/2-browser.md
- dotnet-kotlin: do prompts/3-csharp-kotlin.md
- r-elixir: do prompts/6-r-elixir.md

Rules for all of them:

- Read AGENTS.md and CONTRIBUTING.md first.
- Commit to your own branch only. Don't merge or push.
- Don't edit README.md or codemap/help.txt. Report the lines you'd add.
- Keep changes to shared files small, such as settings.py, copy.py, build.py, launch.py and feed.py.
- Where your prompt says to ask me, show me or explain something first, stop and report back.
- If a test fails while other agents are running, rerun it alone before calling it a real failure.

When they finish, review each branch and tell me what was tested and what wasn't. After I say yes, merge them one at a time, running all tests after each merge. Then update README.md and codemap/help.txt once, for everything.
