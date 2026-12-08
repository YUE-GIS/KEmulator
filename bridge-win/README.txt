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
  --wait-frames N : block until N frames rendered before acting.

Load an existing save to jump straight to a map (88-map reference capture):
  python bridge_client.py gwxj3.jar --rms "E:\test\kemsaves\map07" \
      --manual-frames --wait-frames 60 --snapshot map07.png
  --rms <dir> points RecordStore at a prepared save directory. Put the exported
  RMS (idx + *.rms files) there; the MIDlet boots into that save's state.

Other options:
  --device SonyEricssonK800   device preset (passed to the emulator as -device)
  --jad file.jad              optional JAD (some MIDlets need its parameters)
  --port 28731                TCP port (auto-fails with a clear message if busy)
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
