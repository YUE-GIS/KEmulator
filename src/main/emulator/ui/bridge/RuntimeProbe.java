/*
Copyright (c) 2025 Fyodor Ryzhov
*/
package emulator.ui.bridge;

import emulator.Emulator;

import java.lang.reflect.Array;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.util.IdentityHashMap;

/**
 * Reads and writes live MIDlet state over the bridge so that decompiled classes
 * can be checked against what the game really holds in memory.
 *
 * Syntax (everything after "Q "):
 *   p#a            static field a of class p
 *   p#a.i.c        walk instance fields from a static root
 *   p#a:2          dump object fields two levels deep
 *   p#a=7          write a field (coerced to its type); same for p#a.i=7
 *   p#i()          static method, no args
 *   p#a(3,1)       static method with args (coerced to the parameter types)
 *   #p             all declared static fields of class p
 *   ?p             declared fields and method signatures of class p
 *   p#d;p#e;p#f    batch: ';' separated, one error does not stop the rest
 *
 * Class names are resolved through KEmulator's MIDlet class loader, since the
 * game's classes are not visible to the system loader.
 */
final class RuntimeProbe {

    private static final int MAX_ELEMS = 24;

    private RuntimeProbe() {
    }

    static String eval(String spec) throws Exception {
        spec = spec.trim();
        if (spec.isEmpty())
            throw new IllegalArgumentException("empty probe");

        if (spec.indexOf(';') >= 0) {
            StringBuilder sb = new StringBuilder();
            for (String one : spec.split(";")) {
                String expr = one.trim();
                if (expr.isEmpty())
                    continue;
                if (sb.length() > 0)
                    sb.append('\n');
                sb.append('[').append(expr).append("] ");
                try {
                    sb.append(evalOne(expr));
                } catch (Throwable t) {
                    sb.append("ERR ").append(describe(t));
                }
            }
            return sb.toString();
        }
        return evalOne(spec);
    }

    /** One-line description of a throwable, unwrapping reflection wrappers. */
    static String describe(Throwable t) {
        Throwable c = t;
        while ((c instanceof java.lang.reflect.InvocationTargetException
                || c instanceof java.lang.ExceptionInInitializerError)
                && c.getCause() != null)
            c = c.getCause();
        String m = c.getMessage();
        return c.getClass().getName() + (m == null ? "" : ": " + m);
    }

    private static String evalOne(String spec) throws Exception {
        spec = spec.trim();

        // Trailing ":N" (one digit) is the dump depth.
        int depth = 0;
        if (spec.length() >= 2 && spec.charAt(spec.length() - 2) == ':') {
            char d = spec.charAt(spec.length() - 1);
            if (d >= '0' && d <= '9') {
                depth = d - '0';
                spec = spec.substring(0, spec.length() - 2);
            }
        }

        ClassLoader cl = Emulator.getCustomClassLoader();
        if (cl == null)
            cl = RuntimeProbe.class.getClassLoader();

        if (spec.charAt(0) == '@')
            return atCommand(spec);
        if (spec.charAt(0) == '#')
            return dumpStatics(load(spec.substring(1), cl), depth);
        if (spec.charAt(0) == '?')
            return listMembers(load(spec.substring(1), cl));

        int hash = spec.indexOf('#');
        if (hash <= 0)
            throw new IllegalArgumentException("expected Class#member or #Class");
        Class<?> c = load(spec.substring(0, hash), cl);
        String member = spec.substring(hash + 1);
        int p = member.indexOf('(');
        if (p >= 0) {
            // Class#obj.method(a) calls an instance method; Class#method(a) is static.
            int dot = member.lastIndexOf('.', p);
            if (dot > 0) {
                String path = member.substring(0, dot);
                String name = member.substring(dot + 1, p).trim();
                String[] raw = args(member, p);
                Exception last = null;
                for (Object target : resolveAll(c, path)) {
                    if (target == null)
                        continue;
                    try {
                        return invoke(target.getClass(), target, name, raw, depth);
                    } catch (NoSuchMethodException e) {
                        // same-named root of another type: not the branch we want
                        last = e;
                    }
                }
                if (last != null)
                    throw last;
                throw new NoSuchMethodException(path + " is null");
            }
            return invoke(c, null, member.substring(0, p).trim(), args(member, p), depth);
        }
        int eq = member.indexOf('=');
        if (eq > 0)
            return writePath(c, member.substring(0, eq).trim(), member.substring(eq + 1), depth);
        return readPath(c, member, depth);
    }

