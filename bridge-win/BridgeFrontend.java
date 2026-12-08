/*
Copyright (c) 2025 Fyodor Ryzhov

TCP bridge variant: replaces POSIX FIFOs with 4 loopback TCP channels so the
bridge frontend works natively on Windows without WSL or named-pipe JNI.

Everything else (BridgeInput / BridgeOutput / BridgeLog / DummyCaret /
PermissionWaitData) is unchanged. Only the transport in this class differs.

JVM system properties:
  -Dkem.bridge.port=<port>   TCP port to listen on (default 28731)
  -Dkem.bridge.dir=<dir>     directory holding the `screen` mmap file
                             (default java.io.tmpdir/kem/)

Channel handshake: client connects, sends ONE byte identifying the channel:
  'I' = input  (client -> emu, ASCII command lines)
  'S' = state  (emu -> client, binary packets)
  'R' = ready  (emu -> client, 0x0A per frame)
  'D' = read   (client -> emu, 0x0A after frame consumed)
*/
package emulator.ui.bridge;

import emulator.graphics2D.IFont;
import emulator.graphics2D.IImage;
import emulator.graphics2D.awt.FontAWT;
import emulator.graphics2D.awt.ImageAWT;
import emulator.graphics3D.IGraphics3D;
import emulator.ui.*;
import emulator.ui.swt.Property;

import java.io.*;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.nio.MappedByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Properties;
import java.util.Vector;

public class BridgeFrontend implements IEmulatorFrontend {
	public final MappedByteBuffer frameBuffer;
	private final FileChannel bufferChannel;
	public final BufferedReader inputpipe;
	// Was FileOutputStream / FileInputStream. Widened to generic streams so TCP
	// sockets can back them; all callers only use write(int)/write(byte[])/read()/close().
	public final OutputStream statepipe;
	public final OutputStream readypipe;
	public final InputStream readpipe;

	final Object stateWriteLock = new Object();

	private final ServerSocket serverSocket;
	private Socket inputSock, stateSock, readySock, readSock;

	private final BridgeOutput screen;
	private final Property iproperty = new Property();
	private final BridgeLog log = new BridgeLog();
	private Properties midletProps;

	Thread worker;

	final HashMap<Integer, TargetedCommand> commandsCache = new HashMap<>();
	final Vector<PermissionWaitData> permissions = new Vector<>();

	private static int commandsCounter = 1;

	/** Wrapper that flushes after every write: TCP has no implicit flush like a file write. */
	private static final class FlushingOutputStream extends OutputStream {
		private final OutputStream out;
		FlushingOutputStream(OutputStream out) { this.out = out; }
		@Override public void write(int b) throws IOException { out.write(b); out.flush(); }
		@Override public void write(byte[] b) throws IOException { out.write(b); out.flush(); }
		@Override public void write(byte[] b, int off, int len) throws IOException { out.write(b, off, len); out.flush(); }
		@Override public void flush() throws IOException { out.flush(); }
		@Override public void close() throws IOException { out.close(); }
	}

	public BridgeFrontend(String path, int w, int h) {
		String dir = System.getProperty("kem.bridge.dir",
				System.getProperty("java.io.tmpdir") + "/kem/");
		if (!dir.endsWith("/") && !dir.endsWith("\\")) dir += "/";
		int port = Integer.getInteger("kem.bridge.port", 28731);

		// P3: allow the client to point RMS at a prepared save directory.
		// Property.rmsFolder is private; set it reflectively so Property itself
		// needs no changes. RecordStore reads getRmsFolderPath() at init.
		String rms = System.getProperty("kem.bridge.rms");
		if (rms != null && !rms.isEmpty()) {
			try {
				java.lang.reflect.Field f = Property.class.getDeclaredField("rmsFolder");
				f.setAccessible(true);
				f.set(iproperty, rms);
				System.out.println("[bridge] RMS folder -> " + rms);
			} catch (Throwable t) {
				System.out.println("[bridge] WARN failed to set RMS folder: " + t);
			}
		}

		// Initialize to null so Java's definite-assignment analysis accepts the
		// final fields below (System.exit in catch is not treated as terminal).
		MappedByteBuffer _buffer = null;
		FileChannel _bufferChannel = null;
		try {
			File screenFile = new File(dir + "screen");
			File parent = screenFile.getParentFile();
			if (parent != null && !parent.exists()) parent.mkdirs();
			_bufferChannel = new RandomAccessFile(screenFile, "rw").getChannel();
			_buffer = _bufferChannel.map(FileChannel.MapMode.READ_WRITE, 0, 4L * w * h);

			// P5: publish authoritative framebuffer geometry as seen by the emulator.
			// The client reads this instead of guessing W*H.
			StringBuilder meta = new StringBuilder();
			meta.append("width=").append(w).append('\n');
			meta.append("height=").append(h).append('\n');
			meta.append("bpp=32\n");
			// BridgeOutput.sendBuffer() does frameBuffer.putInt(argbPixel), i.e. the
			// bytes on disk are A,R,G,B - NOT RGBA. Clients must swizzle before
			// handing the buffer to an image API, otherwise R gets painted with the
			// 255 alpha byte and everything looks bleached.
			meta.append("format=ARGB8888\n");
			meta.append("stride=").append(w).append('\n');
			try (PrintWriter pw = new PrintWriter(dir + "screen.meta", "UTF-8")) {
				pw.print(meta.toString());
			}
		} catch (IOException e) {
			e.printStackTrace();
			System.exit(24);
			throw new RuntimeException(e); // unreachable after exit; satisfies Java 8 definite assignment
		}

		BufferedReader _inputpipe = null;
		OutputStream _statepipe = null;
		OutputStream _readypipe = null;
		InputStream _readpipe = null;
		ServerSocket _server = null;
		try {
			_server = new ServerSocket(port, 8, InetAddress.getByName("127.0.0.1"));
			System.out.println("[bridge] TCP listening on 127.0.0.1:" + port);
			for (int i = 0; i < 4; i++) {
				Socket s = _server.accept();
				s.setTcpNoDelay(true);
				int ch = s.getInputStream().read();
				switch (ch) {
					case 'I':
						inputSock = s;
						_inputpipe = new BufferedReader(new InputStreamReader(s.getInputStream(), StandardCharsets.UTF_8));
						break;
					case 'S':
						stateSock = s;
						_statepipe = new FlushingOutputStream(s.getOutputStream());
						break;
					case 'R':
						readySock = s;
						_readypipe = new FlushingOutputStream(s.getOutputStream());
						break;
					case 'D':
						readSock = s;
						_readpipe = s.getInputStream();
						break;
					default:
						System.out.println("[bridge] unknown channel id: " + ch);
						System.exit(22);
				}
			}
			System.out.println("[bridge] all 4 channels connected");
		} catch (IOException e) {
			e.printStackTrace();
			System.exit(22);
			throw new RuntimeException(e); // unreachable after exit; satisfies Java 8 definite assignment
		}

		frameBuffer = _buffer;
		bufferChannel = _bufferChannel;
		inputpipe = _inputpipe;
		statepipe = _statepipe;
		readypipe = _readypipe;
		readpipe = _readpipe;
		serverSocket = _server;

		screen = new BridgeOutput(this, w, h);
	}

