# 2. JavaScript in the browser

Read AGENTS.md and CONTRIBUTING.md first.

Node is already followed live. Add JavaScript running in the browser, so a click can be followed from the page, through the server, to the database.

- Reuse the ideas in codemap/recorders/node_recorder.cjs.
- Compare these two and recommend one before building: a local proxy in front of the dev server that adds recording to the app's own scripts, or a plugin for dev servers such as Vite.
- Use source maps so functions show their original file and line, including TypeScript, JSX, Vue and Svelte.
- Follow clicks, form submits, page loads, component renders, fetch and XMLHttpRequest.
- Send events only to a receiver on 127.0.0.1. Accept them only from this run, using a random token.
- Join browser requests to the server functions that handle them. Don't add request headers that could trigger CORS problems.
- Show localStorage, sessionStorage and IndexedDB on the "d" storage screen, with secrets hidden.
- Keep hot reload working. Leave libraries in node_modules out.
- Test in a real browser with a Vite React app, a Vue app and a plain HTML page. Then try Next.js and say plainly what does and doesn't work.
