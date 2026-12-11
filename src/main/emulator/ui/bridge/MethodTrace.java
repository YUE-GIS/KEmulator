package emulator.ui.bridge;

import org.objectweb.asm.ClassReader;
import org.objectweb.asm.ClassVisitor;
import org.objectweb.asm.ClassWriter;
import org.objectweb.asm.MethodVisitor;
import org.objectweb.asm.Opcodes;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;

/**
 * Optional method-call tracer for MIDlet classes.
 *
 * Enabled with -Dkem.bridge.trace=&lt;filter&gt;, where the filter is a comma
 * separated list of "Class" or "Class#method" (obfuscated names, as they appear
 * in the jar). Every matching method gets a call to hit() at its entry; hit()
 * appends to a ring buffer that the probe can read back with "@trace".
 *
 * Off by default and a pure pass-through when no filter is set, so the normal
 * path costs nothing.
 */
public final class MethodTrace {

    private static final int CAPACITY = 4096;

    private static final String FILTER = System.getProperty("kem.bridge.trace", "").trim();
    private static final boolean ENABLED = !FILTER.isEmpty();
    private static final String[] RULES = ENABLED ? FILTER.split(",") : new String[0];

    private static final ArrayDeque<String> LOG = new ArrayDeque<String>(CAPACITY);
    private static long dropped = 0;

    private MethodTrace() {
    }


    public static byte[] transform(String className, byte[] bytes) {
        if (!ENABLED || !matches(className))
            return bytes;
        try {
            final ClassReader reader = new ClassReader(bytes);
            final ClassWriter writer = new ClassWriter(reader, ClassWriter.COMPUTE_MAXS);
            reader.accept(new ClassVisitor(Opcodes.ASM4, writer) {
                @Override
                public MethodVisitor visitMethod(int access, final String name, String desc,
                                                 String signature, String[] exceptions) {
                    MethodVisitor mv = super.visitMethod(access, name, desc, signature, exceptions);
                    if (mv == null || (access & (Opcodes.ACC_ABSTRACT | Opcodes.ACC_NATIVE)) != 0)
                        return mv;
                    if (!matches(className, name))
                        return mv;
                    final String tag = className + "." + name;
                    final boolean isStatic = (access & Opcodes.ACC_STATIC) != 0;
                    return new MethodVisitor(Opcodes.ASM4, mv) {
                        @Override
                        public void visitCode() {
                            super.visitCode();
                            emitCall(super.mv, tag, desc, isStatic);
                        }
                    };
                }
            }, ClassReader.SKIP_DEBUG);
            return writer.toByteArray();
        } catch (Throwable t) {
            System.out.println("[bridge] trace patch failed for " + className + ": " + t);
            return bytes;
        }
    }

    /**
     * Emits the call at method entry.
     *
     * Only int-like parameters are loaded and only primitives cross the call:
     * the instrumented class runs on CLDC, where java.lang.StringBuilder does
     * not exist - building the text there made the JVM reject the class with
     * "Incompatible object argument". Formatting happens host-side instead.
     */
    private static void emitCall(MethodVisitor mv, String tag, String desc, boolean isStatic) {
        final int MAX_ARGS = 4;
        List<String> params = paramDescs(desc);
        int[] slots = new int[MAX_ARGS];
        int used = 0;
        int slot = isStatic ? 0 : 1;
        for (String p : params) {
            char c = p.charAt(0);
            boolean intLike = c == 'I' || c == 'Z' || c == 'S' || c == 'B' || c == 'C';
            if (intLike && used < MAX_ARGS)
                slots[used++] = slot;
            slot += (c == 'J' || c == 'D') ? 2 : 1;
        }

        mv.visitLdcInsn(tag);
        for (int i = 0; i < used; i++)
            mv.visitVarInsn(Opcodes.ILOAD, slots[i]);
        StringBuilder d = new StringBuilder("(Ljava/lang/String;");
        for (int i = 0; i < used; i++)
            d.append('I');
        d.append(")V");
        mv.visitMethodInsn(Opcodes.INVOKESTATIC, "emulator/ui/bridge/MethodTrace",
                "hit" + used, d.toString());
    }

    /** Splits a method descriptor into parameter type descriptors. */
    private static List<String> paramDescs(String desc) {
        List<String> out = new ArrayList<String>();
        int i = 1;
        while (i < desc.length() && desc.charAt(i) != ')') {
            int start = i;
            while (desc.charAt(i) == '[')
                i++;
            if (desc.charAt(i) == 'L')
                i = desc.indexOf(';', i) + 1;
            else
                i++;
            out.add(desc.substring(start, i));
        }
        return out;
    }

    private static boolean matches(String className) {
        for (String rule : RULES) {
            String r = rule.trim();
            int hash = r.indexOf('#');
            String cls = hash < 0 ? r : r.substring(0, hash);
            if (cls.isEmpty() || cls.equals(className))
                return true;
        }
        return false;
    }

    private static boolean matches(String className, String method) {
        for (String rule : RULES) {
            String r = rule.trim();
            int hash = r.indexOf('#');
            String cls = hash < 0 ? r : r.substring(0, hash);
            if (!cls.equals(className))
                continue;
            if (hash < 0)
                return true;
            if (r.substring(hash + 1).equals(method))
                return true;
        }
        return false;
    }

    /** Called from instrumented methods; must stay as cheap as possible. */
    public static void hit0(String tag) {
        record(tag);
    }

    public static void hit1(String tag, int a) {
        record(tag + "(" + a + ")");
    }

    public static void hit2(String tag, int a, int b) {
        record(tag + "(" + a + "," + b + ")");
    }

    public static void hit3(String tag, int a, int b, int c) {
        record(tag + "(" + a + "," + b + "," + c + ")");
    }

    public static void hit4(String tag, int a, int b, int c, int d) {
        record(tag + "(" + a + "," + b + "," + c + "," + d + ")");
    }

    private static void record(String line) {
        synchronized (LOG) {
            if (LOG.size() >= CAPACITY) {
                LOG.pollFirst();
                dropped++;
            }
            LOG.addLast(line);
        }
    }

    static String dump(int lines, boolean clear) {
        StringBuilder sb = new StringBuilder();
        synchronized (LOG) {
            int n = Math.min(lines, LOG.size());
            List<String> all = new ArrayList<String>(LOG);
            int from = all.size() - n;
            for (int i = from; i < all.size(); i++)
                sb.append(all.get(i)).append('\n');
            sb.append("-- ").append(all.size()).append(" in buffer, ")
              .append(dropped).append(" dropped --");
            if (clear)
                LOG.clear();
        }
        return sb.toString();
    }
}
