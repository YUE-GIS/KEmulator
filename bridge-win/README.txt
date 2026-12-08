KEmulator nnmod - TCP bridge build (Windows-native, no WSL)

JRE 8 is required. This machine has it at:
  C:\Program Files\Java\jre1.8.0_351\bin\java.exe
(Do NOT use the default JDK 25 - KEmulator relies on APIs removed in modern JDKs.)

First frame screenshot (emulator launches itself, then you press keys):
  cd E:\test\WorkBuddy CN\gsxj3_tools\artifact\runtime
  python bridge_client.py "C:\path\to\gwxj3.jar" --snapshot frame.png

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
Framebuffer: <bridge-dir>\screen, W*H*4 RGBA8888; geometry in screen.meta.
