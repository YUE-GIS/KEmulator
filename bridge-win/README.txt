KEmulator nnmod - TCP bridge build (Windows-native, no WSL)

Run (use JRE 8; JRE 17-21 may work but 8 is safest):
  "C:\Program Files\Java\jre1.8.0_351\bin\java.exe" ^
    -Dkem.bridge.port=28731 -Dkem.bridge.dir=C:\temp\kem ^
    -cp "KEmulator-bridge.jar;lib\*" emulator.Emulator -bridge -jar game.jar

Or let the client launch it for you:
  python bridge_client.py game.jar ^
    --java "C:\Program Files\Java\jre1.8.0_351\bin\java.exe" ^
    --emu-jar KEmulator-bridge.jar --snapshot frame.png

Client protocol helpers: key('D',-6), tap(0,'D',x,y), command(id),
permission(id), xray(True). Control via the returned BridgeClient object.

Ports/channels (all loopback TCP, announced by 1 byte):
  I = input (client->emu), S = state (emu->client),
  R = ready (emu->client), D = read (client->emu)
Framebuffer: <kem.bridge.dir>\screen, W*H*4 RGBA8888.