    /** "@trace", "@trace 200", "@trace clear" - read or reset the method trace. */
    private static String atCommand(String spec) {
        String body = spec.substring(1).trim();
        if (!body.startsWith("trace"))
            throw new IllegalArgumentException("unknown @" + body + " (only @trace exists)");
        String arg = body.substring("trace".length()).trim();
        if (arg.equals("clear")) {
            MethodTrace.dump(0, true);
            return "trace cleared";
        }
        int n = arg.isEmpty() ? 100 : Integer.parseInt(arg);
        return MethodTrace.dump(n, false);
    }

    private static Class<?> load(String name, ClassLoader cl) throws ClassNotFoundException {
        return Class.forName(name, true, cl);
    }

    private static String[] args(String member, int openParen) {
        int close = member.lastIndexOf(')');
        String inner = close > openParen ? member.substring(openParen + 1, close).trim() : "";
        if (inner.isEmpty())
            return new String[0];
        String[] raw = inner.split(",", -1);
        for (int i = 0; i < raw.length; i++)
            raw[i] = raw[i].trim();
        return raw;
    }

    /**
     * Calls a method on c (target == null) or on an instance. Static and
     * instance calls share this so argument matching behaves the same.
     */
    private static String invoke(Class<?> c, Object target, String name, String[] raw, int depth)
            throws Exception {
        Method found = null;
        Object[] argv = null;
        for (Method m : allMethods(c)) {
            if (!m.getName().equals(name) || m.getParameterTypes().length != raw.length)
                continue;
            Object[] a = coerceAll(m.getParameterTypes(), raw);
            if (a == null)
                continue;
            found = m;
            argv = a;
            break;
        }
        if (found == null)
            throw new NoSuchMethodException(c.getName() + (target == null ? "." : "#") + name
                    + "/" + raw.length);
        found.setAccessible(true);
        Object v = found.invoke(target, argv);
        return format(v, depth, new IdentityHashMap<Object, Object>());
    }

    /**
     * Every object the path can reach, one per same-named root field.
     *
     * Obfuscated classes reuse names ("int c" next to "Hashtable c"), so the
     * caller picks whichever candidate actually has the method being called.
     */
    private static java.util.List<Object> resolveAll(Class<?> c, String path) throws Exception {
        java.util.List<Object> out = new java.util.ArrayList<Object>();
        String[] parts = path.split("\\.");
        java.util.List<Field> roots = fields(c, parts[0]);
        if (roots.isEmpty())
            throw new NoSuchFieldException(c.getName() + "." + parts[0]);
        for (Field root : roots) {
            Object cur = root.get(null);
            boolean ok = true;
            for (int i = 1; i < parts.length && ok; i++) {
                if (cur == null) {
                    ok = false;
                    break;
                }
                java.util.List<Field> next = fields(cur.getClass(), parts[i]);
                if (next.isEmpty()) {
                    ok = false;
                    break;
                }
                cur = next.get(0).get(cur);
            }
            if (ok && cur != null)
                out.add(cur);
        }
        return out;
    }

    private static String readPath(Class<?> c, String path, int depth) throws Exception {
        String[] parts = path.split("\\.");
        java.util.List<Field> cand = fields(c, parts[0]);
        if (cand.isEmpty())
            throw new NoSuchFieldException(c.getName() + "." + parts[0]);
        IdentityHashMap<Object, Object> seen = new IdentityHashMap<Object, Object>();

        if (parts.length == 1) {
            if (cand.size() == 1)
                return format(cand.get(0).get(null), depth, seen);
            // Obfuscated classes reuse one name for several types ("int d" next
            // to "int[] d"); reflection by name alone picks an arbitrary one, so
            // report every field that carries the name.
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < cand.size(); i++) {
                Field f = cand.get(i);
                if (i > 0)
                    sb.append('\n');
                sb.append("  ").append(Modifier.isStatic(f.getModifiers()) ? "static " : "")
                  .append(name(f.getType())).append(' ').append(f.getName()).append(" = ")
                  .append(format(f.get(null), depth, seen));
            }
            return sb.toString();
        }

