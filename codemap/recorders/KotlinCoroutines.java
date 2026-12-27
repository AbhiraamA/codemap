// Keeps track of which call each Kotlin coroutine is in, while it stops, waits and carries on in other threads.
// Kotlin itself says when a coroutine is made, stops and carries on, through three empty functions meant for debuggers.
// DebugProbesKt.java takes their place and passes on what they say to here.
package codemaprec;

import kotlin.coroutines.Continuation;
import kotlin.coroutines.CoroutineContext;
import kotlin.coroutines.jvm.internal.CoroutineStackFrame;

/** Sits at the very end of one coroutine, so it's told when the coroutine is done. Everything else goes straight on. */
public final class KotlinCoroutines implements Continuation<Object>, CoroutineStackFrame {
    private final Continuation<Object> to;
    /** {the call it's in, the call that made it, true once a thread has picked it up} */
    private final Object[] state;

    private KotlinCoroutines(Continuation<Object> to, Object call) { this.to = to; state = new Object[] {call, call, null}; }

    // What a thread is doing: {its call, the coroutine it's running}, and that is {state, the call the thread was in before, what it ran before, the next step up}
    @SuppressWarnings("unchecked") private static Object[] doing() { return ((ThreadLocal<Object[]>) JavaRecorder.shared()[0]).get(); }
    private static boolean on() { return JavaRecorder.shared()[8] != null; }

    @SuppressWarnings({"unchecked", "rawtypes"}) public static Continuation created(Continuation to) {
        try { return on() ? new KotlinCoroutines(to, doing()[0]) : to; } catch (Throwable e) { return to; }
    }

    private static KotlinCoroutines of(Object step) {
        while (step instanceof CoroutineStackFrame) {
            if (step instanceof KotlinCoroutines) return (KotlinCoroutines) step;
            step = ((CoroutineStackFrame) step).getCallerFrame();
        }
        return null;
    }

    public static void resumed(Continuation<?> step) {
        if (!on()) return;
        try {
            Object[] now = doing(), run = (Object[]) now[1];
            if (run != null && run[3] == step) { run[3] = ((CoroutineStackFrame) step).getCallerFrame(); return; }
            KotlinCoroutines c = of(step);
            if (c == null || run != null && run[0] == c.state) return;
            Object call;
            synchronized (c.state) { c.state[2] = true; call = c.state[0]; }
            now[1] = new Object[] {c.state, now[0], run, step instanceof CoroutineStackFrame ? ((CoroutineStackFrame) step).getCallerFrame() : null};
            now[0] = call;
        } catch (Throwable ignored) { }
    }

    public static void suspended(Continuation<?> step) {
        if (!on()) return;
        try {
            KotlinCoroutines c = of(step);
            if (c == null) return;
            Object[] now = doing(), run = (Object[]) now[1];
            if (run != null && run[0] == c.state) { now[0] = run[1]; now[1] = run[2]; } // another thread may be running it by now, so its state is left alone
            else { // it started right where it was made, without being picked up first
                synchronized (c.state) { if (c.state[2] == null) { c.state[2] = true; c.state[0] = now[0]; } }
                now[0] = c.state[1];
                if (run != null) ((Object[]) run[0])[0] = now[0];
            }
        } catch (Throwable ignored) { }
    }

    @Override public void resumeWith(Object result) {
        try {
            Object[] now = doing(), run = (Object[]) now[1];
            if (run != null && run[0] == state) { now[0] = run[1]; now[1] = run[2]; }
        } catch (Throwable ignored) { }
        to.resumeWith(result);
    }
    @Override public CoroutineContext getContext() { return to.getContext(); }
    @Override public CoroutineStackFrame getCallerFrame() { return to instanceof CoroutineStackFrame ? (CoroutineStackFrame) to : null; }
    @Override public StackTraceElement getStackTraceElement() { return null; }
    @Override public String toString() { return to.toString(); }
}
