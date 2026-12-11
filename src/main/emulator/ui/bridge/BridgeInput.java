/*
Copyright (c) 2025 Fyodor Ryzhov
*/
package emulator.ui.bridge;

import emulator.AppSettings;
import emulator.Emulator;
import emulator.ui.TargetedCommand;

import java.io.IOException;

class BridgeInput implements Runnable {

	private final BridgeFrontend bridge;

	BridgeInput(BridgeFrontend bridge) {
		this.bridge = bridge;
	}

	@Override
	public void run() {
		while (true) {
			String line = null;
			try {
				line = bridge.inputpipe.readLine();
			} catch (IOException e) {
				System.exit(29);
			}

			if (line == null) {
				// client disconnected
				bridge.worker.interrupt();
				return;
			}

			try {
				// "Q " is handled before the space split because a probe spec may
				// itself contain spaces (method arguments).
				if (line.length() > 2 && line.charAt(0) == 'Q' && line.charAt(1) == ' ') {
					probe(line.substring(2));
					continue;
				}
				String[] data = line.split(" ");
				handleEvent(data);
			} catch (RuntimeException e) {
				e.printStackTrace();
			}
		}
	}

	/**
	 * Runtime probe: evaluates a reflection spec against the live MIDlet and
	 * writes "&lt;reqId&gt;\n&lt;result&gt;" into the bridge directory.
	 *
	 * A file instead of a state packet on purpose: the state channel is torn
	 * down early in boot by this build, and a write into the dead pipe would
	 * take the whole emulator down with it. Polling a file is also trivial to
	 * debug from the client side.
	 */
	private void probe(String payload) {
		int sp = payload.indexOf(' ');
		String id = sp < 0 ? "0" : payload.substring(0, sp);
		String spec = sp < 0 ? payload : payload.substring(sp + 1);
		String res;
		try {
			res = "OK " + RuntimeProbe.eval(spec);
		} catch (Throwable t) {
			res = "ERR " + t.getClass().getSimpleName() + ": " + t.getMessage();
		}
		try {
			java.nio.file.Path dir = java.nio.file.Paths.get(
					System.getProperty("kem.bridge.dir", "."));
			java.nio.file.Files.createDirectories(dir);
			java.nio.file.Path tmp = dir.resolve("probe.tmp");
			java.nio.file.Files.write(tmp, (id + "\n" + res).getBytes(java.nio.charset.StandardCharsets.UTF_8));
			java.nio.file.Files.move(tmp, dir.resolve("probe.out"),
					java.nio.file.StandardCopyOption.REPLACE_EXISTING);
		} catch (Throwable t) {
			System.out.println("[bridge] probe reply failed: " + t);
		}
	}

	private void handleEvent(String[] data) {
		switch (data[0]) {
			case "K": {
				int code = Integer.parseInt(data[2]);
				switch (data[1]) {
					case "D":
						Emulator.getEventQueue().keyPress(code);
						break;
					case "R":
						Emulator.getEventQueue().keyRepeat(code);
						break;
					case "U":
						Emulator.getEventQueue().keyRelease(code);
						break;
					default:
						throw new IllegalArgumentException();
				}
				break;
			}
			case "T": {
				int n = Integer.parseInt(data[1]);
				int x = Integer.parseInt(data[3]);
				int y = Integer.parseInt(data[4]);
				switch (data[2]) {
					case "D":
						Emulator.getEventQueue().mouseDown(x, y, n);
						break;
					case "M":
						Emulator.getEventQueue().mouseDrag(x, y, n);
						break;
					case "U":
						Emulator.getEventQueue().mouseUp(x, y, n);
						break;
					default:
						throw new IllegalArgumentException();
				}
				break;
			}
			case "C": {
				int x = Integer.parseInt(data[1]);
				TargetedCommand c = bridge.commandsCache.get(x);
				if (c == null)
					throw new IllegalArgumentException();
				c.invoke();
				break;
			}
			case "P": {
				int x = Integer.parseInt(data[1]);
				boolean a = parseBool(data[2]);
				l1:
				{
					for (PermissionWaitData pwd : bridge.permissions) {
						if (pwd.requestId == x) {
							bridge.permissions.remove(pwd);
							pwd.resolve(a);
							break l1;
						}
					}
					throw new IllegalArgumentException();
				}
				break;
			}
			case "I": {
				throw new RuntimeException("Not implemented");
			}
			case "E": {
				throw new RuntimeException("Not implemented");
			}
			case "X": {
				AppSettings.xrayView = parseBool(data[1]);
				break;
			}
			case "G": {
				// Debug warp: jump straight to a scene without going through the
				// game's save system. Format: "G <scene> [x] [y] [z]".
				// Calls p.a(int,int,int,int) - the same entry the game itself uses.
				try {
					int scene = Integer.parseInt(data[1]);
					int x = data.length > 2 ? Integer.parseInt(data[2]) : 0;
					int y = data.length > 3 ? Integer.parseInt(data[3]) : 0;
					int z = data.length > 4 ? Integer.parseInt(data[4]) : 0;
					java.lang.ClassLoader cl = emulator.Emulator.getCustomClassLoader();
					if (cl == null) cl = BridgeInput.class.getClassLoader();
					Class<?> cls = Class.forName("p", true, cl);
					java.lang.reflect.Method m = cls.getDeclaredMethod(
							"a", int.class, int.class, int.class, int.class);
					m.setAccessible(true);
					m.invoke(null, scene, x, y, z);
					System.out.println("[bridge] warp -> scene " + scene
							+ " at " + x + "," + y + "," + z);
				} catch (Throwable t) {
					System.out.println("[bridge] warp failed: " + t);
					t.printStackTrace();
				}
				break;
			}
			case "V": {
				// Debug hook: force the game to serialise its current state into a
				// RecordStore save slot, even in scenes where its own UI offers no
				// save command. Target is configurable via -Dkem.bridge.save.hook.
				int slot = Integer.parseInt(data[1]);
				String hook = System.getProperty("kem.bridge.save.hook", "p.c");
				int dot = hook.lastIndexOf('.');
				if (dot > 0) {
					try {
						// MIDlet classes are loaded by KEmulator's CustomClassLoader,
						// not the system loader - Class.forName(name) alone fails.
						java.lang.ClassLoader cl = emulator.Emulator.getCustomClassLoader();
						if (cl == null) cl = BridgeInput.class.getClassLoader();
						Class<?> cls = Class.forName(hook.substring(0, dot), true, cl);
						java.lang.reflect.Method m = cls.getDeclaredMethod(
								hook.substring(dot + 1), int.class);
						m.setAccessible(true);
						m.invoke(null, slot);
						System.out.println("[bridge] save slot " + slot + " written");
					} catch (Throwable t) {
						System.out.println("[bridge] save hook failed: " + t);
						t.printStackTrace();
					}
				}
				break;
			}
			default:
				throw new IllegalArgumentException("Unknown event type: " + data[0]);
		}
	}

	private static boolean parseBool(String s) {
		if (s.equals("0"))
			return false;
		if (s.equals("1"))
			return true;
		throw new IllegalArgumentException();
	}
}
