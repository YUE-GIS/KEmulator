KEmulator nnmod - TCP bridge build (Windows-native, no WSL)

JRE 8 is required. This machine has it at:
  C:\Program Files\Java\jre1.8.0_351\bin\java.exe
(Do NOT use the default JDK 25 - KEmulator relies on APIs removed in modern JDKs.)

First frame screenshot (emulator launches itself, then you press keys):
  cd E:\test\WorkBuddy CN\gsxj3_tools\artifact\runtime
  python bridge_client.py "C:\path\to\gwxj3.jar" --snapshot frame.png

Chinese text shows as boxes / empty squares:
  Cause: the bridge has no SWT Display, so the emulator cannot enumerate fonts
  (loadProperties() throws) and falls back to a family without CJK glyphs. On a
  ja-JP (or any non-Chinese) host that family has no simplified forms at all.
  Fix: the client writes DefaultFont into property.txt. It defaults to
  "Microsoft YaHei"; override with --font "SimSun" etc. --font "" disables it.
  Related: --encoding (default GBK) sets the JVM file.encoding, which is what
  new String(byte[]) inside the MIDlet uses for these GBK-era JARs.
  Both are launch-time only - file.encoding cannot be changed once the VM is up.

Keys (this title is softkey-driven; FIRE/MIDDLE does nothing):
  lsk = left softkey (-6)       rsk = right softkey (-7)
  up/down/left/right = -1/-2/-3/-4      fire = -5      0-9 digits, * = 42, # = 35
  The protocol sends J2ME keycodes ("K D -6"); KEmulator feeds them straight to
  Canvas._invokeKeyPressed(), so do not send device-key indices.
  One shot, with keys:
    python bridge_client.py gwxj3.jar --manual-frames --boot-frames 80 \
        --keys "down,5" --wait-frames 20 --snapshot menu.png
  --keys        comma separated names or raw keycodes, ":N" holds for N frames
  --key-frames  frames per press/release (default 4; raise it if keys are dropped)
  --boot-frames frames rendered before the first key (default 60; logo intros need 80+)

Deterministic capture (fixed 30 FPS, complete-frame ownership):
  python bridge_client.py gwxj3.jar --manual-frames --wait-frames 120 --snapshot map01.png
  --manual-frames : only read_frame()/wait_frames() hand the buffer back, so the
                    frame you read cannot be half-written by the emulator.
                    Each frame MUST be acked; wait_frames() reads the buffer and
                    sends the ack itself, so use it instead of sleeping.
  --wait-frames N : advance exactly N frames, then snapshot.
  Verified: two runs of the same jar + same frame count produce byte-identical PNGs.

Load an existing save to jump straight to a map (88-map reference capture):
  python bridge_client.py gwxj3.jar --rms "E:\test\kemsaves\map07" \
      --manual-frames --wait-frames 60 --snapshot map07.png
  --rms <dir> points RecordStore at a prepared save directory. Put the exported
  RMS (idx + *.rms files) there; the MIDlet boots into that save's state.

Force-save anywhere (scenes where the game offers no save command):
  python bridge_client.py gwxj3.jar --manual-frames --boot-frames 80 \
      --keys "lsk" --wait-frames 100 --save-slot 1 --snapshot shot.png
  --save-slot N calls the game's own serialiser (p.c) through the bridge, writing
  slot 1 or 2 of Save43. Works even when the game UI has no save option.
  Then copy the live RMS folder into a reusable checkpoint:
    python rms_tool.py checkpoint rms E://saves//scene07
  and boot straight back there:
    python bridge_client.py gwxj3.jar --rms E://saves//scene07 --keys "6,lsk" ...
  In interactive capture_maps.py the command is:  save 1
  Note: this restores the GAME STATE (scene/progress), not a frozen frame - the
  intro text animation may replay from its start.

Other options:
  --device "240x320 (COMMON - full screen)"
                              device preset, passed as -device. Names come from
                              res/presets.xml inside the jar and follow the pattern
                              "<size> (<vendor> - <note>)". Plain model codes like
                              "SonyEricssonK800" do NOT exist. List them with:
                                unzip -p KEmulator-bridge.jar res/presets.xml | grep -o 'name="[^"]*"'
  --jad file.jad              optional JAD (some MIDlets need its parameters)
  --port 28731                TCP port (auto-fails with a clear message if busy)
  --log-file emu.log          write the emulator's stdout to a file (recommended:
                              nothing is lost when the process stalls or dies)
  --width/--height            framebuffer size, passed as -screen WxH (authoritative)
  --bridge-dir <dir>          where screen + screen.meta live (default %TEMP%\kem)

The emulator re-execs itself when it has to restart (library retry / new jar).
This build forwards -Dkem.bridge.*, -bridge, -screen and -device to the child
process, so the client keeps talking to the same port and framebuffer.

Python API (import bridge_client):
  c = BridgeClient(jar, java=JRE8, emu_jar=..., manual_frames=True, rms_dir=...)
  c.start()
  c.wait_frames(120)             # deterministic settle
  raw = c.read_frame("map.png")  # complete frame, then hand buffer back
  c.send(key('D', -6))           # left softkey down
  c.send(key('U', -6))           # up
  pkts = c.get_packets()         # state events: (type_char, payload)
  c.stop()

Step-by-step capture for the 88-map comparison (recommended):
  python capture_maps.py gwxj3.jar --java <JRE8>\bin\java.exe \
      --device SonyEricssonK800 --rms <save> --out shots --record plan.json
  Then at the ">" prompt: k -6 (left softkey), w 30 (settle), s s00_岩窟底穴, ...
  Every shot is taken from a fully rendered frame, so two runs of the same plan
  produce identical pixels. --record writes the plan, --plan replays it.

Channels (loopback TCP, 1-byte id on connect):
  I=input(client->emu)  S=state(emu->client)  R=ready(emu->client)  D=read(client->emu)
Framebuffer: <bridge-dir>\screen, W*H*4 bytes, ARGB8888 big-endian (A,R,G,B);
geometry in screen.meta. Swizzle to RGBA before image APIs - reading it as RGBA
paints R with the alpha byte and the whole frame looks bleached.