        for (Field f : cand) {
            Object v = f.get(null);
            if (v == null)
                continue;
            try {
                return walk(v, parts, 1, depth, seen);
            } catch (NoSuchFieldException ignored) {
                // this same-named field is not the branch the path goes through
            }
        }
        throw new NoSuchFieldException(c.getName() + "." + parts[0] + " (no branch has ."
                + parts[1] + ")");
    }

    private static String walk(Object cur, String[] parts, int from, int depth,
                               IdentityHashMap<Object, Object> seen) throws Exception {
        for (int i = from; i < parts.length; i++) {
            if (cur == null)
                throw new NullPointerException("null on the way at ." + parts[i - 1]);
            java.util.List<Field> cand = fields(cur.getClass(), parts[i]);
            if (cand.isEmpty())
                throw new NoSuchFieldException(cur.getClass().getName() + "." + parts[i]);
            cur = cand.get(0).get(cur);
        }
        return format(cur, depth, seen);
    }

    /** All declared fields with this name, walking up the hierarchy. */
    private static java.util.List<Field> fields(Class<?> c, String name) {
        java.util.List<Field> out = new java.util.ArrayList<Field>();
        for (Field f : declared(c)) {
            if (f.getName().equals(name) && !f.isSynthetic())
                out.add(f);
        }
        for (Field f : out)
            f.setAccessible(true);
        return out;
    }

    private static java.util.List<Field> declared(Class<?> c) {
        java.util.List<Field> out = new java.util.ArrayList<Field>();
        for (Class<?> k = c; k != null && k != Object.class; k = k.getSuperclass()) {
            for (Field f : k.getDeclaredFields())
                out.add(f);
        }
        return out;
    }

    /** Writes a field, coercing the text to the field's own type. */
    private static String writePath(Class<?> c, String path, String text, int depth) throws Exception {
        String[] parts = path.split("\\.");
        Object holder = null;
        Class<?> owner = c;
        for (int i = 0; i < parts.length - 1; i++) {
            java.util.List<Field> cand = fields(owner, parts[i]);
            if (cand.isEmpty())
                throw new NoSuchFieldException(owner.getName() + "." + parts[i]);
            holder = cand.get(0).get(holder);
            if (holder == null)
                throw new NullPointerException("null on the way at ." + parts[i]);
            owner = holder.getClass();
        }
        String leaf = parts[parts.length - 1];
        java.util.List<Field> cand = fields(owner, leaf);
        if (cand.isEmpty())
            throw new NoSuchFieldException(owner.getName() + "." + leaf);

        // Same-name fields again: pick the one whose type actually accepts the text.
        Field target = null;
        Object old = null;
        for (Field f : cand) {
            try {
                coerce(text.trim(), f.getType());
            } catch (RuntimeException notThisOne) {
                continue;
            }
            target = f;
            old = f.get(holder);
            break;
        }
        if (target == null)
            throw new IllegalArgumentException("no field named " + leaf
                    + " accepts \"" + text + "\"");
        Object value = coerce(text.trim(), target.getType());
        target.set(holder, value);
        IdentityHashMap<Object, Object> seen = new IdentityHashMap<Object, Object>();
        return name(target.getType()) + " " + leaf + ": "
                + format(old, depth, seen) + " -> " + format(value, depth, seen);
    }

    /** Declared fields and method signatures - the discovery view. */
    private static String listMembers(Class<?> c) {
        StringBuilder sb = new StringBuilder();
        sb.append("class ").append(c.getName());
        if (c.getSuperclass() != null && c.getSuperclass() != Object.class)
            sb.append(" extends ").append(name(c.getSuperclass()));
        sb.append('\n').append("  -- fields --\n");
        for (Field f : declared(c)) {
            if (f.isSynthetic())
                continue;
            sb.append("  ");
            if (Modifier.isStatic(f.getModifiers()))
                sb.append("static ");
            if (Modifier.isFinal(f.getModifiers()))
                sb.append("final ");
            sb.append(name(f.getType())).append(' ').append(f.getName()).append('\n');
        }
        sb.append("  -- methods --\n");
        for (Method m : allMethods(c)) {
            if (m.isSynthetic() || m.isBridge())
                continue;
            sb.append("  ");
            if (Modifier.isStatic(m.getModifiers()))
                sb.append("static ");
            if (Modifier.isPublic(m.getModifiers()))
                sb.append("public ");
            sb.append(name(m.getReturnType())).append(' ').append(m.getName()).append('(');
            Class<?>[] ps = m.getParameterTypes();
            for (int i = 0; i < ps.length; i++) {
                if (i > 0)
                    sb.append(", ");
                sb.append(name(ps[i]));
            }
            sb.append(")\n");
        }
        return sb.toString().trim();
    }

    private static Method[] allMethods(Class<?> c) {
        java.util.ArrayList<Method> out = new java.util.ArrayList<Method>();
        for (Class<?> k = c; k != null && k != Object.class; k = k.getSuperclass()) {
            for (Method m : k.getDeclaredMethods())
                out.add(m);
        }
        return out.toArray(new Method[0]);
    }

    private static Object[] coerceAll(Class<?>[] types, String[] raw) {
        Object[] out = new Object[types.length];
        for (int i = 0; i < types.length; i++) {
            try {
                out[i] = coerce(raw[i], types[i]);
            } catch (RuntimeException e) {
                return null;
            }
        }
        return out;
    }

    private static Object coerce(String s, Class<?> t) {
        if (t == String.class)
            return s;
        if (t == int.class || t == Integer.class)
            return Integer.valueOf(s);
        if (t == long.class || t == Long.class)
            return Long.valueOf(s);
        if (t == short.class || t == Short.class)
            return Short.valueOf(s);
        if (t == byte.class || t == Byte.class)
            return Byte.valueOf(s);
        if (t == boolean.class || t == Boolean.class)
            return Boolean.valueOf(s);
        if (t == double.class || t == Double.class)
            return Double.valueOf(s);
        if (t == float.class || t == Float.class)
            return Float.valueOf(s);
        if (t == char.class || t == Character.class) {
            if (s.length() != 1)
                throw new IllegalArgumentException("char needs one character");
            return Character.valueOf(s.charAt(0));
        }
        throw new IllegalArgumentException("unsupported param " + t.getName());
    }

    private static String dumpStatics(Class<?> c, int depth) {
        StringBuilder sb = new StringBuilder();
        sb.append(name(c)).append("\n");
        for (Field f : c.getDeclaredFields()) {
            if (!Modifier.isStatic(f.getModifiers()))
                continue;
            if (f.isSynthetic())
                continue;
            f.setAccessible(true);
            sb.append("  ").append(Modifier.isFinal(f.getModifiers()) ? "final " : "")
              .append(name(f.getType())).append(' ').append(f.getName()).append(" = ");
            try {
                sb.append(format(f.get(null), depth, new IdentityHashMap<Object, Object>()));
            } catch (IllegalAccessException e) {
                sb.append("<inaccessible>");
            }
            sb.append('\n');
        }
        return sb.toString().trim();
    }

    private static String format(Object v, int depth, IdentityHashMap<Object, Object> seen) {
        if (v == null)
            return "null";
        Class<?> t = v.getClass();
        if (v instanceof String)
            return quote((String) v);
        if (v instanceof Character)
            return "'" + v + "'";
        if (v instanceof Boolean || v instanceof Number)
            return String.valueOf(v);
        if (t.isArray()) {
            int n = Array.getLength(v);
            StringBuilder sb = new StringBuilder(name(t)).append('[').append(n).append(']');
            if (n == 0 || n > MAX_ELEMS)
                return sb.toString();
            sb.append('{');
            for (int i = 0; i < n; i++) {
                if (i > 0)
                    sb.append(", ");
                sb.append(format(Array.get(v, i), depth - 1, seen));
            }
            return sb.append('}').toString();
        }
        if (v instanceof Class)
            return "class " + name((Class<?>) v);

        String head = name(t) + "@" + Integer.toHexString(System.identityHashCode(v));
        if (depth <= 0)
            return head;
        if (seen.containsKey(v))
            return head + "<cycle>";
        seen.put(v, v);

        StringBuilder sb = new StringBuilder(name(t)).append('{');
        boolean first = true;
        for (Class<?> k = t; k != null && k != Object.class; k = k.getSuperclass()) {
            for (Field f : k.getDeclaredFields()) {
                if (Modifier.isStatic(f.getModifiers()) || f.isSynthetic())
                    continue;
                f.setAccessible(true);
                if (!first)
                    sb.append(", ");
                first = false;
                sb.append(f.getName()).append('=');
                try {
                    sb.append(format(f.get(v), depth - 1, seen));
                } catch (IllegalAccessException e) {
                    sb.append("<inaccessible>");
                }
            }
        }
        return sb.append('}').toString();
    }

    private static String name(Class<?> c) {
        if (c.isArray())
            return name(c.getComponentType()) + "[]";
        String n = c.getName();
        int dot = n.lastIndexOf('.');
        return dot < 0 ? n : n.substring(dot + 1);
    }

    private static String quote(String s) {
        StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"': sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default: sb.append(c);
            }
        }
        return sb.append('"').toString();
    }
}
