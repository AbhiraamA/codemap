# 8. Assembly (optional)

Read AGENTS.md and CONTRIBUTING.md first.

Add assembly to the map only. Don't build live recording.

- Read .s, .S and .asm files for x86-64 and ARM64, in GNU and NASM style.
- Treat global labels and .type @function symbols as functions. Treat other labels as places inside them. Link call, bl and jumps to other functions.
- Link assembly to the C, C++ and Rust code that calls it, in both directions.
- Mark indirect calls as unknown instead of guessing.
- Test on a real project that mixes C and assembly.
- At the end, say in a few lines whether live recording would be practical, and what it would cost.
