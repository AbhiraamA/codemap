// The recorder built into Java and Kotlin programs, as a class in the temporary copy.
// Writes one line of JSON per thing that happens, in the same format as every other recorder (see live/feed.py).
package codemaprec;

import java.io.FileOutputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Map;
import java.util.Queue;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.regex.Pattern;

/** One call. What's added to each method holds on to this until the method ends. */
public final class JavaRecorder implements AutoCloseable {
    private static final int BURST = 25; // full detail for this many calls per route, every tenth of a second
    private static final String DIR = System.getenv("CODEMAP_LIVE");
    private static final Pattern SECRET = Pattern.compile("(?i)pass(word|wd|phrase)?$|passw|secret|token|api_?key|private_?key|credential|auth(orization)?$|cookie|session_?id");
    /** Their size() is safe to ask for. Anything else could be, or wrap, a list the program wrote itself. */
    private static final Set<String> COUNTED = new HashSet<>(Arrays.asList("java.util.ArrayList", "java.util.LinkedList", "java.util.HashMap", "java.util.LinkedHashMap", "java.util.HashSet", "java.util.LinkedHashSet",
        "java.util.TreeMap", "java.util.TreeSet", "java.util.ArrayDeque", "java.util.PriorityQueue", "java.util.Arrays$ArrayList", "java.util.Collections$SingletonList", "java.util.Collections$EmptyList",
        "java.util.ImmutableCollections$List12", "java.util.ImmutableCollections$ListN", "java.util.ImmutableCollections$SetN", "java.util.ImmutableCollections$MapN", "kotlin.collections.EmptyList"));

    // Some servers load your code twice, each time with a recorder of its own. All of them share what's below, so it can only be made of Java's own classes.
    // A call is {function, number, the call it came from}. What a thread is doing is {its call, the coroutine it's running (see KotlinCoroutines)}.
    private static final ThreadLocal<Object[]> doing;
    private static final ConcurrentHashMap<Integer, Boolean> told;
    private static final ConcurrentHashMap<Long, AtomicInteger> used;
    private static final AtomicLong calls, window, slow;
    private static final Queue<String> waiting;
    private static final AtomicBoolean writing;
    private static final OutputStream out;
    private static final Object[] SHARED;
    private static final JavaRecorder OFF = new JavaRecorder(null);

    private final Object[] me;
    private boolean failed;
    private JavaRecorder(Object[] me) { this.me = me; }

    static {
        Object[] all = DIR == null ? null : earlier();
        boolean first = all == null;
        if (first) all = new Object[] {ThreadLocal.withInitial(() -> new Object[2]), new ConcurrentHashMap<Integer, Boolean>(), new ConcurrentHashMap<Long, AtomicInteger>(), new AtomicLong(), new AtomicLong(), new AtomicLong(), new ConcurrentLinkedQueue<String>(), new AtomicBoolean(), null};
        long[] ids = first && DIR != null ? processIds() : null;
        if (ids != null) try { all[8] = new FileOutputStream(DIR + "/" + ids[0] + "-" + System.currentTimeMillis() + ".log", true); } catch (Throwable e) { }
        SHARED = all;
        doing = cast(all[0]); told = cast(all[1]); used = cast(all[2]); calls = cast(all[3]); window = cast(all[4]); slow = cast(all[5]); waiting = cast(all[6]); writing = cast(all[7]); out = cast(all[8]);
        if (first && out != null) {
            try {
                String name = System.getenv("CODEMAP_NAME"), language = System.getenv("CODEMAP_JVM");
                put("[\"hello\"," + ids[0] + "," + ids[1] + "," + quote(language == null ? "Java" : language) + "," + quote(name == null ? "program" : name) + "]");
                Runtime.getRuntime().addShutdownHook(new Thread(JavaRecorder::finish));
            } catch (Throwable e) { }
        }
    }
    @SuppressWarnings("unchecked") private static <T> T cast(Object o) { return (T) o; }
    public static Object[] shared() { return SHARED; }
    private static Object[] earlier() {
        try {
            Class<?> other = ClassLoader.getSystemClassLoader().loadClass("codemaprec.JavaRecorder");
            return other == JavaRecorder.class ? null : (Object[]) other.getMethod("shared").invoke(null);
        } catch (Throwable e) { return null; }
    }

