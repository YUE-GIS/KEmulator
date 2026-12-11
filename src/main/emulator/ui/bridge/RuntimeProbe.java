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
import java.util.NoSuchElementException;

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
        if (body.startsWith("diff")) {
            String only = body.substring("diff".length()).trim();
            return StateSnap.diff(only.isEmpty() ? null : only);
        }
        if (body.startsWith("snap")) {
            String name = body.substring("snap".length()).trim();
            return StateSnap.take(name.isEmpty() ? "snap" : name);
        }
        if (!body.startsWith("trace"))
            throw new IllegalArgumentException("unknown @" + body + " (@trace, @snap, @diff)");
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
        java.util.List<Field> cand = fields(c, baseName(parts[0]));
        if (cand.isEmpty())
            throw new NoSuchFieldException(c.getName() + "." + parts[0]);
        IdentityHashMap<Object, Object> seen = new IdentityHashMap<Object, Object>();

        if (parts.length == 1 && cand.size() == 1) {
            Object v = applyIndex(cand.get(0).get(null), indexKey(parts[0]));
            return format(v, depth, seen);
        }
        if (parts.length == 1 && indexKey(parts[0]) == null) {
            // Obfuscated classes reuse one name for several types ("int d" next
            // to "int[] d"); reflection by name alone picks an arbitrary one, so
            // report every field that carries the name.
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < cand.size(); i++) {
                Field f = cand.get(i);
                if (i > 0)
                    sb.append('\n');
                sb.append("  ").append(Modifier.isStatic(f.getModifiers()) ? "static " : "")
                  .append(typeName(f.getType())).append(' ').append(f.getName()).append(" = ")
                  .append(format(f.get(null), depth, seen));
            }
            return sb.toString();
        }

        for (Field f : cand) {
            Object v;
            try {
                v = applyIndex(f.get(null), indexKey(parts[0]));
            } catch (RuntimeException e) {
                continue;
            }
            if (v == null)
                continue;
            try {
                for (int i = 1; i < parts.length; i++)
                    v = childOf(v, parts[i]);
                return format(v, depth, seen);
            } catch (NoSuchFieldException ignored) {
                // this same-named field is not the branch the path goes through
            }
        }
        throw new NoSuchFieldException(c.getName() + "." + parts[0] + " (no branch resolves)");
    }

    /** "a" / "a[3]" / "a[key]" -> "a" */
    private static String baseName(String token) {
        int b = token.indexOf('[');
        return b < 0 ? token : token.substring(0, b);
    }

    /** "a[3]" -> "3"; "a" -> null */
    private static String indexKey(String token) {
        int b = token.indexOf('[');
        int e = token.lastIndexOf(']');
        return (b < 0 || e < b) ? null : token.substring(b + 1, e);
    }

    /** Applies a trailing [index] to whatever the field returned. */
    private static Object applyIndex(Object v, String key) throws Exception {
        if (key == null)
            return v;
        if (v == null)
            throw new NullPointerException("indexing a null value");
        key = key.trim();
        if (v.getClass().isArray()) {
            int i = Integer.parseInt(key);
            int n = Array.getLength(v);
            if (i < 0)
                i += n;
            if (i < 0 || i >= n)
                throw new IndexOutOfBoundsException("index " + key + " of " + n);
            return Array.get(v, i);
        }
        if (v instanceof java.util.List) {
            java.util.List<?> list = (java.util.List<?>) v;
            int i = Integer.parseInt(key);
            if (i < 0)
                i += list.size();
            return list.get(i);
        }
        if (v instanceof java.util.Map) {
            java.util.Map<?, ?> m = (java.util.Map<?, ?>) v;
            Object k = mapKey(m, key);
            if (!m.containsKey(k))
                throw new NoSuchElementException("no key " + key);
            return m.get(k);
        }
        throw new IllegalArgumentException("cannot index " + typeName(v.getClass())
                + " (arrays, List and Map only)");
    }

    /** Hashtables here are keyed by Integer ids or Strings; try both. */
    private static Object mapKey(java.util.Map<?, ?> m, String key) {
        for (Object k : m.keySet()) {
            if (k instanceof Integer)
                return Integer.valueOf(key);
            if (k instanceof String)
                return key;
        }
        try {
            return Integer.valueOf(key);
        } catch (NumberFormatException e) {
            return key;
        }
    }

    /** Reads one "field" or "field[idx]" step off an object. */
    private static Object childOf(Object cur, String token) throws Exception {
        if (cur == null)
            throw new NullPointerException("null on the way at ." + token);
        java.util.List<Field> cand = fields(cur.getClass(), baseName(token));
        if (cand.isEmpty())
            throw new NoSuchFieldException(cur.getClass().getName() + "." + baseName(token));
        return applyIndex(cand.get(0).get(cur), indexKey(token));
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

    /** Writes a field or an element inside one, coercing the text to its type. */
    private static String writePath(Class<?> c, String path, String text, int depth) throws Exception {
        String[] parts = path.split("\\.");
        String last = parts[parts.length - 1];
        String key = indexKey(last);

        Object container = null;
        Class<?> owner = c;
        if (parts.length > 1) {
            java.util.List<Field> roots = fields(c, baseName(parts[0]));
            if (roots.isEmpty())
                throw new NoSuchFieldException(c.getName() + "." + parts[0]);
            Object v = null;
            for (Field f : roots) {
                v = f.get(null);
                if (v != null)
                    break;
            }
            if (v == null)
                throw new NullPointerException(parts[0] + " is null");
            container = applyIndex(v, indexKey(parts[0]));
            for (int i = 1; i < parts.length - 1; i++)
                container = childOf(container, parts[i]);
            owner = container.getClass();
        }

        if (key != null) {
            if (container != null)
                return setIndexed(childValue(container, baseName(last)), key.trim(),
                        text, depth, baseName(last));
            // Same-name fields again: try each until one is actually indexable
            // (p#a[3] must land on int[] a, not on the p instance also named a).
            java.util.List<Field> cand = fields(owner, baseName(last));
            if (cand.isEmpty())
                throw new NoSuchFieldException(owner.getName() + "." + baseName(last));
            IllegalArgumentException lastError = null;
            for (Field f : cand) {
                try {
                    return setIndexed(f.get(null), key.trim(), text, depth, baseName(last));
                } catch (IllegalArgumentException e) {
                    lastError = e;
                }
            }
            throw lastError != null ? lastError
                    : new IllegalArgumentException("cannot index " + baseName(last));
        }
        return setField(owner, container, baseName(last), text, depth);
    }

    private static Object staticValue(Class<?> owner, String name) throws Exception {
        java.util.List<Field> cand = fields(owner, name);
        if (cand.isEmpty())
            throw new NoSuchFieldException(owner.getName() + "." + name);
        return cand.get(0).get(null);
    }

    private static Object childValue(Object holder, String name) throws Exception {
        java.util.List<Field> cand = fields(holder.getClass(), name);
        if (cand.isEmpty())
            throw new NoSuchFieldException(holder.getClass().getName() + "." + name);
        return cand.get(0).get(holder);
    }

    private static String setField(Class<?> owner, Object holder, String name, String text, int depth)
            throws Exception {
        java.util.List<Field> cand = fields(owner, name);
        if (cand.isEmpty())
            throw new NoSuchFieldException(owner.getName() + "." + name);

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
            throw new IllegalArgumentException("no field named " + name
                    + " accepts \"" + text + "\"");
        Object value = coerce(text.trim(), target.getType());
        target.set(holder, value);
        IdentityHashMap<Object, Object> seen = new IdentityHashMap<Object, Object>();
        return typeName(target.getType()) + " " + name + ": "
                + format(old, depth, seen) + " -> " + format(value, depth, seen);
    }

    private static String setIndexed(Object target, String key, String text, int depth, String fieldName)
            throws Exception {
        if (target == null)
            throw new NullPointerException(fieldName + " is null");
        IdentityHashMap<Object, Object> seen = new IdentityHashMap<Object, Object>();
        if (target.getClass().isArray()) {
            Class<?> comp = target.getClass().getComponentType();
            int i = Integer.parseInt(key);
            int n = Array.getLength(target);
            if (i < 0)
                i += n;
            if (i < 0 || i >= n)
                throw new IndexOutOfBoundsException("index " + key + " of " + n);
            Object old = Array.get(target, i);
            Object value = coerce(text.trim(), comp);
            Array.set(target, i, value);
            return typeName(comp) + " " + fieldName + "[" + key + "]: "
                    + format(old, depth, seen) + " -> " + format(value, depth, seen);
        }
        if (target instanceof java.util.List) {
            java.util.List list = (java.util.List) target;
            int i = Integer.parseInt(key);
            if (i < 0)
                i += list.size();
            Object old = list.get(i);
            Object value = coerceLike(old, text);
            list.set(i, value);
            return fieldName + "[" + key + "]: " + format(old, depth, seen)
                    + " -> " + format(value, depth, seen);
        }
        if (target instanceof java.util.Map) {
            java.util.Map map = (java.util.Map) target;
            Object k = mapKey(map, key);
            Object old = map.get(k);
            Object value = coerceLike(old, text);
            map.put(k, value);
            return fieldName + "[" + key + "]: " + format(old, depth, seen)
                    + " -> " + format(value, depth, seen);
        }
        throw new IllegalArgumentException("cannot index " + typeName(target.getClass()));
    }

    /** List/Map elements have no declared type: follow the old value if it exists. */
    private static Object coerceLike(Object old, String text) {
        if (old != null) {
            try {
                return coerce(text.trim(), old.getClass());
            } catch (RuntimeException ignored) {
            }
        }
        try {
            return Integer.valueOf(text.trim());
        } catch (NumberFormatException e) {
            return text;
        }
    }

    /** Declared fields and method signatures - the discovery view. */
    private static String listMembers(Class<?> c) {
        StringBuilder sb = new StringBuilder();
        sb.append("class ").append(c.getName());
        if (c.getSuperclass() != null && c.getSuperclass() != Object.class)
            sb.append(" extends ").append(typeName(c.getSuperclass()));
        sb.append('\n').append("  -- fields --\n");
        for (Field f : declared(c)) {
            if (f.isSynthetic())
                continue;
            sb.append("  ");
            if (Modifier.isStatic(f.getModifiers()))
                sb.append("static ");
            if (Modifier.isFinal(f.getModifiers()))
                sb.append("final ");
            sb.append(typeName(f.getType())).append(' ').append(f.getName()).append('\n');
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
            sb.append(typeName(m.getReturnType())).append(' ').append(m.getName()).append('(');
            Class<?>[] ps = m.getParameterTypes();
            for (int i = 0; i < ps.length; i++) {
                if (i > 0)
                    sb.append(", ");
                sb.append(typeName(ps[i]));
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
        sb.append(typeName(c)).append("\n");
        for (Field f : c.getDeclaredFields()) {
            if (!Modifier.isStatic(f.getModifiers()))
                continue;
            if (f.isSynthetic())
                continue;
            f.setAccessible(true);
            sb.append("  ").append(Modifier.isFinal(f.getModifiers()) ? "final " : "")
              .append(typeName(f.getType())).append(' ').append(f.getName()).append(" = ");
            try {
                sb.append(format(f.get(null), depth, new IdentityHashMap<Object, Object>()));
            } catch (IllegalAccessException e) {
                sb.append("<inaccessible>");
            }
            sb.append('\n');
        }
        return sb.toString().trim();
    }

    static String format(Object v, int depth, IdentityHashMap<Object, Object> seen) {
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
            StringBuilder sb = new StringBuilder(typeName(t)).append('[').append(n).append(']');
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
            return "class " + typeName((Class<?>) v);

        String head = typeName(t) + "@" + Integer.toHexString(System.identityHashCode(v));
        if (depth <= 0)
            return head;
        if (seen.containsKey(v))
            return head + "<cycle>";
        seen.put(v, v);

        StringBuilder sb = new StringBuilder(typeName(t)).append('{');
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

    static String typeName(Class<?> c) {
        if (c.isArray())
            return typeName(c.getComponentType()) + "[]";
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
