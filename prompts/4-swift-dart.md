# 4. Swift, Objective-C and Dart

Swift apps and Objective-C need a Mac with Xcode.

Read AGENTS.md and CONTRIBUTING.md first.

Add Swift, Objective-C and Dart: first the map, then live. Commit each language separately. Start by checking that this machine has Xcode, the iOS simulator, Dart and Flutter, and say what's missing.

- Map: add the file types to codemap/settings.py and teach codemap/readers/ to find functions, methods, calls and imports. Mixed Swift and Objective-C projects should link up.
- Objective-C: reuse codemap/compiled/c.py and the C recorder, including the memory and thread checks. Note that .m files are also used by MATLAB, so tell them apart.
- Swift: use `defer` to notice when a function ends. Handle async, actors, throwing functions, initializers, closures, computed properties and SwiftUI views. Support `swift run` first, then Xcode projects in the simulator.
- Dart: use try/finally. Handle async, async*, sync*, arrow functions and constructors. Support `dart run` first, then Flutter.
- Apps in a simulator or on a phone may not be able to write to codemap's temporary folder, so design a safe local way to send events back. Explain it to me before building it.
- Test on one real command-line project and one real app per language.