    /** This process and the one that started it. Found by name, because Java 8 doesn't have ProcessHandle. */
    private static long[] processIds() {
        try {
            Class<?> h = Class.forName("java.lang.ProcessHandle");
            Object me = h.getMethod("current").invoke(null);
            java.util.Optional<?> up = (java.util.Optional<?>) h.getMethod("parent").invoke(me);
            return new long[] {(Long) h.getMethod("pid").invoke(me), up.isPresent() ? (Long) h.getMethod("pid").invoke(up.get()) : 0L};
        } catch (Throwable e) {
            try { return new long[] {Long.parseLong(Paths.get("/proc/self").toRealPath().getFileName().toString()), 0L}; } catch (Throwable e2) { return new long[] {System.nanoTime() % 100000, 0L}; }
        }
    }

    /** Nobody waits here: whoever finds the file free writes for everyone. A lock would make threads take turns, and hide real races. */
    private static void put(String line) {
        waiting.add(line);
        while (!waiting.isEmpty() && writing.compareAndSet(false, true)) {
            try {
                StringBuilder all = new StringBuilder();
                for (String one; all.length() < 100000 && (one = waiting.poll()) != null; ) all.append(one).append('\n');
                out.write(all.toString().getBytes(StandardCharsets.UTF_8));
            } catch (Throwable ignored) { } finally { writing.set(false); }
        }
    }
    private static void finish() {
        try {
            window.set(0);
            tick();
            put("[\"bye\"]");
            for (int i = 0; i < 100 && (!waiting.isEmpty() || writing.get()); i++) Thread.sleep(5);
        } catch (Throwable ignored) { }
    }
    private static String quote(String s) {
        StringBuilder b = new StringBuilder("\"");
        for (char c : s.toCharArray()) {
            if (c == '"' || c == '\\') b.append('\\').append(c);
            else if (c < 32 || c == 127) b.append(String.format("\\u%04x", (int) c));
            else b.append(c);
        }
        return b.append('"').toString();
    }

    /** Every tenth of a second: report what was too fast to describe, and check the speed setting. */
    private static void tick() {
        long t = System.currentTimeMillis(), last = window.get();
        if (t - last < 100 || !window.compareAndSet(last, t)) return;
        for (Map.Entry<Long, AtomicInteger> e : used.entrySet()) {
            int n = e.getValue().getAndSet(0);
            if (n > BURST) put("[\"count\"," + (int) (e.getKey() >> 32) + "," + (int) (long) e.getKey() + "," + (n - BURST) + "]");
        }
        double s = 0;
        try {
            Path speed = Paths.get(DIR, "speed");
            if (Files.exists(speed)) s = Double.parseDouble(new String(Files.readAllBytes(speed)).trim());
        } catch (Throwable ignored) { }
        slow.set(Double.doubleToLongBits(s));
    }
    private static double slow() { return Double.longBitsToDouble(slow.get()); }
    private static void pause() {
        for (double left = slow(); left > 0; left -= 0.05) {
            try { Thread.sleep((long) (Math.min(left, 0.05) * 1000)); } catch (InterruptedException e) { Thread.currentThread().interrupt(); return; }
            tick();
            if (slow() == 0) return;
        }
    }