	/**
	 * Sends data to client via the "state" channel. See documentation for more info.
	 */
	public void sendToState(char type, byte[] blob) {
		System.out.println("Sending packet " + type + " to state pipe");
		synchronized (stateWriteLock) {
			byte[] len = ByteBuffer.allocate(4).putInt(blob.length).array();
			try {
				statepipe.write(type);
				statepipe.write(len);
				statepipe.write(blob);
			} catch (IOException e) {
				System.out.println("Broken state pipe");
				System.exit(25);
			}
		}
	}

	public void requestCommandsChoice(Vector<TargetedCommand> list) {
		synchronized (stateWriteLock) {
			try {
				commandsCache.clear();
				if (list == null || list.isEmpty()) {
					sendToState('O', new byte[0]);
					return;
				}
				ByteBuffer bb = ByteBuffer.allocate(4);
				ByteArrayOutputStream baos = new ByteArrayOutputStream();
				bb.putInt(list.size());
				baos.write(bb.array());
				bb.clear();
				for (TargetedCommand command : list) {
					if (command == null) continue;
					int id = commandsCounter;
					commandsCache.put(commandsCounter, command);
					bb.putInt(id);
					baos.write(bb.array());
					if (command.isChoice())
						baos.write(command.wasSelected ? 2 : 1);
					else
						baos.write(0);
					baos.write(command.text.getBytes(StandardCharsets.UTF_8));
					baos.write((byte) 0);

					bb.clear();
					commandsCounter++;
				}
				sendToState('M', baos.toByteArray());
			} catch (IOException e) {
				e.printStackTrace();
			}
		}
	}

	@Override
	public IMessage getMessage() {
		return null;
	}

	@Override
	public ILogStream getLogStream() {
		return log;
	}

	@Override
	public IProperty getProperty() {
		return iproperty;
	}

	@Override
	public IScreen getScreen() {
		return screen;
	}

	@Override
	public int getScreenDepth() {
		return 24;
	}

	@Override
	public void pushPlugin(IPlugin p0) {

	}

	@Override
	public void disposeSubWindows() {

	}

	@Override
	public IFont newFont(int face, int size, int style) {
		return new FontAWT(this.iproperty.getDefaultFontName(), size, style, false);
	}

	@Override
	public IFont newCustomFont(int face, int size, int style, boolean height) {
		return new FontAWT(this.iproperty.getDefaultFontName(), size, style, height);
	}

	@Override
	public IFont newFont(String name, int size, int style) {
		return new FontAWT(name, size, style, false);
	}

	@Override
	public IFont loadFont(InputStream fontData, int size) {
		return null;
	}

	@Override
	public IImage newImage(int p0, int p1, boolean transparent) {
		return new ImageAWT(p0, p1, transparent, -1);
	}

	@Override
	public IImage newImage(int p0, int p1, boolean p2, int p3) {
		return new ImageAWT(p0, p1, p2, p3);
	}

	@Override
	public IImage newImage(byte[] p0) throws IOException {
		return new ImageAWT(p0);
	}

	@Override
	public IGraphics3D getGraphics3D() {
		throw new Error("This method seems unused?");
	}

	@Override
	public void syncValues() {

	}

	@Override
	public String getAppProperty(String p0) {
		final String property;
		if (midletProps != null && (property = midletProps.getProperty(p0)) != null) {
			return property.trim();
		}
		return null;
	}

	@Override
	public Properties getAppProperties() {
		return midletProps;
	}

	@Override
	public void setAppProperties(Properties p) {
		midletProps = p;
	}

	@Override
	public void updateLanguage() {

	}

	@Override
	public void dispose() {
		try {
			bufferChannel.close();
			if (serverSocket != null) serverSocket.close();
			if (inputSock != null) inputSock.close();
			if (stateSock != null) stateSock.close();
			if (readySock != null) readySock.close();
			if (readSock != null) readSock.close();
		} catch (IOException e) {
			e.printStackTrace();
		}
	}

	@Override
	public void openAppSettings(boolean start) {
	}
}
