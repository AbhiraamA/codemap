# 3. C# and Kotlin

Read AGENTS.md and CONTRIBUTING.md first.

C# and Kotlin are on the map but can't be followed live. Add that. Finish and commit C# before starting Kotlin. Start by checking that the .NET SDK, a JDK, Kotlin and Gradle are installed, and say what's missing.

- Follow the pattern in codemap/compiled/java.py and codemap/recorders/JavaRecorder.java, with changes in codemap/compiled/copy.py and codemap/compiled/build.py.
- C#: support `dotnet run` and `dotnet test`. Handle async methods, iterators, one-line (=>) methods, constructors, properties, lambdas, records and top-level programs. Async work must keep its correct parent. Structs and ref/out/span parameters must still compile.
- Kotlin: support Gradle and single files. Handle suspend functions, one-line (=) functions, extension functions, lambdas, constructors and companion objects. Coroutines must keep their correct parent. It should share a recorder with Java, so mixed projects show as one program.
- Show uncaught exceptions as problems with file and line.
- Test on a real ASP.NET Core app and a real Ktor or Spring Kotlin app.