    public static JavaRecorder in(int id, String file, int line, String name, String names, Object... args) {
        if (out == null) return OFF;
        try {
            Object[] now = doing.get(), up = (Object[]) now[0];
            int by = up == null ? -1 : (Integer) up[0];
            tick();
            if (!told.containsKey(id)) {
                put("[\"fn\"," + id + "," + quote(file) + "," + line + "," + quote(name) + "]");
                told.put(id, true);
            }
            long route = ((long) by << 32) | (id & 0xffffffffL);
            AtomicInteger count = used.get(route);
            if (count == null) { AtomicInteger fresh = new AtomicInteger(), old = used.putIfAbsent(route, fresh); count = old == null ? fresh : old; }
            boolean detail = count.incrementAndGet() <= BURST || slow() > 0;
            long call = detail ? calls.incrementAndGet() : 0;
            JavaRecorder me = new JavaRecorder(new Object[] {id, call, up});
            now(now, me.me);
            if (detail) {
                String thread = Thread.currentThread().getName();
                put("[\"step\",\"calls\"," + call + "," + id + "," + (up == null || (Long) up[1] == 0 ? "null" : up[1]) + "," + by + "," + time() + ","
                    + quote(thread.equals("main") ? "MainThread" : thread) + "," + quote(describe(names, args)) + "]");
                pause();
            }
            return me;
        } catch (Throwable e) { return OFF; }
    }
    /** A coroutine can move to another thread at any moment, so it always knows which call it's in. */
    private static void now(Object[] now, Object[] call) {
        now[0] = call;
        if (now[1] != null) ((Object[]) ((Object[]) now[1])[0])[0] = call;
    }

    /** An error is leaving this call. Kotlin only: Java's own way of closing things can't tell. */
    public void fail(Throwable e) {
        if (this == OFF) return;
        failed = true;
        boolean stopped = e instanceof java.util.concurrent.CancellationException;
        try { if ((Long) me[1] > 0) step(stopped ? "gives back" : "fails", stopped ? "cancelled" : simple(e.getClass())); } catch (Throwable ignored) { }
    }
    @Override public void close() {
        if (this == OFF) return;
        try {
            Object[] now = doing.get();
            for (Object[] at = (Object[]) now[0]; at != null; at = (Object[]) at[2])
                if (at == me) { now(now, (Object[]) me[2]); break; }
            me[2] = null; // or a program that keeps starting new work would hold on to every call it ever made
            if ((Long) me[1] > 0 && !failed) { step("gives back", ""); pause(); }
        } catch (Throwable ignored) { }
    }
    private void step(String what, String data) { put("[\"step\",\"" + what + "\"," + me[1] + "," + me[0] + ",null,-1," + time() + ",\"\"," + quote(data) + "]"); }
    private static String time() {
        java.time.Instant i = java.time.Instant.now();
        String micro = Integer.toString(1000000 + i.getNano() / 1000);
        return i.getEpochSecond() + "." + micro.substring(1);
    }

    private static String describe(String names, Object[] args) {
        if (names.isEmpty()) return "";
        StringBuilder b = new StringBuilder();
        int k = 0;
        for (String n : names.split(",")) {
            if (b.length() > 0) b.append(", ");
            if (n.charAt(0) == '~') { b.append(n, 1, n.length()); continue; } // a value we can't look at
            Object v = args[k++];
            b.append(n).append('=').append(SECRET.matcher(n).find() ? "•••" : brief(v));
        }
        return b.toString();
    }
    /** Never calls the program's own methods, so looking can't change anything. */
    private static String brief(Object v) {
        if (v == null) return "null";
        if (v instanceof String) { String s = (String) v; return quote(s.length() > 28 ? s.substring(0, 27) + "…" : s); }
        Class<?> c = v.getClass();
        if (v instanceof Number && c.getName().startsWith("java.") || v instanceof Boolean || v instanceof Character) return v.toString();
        if (v instanceof Enum) return ((Enum<?>) v).name();
        if (c.isArray()) return simple(c.getComponentType()) + "[" + java.lang.reflect.Array.getLength(v) + "]";
        if (COUNTED.contains(c.getName())) return simple(c) + " (" + (v instanceof Map ? ((Map<?, ?>) v).size() : ((java.util.Collection<?>) v).size()) + " items)";
        return simple(c);
    }
    private static String simple(Class<?> c) {
        try { String n = c.getSimpleName(); return n.isEmpty() ? "object" : n; } catch (Throwable e) { return c.getName().replaceAll(".*[.$]", ""); }
    }
}
