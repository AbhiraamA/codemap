// The recorder built into Java programs, as a class in the temporary copy.
// Writes one line of JSON per thing that happens, in the same format as every other recorder (see live/feed.py).
package codemaprec;

import java.io.FileOutputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.ArrayDeque;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.atomic.AtomicLong;
import java.util.regex.Pattern;

public final class JavaRecorder implements AutoCloseable {
    private static final int BURST = 25; // full detail for this many calls per route, every tenth of a second
    private static final String DIR = System.getenv("CODEMAP_LIVE");
    private static final Pattern SECRET = Pattern.compile("(?i)pass(word|wd|phrase)?$|passw|secret|token|api_?key|private_?key|credential|auth(orization)?$|cookie|session_?id");
    private static final Object LOCK = new Object();
    private static final Set<Integer> told = new HashSet<>();
    private static final Map<Long, Integer> used = new HashMap<>();
    private static final AtomicLong calls = new AtomicLong();
    private static final ThreadLocal<ArrayDeque<JavaRecorder>> stack = ThreadLocal.withInitial(ArrayDeque::new);
    private static final JavaRecorder OFF = new JavaRecorder(0, 0);
    private static OutputStream out;
    private static volatile long window;
    private static volatile double slow;

    private final int fn;
    private final long call;
    private JavaRecorder(int fn, long call) { this.fn = fn; this.call = call; }

    static {
        if (DIR != null) {
            try {
                long[] ids = processIds();
                long pid = ids[0];
                out = new FileOutputStream(DIR + "/" + pid + "-" + System.currentTimeMillis() + ".log", true);
                String name = System.getenv("CODEMAP_NAME");
                put("[\"hello\"," + pid + "," + ids[1] + ",\"Java\"," + quote(name == null ? "program" : name) + "]");
                Runtime.getRuntime().addShutdownHook(new Thread(() -> { synchronized (LOCK) { window = 0; tick(System.currentTimeMillis()); put("[\"bye\"]"); } }));
            } catch (Throwable e) { out = null; }
        }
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

    private static void put(String line) {
        try { synchronized (LOCK) { if (out != null) out.write((line + "\n").getBytes(StandardCharsets.UTF_8)); } } catch (Throwable ignored) { }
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
    private static void tick(long t) {
        if (t - window < 100) return;
        window = t;
        for (Map.Entry<Long, Integer> e : used.entrySet())
            if (e.getValue() > BURST) put("[\"count\"," + (int) (e.getKey() >> 32) + "," + (int) (long) e.getKey() + "," + (e.getValue() - BURST) + "]");
        used.clear();
        try { slow = Double.parseDouble(new String(Files.readAllBytes(Paths.get(DIR, "speed"))).trim()); } catch (Throwable e) { slow = 0; }
    }
    private static void pause() {
        for (double left = slow; left > 0; left -= 0.05) {
            try { Thread.sleep((long) (Math.min(left, 0.05) * 1000)); } catch (InterruptedException e) { Thread.currentThread().interrupt(); return; }
            synchronized (LOCK) { tick(System.currentTimeMillis()); }
            if (slow == 0) return;
        }
    }

    public static JavaRecorder in(int id, String file, int line, String name, String names, Object... args) {
        if (out == null) return OFF;
        ArrayDeque<JavaRecorder> s = stack.get();
        JavaRecorder top = s.peek();
        int by = top == null ? -1 : top.fn;
        boolean detail;
        synchronized (LOCK) {
            tick(System.currentTimeMillis());
            if (told.add(id)) put("[\"fn\"," + id + "," + quote(file) + "," + line + "," + quote(name) + "]");
            detail = used.merge(((long) by << 32) | (id & 0xffffffffL), 1, Integer::sum) <= BURST || slow > 0;
        }
        JavaRecorder me = new JavaRecorder(id, detail ? calls.incrementAndGet() : 0);
        s.push(me);
        if (detail) {
            Thread t = Thread.currentThread();
            put("[\"step\",\"calls\"," + me.call + "," + id + "," + (top == null || top.call == 0 ? "null" : top.call) + "," + by + "," + now() + ","
                + quote(t.getName().equals("main") ? "MainThread" : t.getName()) + "," + quote(describe(names, args)) + "]");
            pause();
        }
        return me;
    }
    @Override public void close() {
        if (this == OFF) return;
        ArrayDeque<JavaRecorder> s = stack.get();
        while (!s.isEmpty() && s.pop() != this) { }
        if (call > 0) { put("[\"step\",\"gives back\"," + call + "," + fn + ",null,-1," + now() + ",\"\",\"\"]"); pause(); }
    }
    private static String now() { java.time.Instant i = java.time.Instant.now(); return i.getEpochSecond() + String.format(".%06d", i.getNano() / 1000); }

    private static String describe(String names, Object[] args) {
        StringBuilder b = new StringBuilder();
        String[] n = names.split(",");
        for (int i = 0; i < args.length && i < 5; i++) {
            if (i > 0) b.append(", ");
            b.append(n[i]).append('=').append(SECRET.matcher(n[i]).find() ? "•••" : brief(args[i]));
        }
        return b.toString();
    }
    /** Never calls the program's own methods, so looking can't change anything. */
    private static String brief(Object v) {
        if (v == null) return "null";
        if (v instanceof String) { String s = (String) v; return quote(s.length() > 28 ? s.substring(0, 27) + "…" : s); }
        if (v instanceof Number && v.getClass().getName().startsWith("java.") || v instanceof Boolean || v instanceof Character) return v.toString();
        if (v instanceof Enum) return ((Enum<?>) v).name();
        if (v.getClass().isArray()) return v.getClass().getComponentType().getSimpleName() + "[" + java.lang.reflect.Array.getLength(v) + "]";
        if (v.getClass().getName().startsWith("java.util.") && v instanceof java.util.Collection) return v.getClass().getSimpleName() + " (" + ((java.util.Collection<?>) v).size() + " items)";
        if (v.getClass().getName().startsWith("java.util.") && v instanceof Map) return v.getClass().getSimpleName() + " (" + ((Map<?, ?>) v).size() + " items)";
        return v.getClass().getSimpleName();
    }
}
