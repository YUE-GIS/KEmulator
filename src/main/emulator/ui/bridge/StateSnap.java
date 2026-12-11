package emulator.ui.bridge;

import emulator.Emulator;

import java.lang.reflect.Field;
import java.lang.reflect.Modifier;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;

/**
 * Snapshot of every static field of every MIDlet class, and a diff against the
 * previous snapshot.
 *
 * The method tracer answers "what ran"; this answers "what changed". Doing one
 * action, then diffing, turns a guess about which flag the game touched into a
 * list of the fields that actually moved.
 *
 * Values are formatted one level deep at most: this is meant to be readable in
 * a diff, not a full dump.
 */
final class StateSnap {

    private static final int MAX_DIFF_LINES = 200;

    private static Map<String, String> last;
    private static String label = "";

    private StateSnap() {
    }

    static String take(String name) {
        Map<String, String> now = capture();
        last = now;
        label = name;
        return "snapshot '" + name + "': " + now.size() + " static fields";
    }

    static String diff(String only) {
        if (last == null)
            return "还没有快照，先执行 @snap";
        Map<String, String> now = capture();
        Set<String> keys = new TreeSet<String>();
        keys.addAll(last.keySet());
        keys.addAll(now.keySet());

        List<String> lines = new ArrayList<String>();
        int changed = 0;
        for (String k : keys) {
            if (only != null && !k.startsWith(only + "."))
                continue;
            String a = last.get(k);
            String b = now.get(k);
            if (Objects.equals(a, b))
                continue;
            changed++;
            if (lines.size() < MAX_DIFF_LINES)
                lines.add(k + ": " + (a == null ? "<none>" : a) + " -> " + (b == null ? "<none>" : b));
        }

        StringBuilder sb = new StringBuilder();
        sb.append("diff against '").append(label).append("': ")
          .append(changed).append(" changed");
        if (changed > MAX_DIFF_LINES)
            sb.append(" (showing first ").append(MAX_DIFF_LINES).append(')');
        if (changed == 0)
            return sb.toString();
        sb.append('\n');
        for (String l : lines)
            sb.append(l).append('\n');
        return sb.toString().trim();
    }

    static void clear() {
        last = null;
        label = "";
    }

    private static Map<String, String> capture() {
        Map<String, String> out = new TreeMap<String, String>();
        ClassLoader cl = Emulator.getCustomClassLoader();
        if (cl == null)
            cl = StateSnap.class.getClassLoader();

        List<String> names = new ArrayList<String>();
        if (Emulator.jarClasses != null) {
            for (Object o : Emulator.jarClasses)
                names.add(String.valueOf(o));
        }

        for (String name : names) {
            Class<?> c;
            try {
                // initialize=false: capturing state must not run static initialisers.
                c = Class.forName(name, false, cl);
            } catch (Throwable ignored) {
                continue;
            }
            for (Field f : allFields(c)) {
                if (!Modifier.isStatic(f.getModifiers()) || f.isSynthetic())
                    continue;
                f.setAccessible(true);
                String v;
                try {
                    v = compact(f.get(null));
                } catch (Throwable t) {
                    // a class that has not been initialised yet simply has no state
                    continue;
                }
                out.put(name + "." + f.getName() + ":" + RuntimeProbe.typeName(f.getType()), v);
            }
        }
        return out;
    }

    /**
     * Compact rendering for diffs.
     *
     * A full one-level dump of every object makes each line hundreds of
     * characters long (the audio player alone is ~1 KB), which buries the two
     * fields you actually care about. This keeps values short while still
     * changing whenever the content changes: containers report their size and
     * keys, big arrays report a cheap hash over a sample.
     */
    static String compact(Object v) {
        if (v == null)
            return "null";
        if (v instanceof String) {
            String str = (String) v;
            return '"' + (str.length() > 40 ? str.substring(0, 40) + "..." : str) + '"';
        }
        if (v instanceof Character)
            return "'" + v + "'";
        if (v instanceof Boolean || v instanceof Number)
            return String.valueOf(v);
        if (v.getClass().isArray()) {
            int n = java.lang.reflect.Array.getLength(v);
            StringBuilder sb = new StringBuilder();
            sb.append(RuntimeProbe.typeName(v.getClass())).append('[').append(n).append(']');
            if (n == 0)
                return sb.toString();
            if (n <= 12) {
                sb.append('{');
                for (int i = 0; i < n; i++) {
                    if (i > 0)
                        sb.append(',');
                    sb.append(compact(java.lang.reflect.Array.get(v, i)));
                }
                return sb.append('}').toString();
            }
            // Cheap content hash: enough to notice a change without printing 10k bytes.
            int h = 17;
            for (int i = 0; i < 16; i++)
                h = h * 31 + Objects.hashCode(java.lang.reflect.Array.get(v, i));
            for (int i = Math.max(16, n - 16); i < n; i++)
                h = h * 31 + Objects.hashCode(java.lang.reflect.Array.get(v, i));
            return sb.append('#').append(Integer.toHexString(h)).toString();
        }
        if (v instanceof Map) {
            Map<?, ?> m = (Map<?, ?>) v;
            StringBuilder sb = new StringBuilder("Map(").append(m.size()).append("){");
            int shown = 0;
            for (Map.Entry<?, ?> e : m.entrySet()) {
                if (shown == 6) {
                    sb.append(",...");
                    break;
                }
                if (shown > 0)
                    sb.append(',');
                sb.append(compact(e.getKey())).append('=').append(compact(e.getValue()));
                shown++;
            }
            return sb.append('}').toString();
        }
        if (v instanceof java.util.Collection) {
            java.util.Collection<?> c = (java.util.Collection<?>) v;
            StringBuilder sb = new StringBuilder("List(").append(c.size()).append("){");
            int shown = 0;
            for (Object o : c) {
                if (shown == 6) {
                    sb.append(",...");
                    break;
                }
                if (shown > 0)
                    sb.append(',');
                sb.append(compact(o));
                shown++;
            }
            return sb.append('}').toString();
        }
        return RuntimeProbe.typeName(v.getClass()) + "@"
                + Integer.toHexString(System.identityHashCode(v));
    }

    private static List<Field> allFields(Class<?> c) {
        List<Field> out = new ArrayList<Field>();
        for (Class<?> k = c; k != null && k != Object.class; k = k.getSuperclass()) {
            for (Field f : k.getDeclaredFields())
                out.add(f);
        }
        return out;
    }
}
