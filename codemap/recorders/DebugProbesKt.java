// Takes the place of three empty functions in Kotlin's own library, which it calls when a coroutine is made, carries on, or stops.
// It has to have exactly these three, because other tools may swap this class for one of theirs while the program runs.
package kotlin.coroutines.jvm.internal;

import codemaprec.KotlinCoroutines;
import kotlin.coroutines.Continuation;

public final class DebugProbesKt {
    @SuppressWarnings({"unchecked", "rawtypes"}) public static final <T> Continuation<T> probeCoroutineCreated(Continuation<? super T> completion) { return KotlinCoroutines.created(completion); }
    public static final void probeCoroutineResumed(Continuation<?> frame) { KotlinCoroutines.resumed(frame); }
    public static final void probeCoroutineSuspended(Continuation<?> frame) { KotlinCoroutines.suspended(frame); }
}
