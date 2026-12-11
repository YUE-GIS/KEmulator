#!/usr/bin/env python3
"""
KEmulator 桥接版 · 网页控制台（纯标准库，无需 tkinter / PIL）

双击 run_gui.bat 会启动本服务并打开浏览器。
所有模拟器交互由 bridge_client 完成；这里只提供 HTTP 接口和页面。
"""

import glob
import io
import json
import os
import shutil
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from bridge_client import BridgeClient, KEY_NAMES, key  # noqa: E402

PORT = 8765
DEFAULT_JAR = r"E:/test/WorkBuddy CN/GSXJ3_Remake/source_jar/gsxj3.jar"


def find_java():
    cands = []
    if os.environ.get("JAVA_HOME"):
        cands.append(str(Path(os.environ["JAVA_HOME"]) / "bin" / "java.exe"))
    cands += sorted(glob.glob(r"C:/Program Files/Java/jre1.8*/bin/java.exe"))
    cands += sorted(glob.glob(r"C:/Program Files/Java/jdk1.8*/bin/java.exe"))
    for c in cands:
        if os.path.isfile(c):
            return c
    return ""


def _make_gif(frames_dir, fps):
    """Build an animated GIF next to the frames. Pillow is optional."""
    try:
        from PIL import Image
    except Exception:
        return None
    files = sorted(Path(frames_dir).glob("frame_*.png"))
    if not files:
        return None
    try:
        imgs = [Image.open(f).convert("P", palette=Image.ADAPTIVE, colors=256) for f in files]
        gif = Path(frames_dir) / "recording.gif"
        imgs[0].save(gif, save_all=True, append_images=imgs[1:],
                     duration=max(20, int(1000 / max(1, fps))), loop=0)
        return str(gif)
    except Exception:
        return None


class Backend:
    def __init__(self):
        self.client = None
        self.error = None
        self.lock = threading.Lock()
        self.tmp = HERE / "_web_frame.png"
        self.source_checkpoint = None
        self.rec = {"active": False, "dir": None, "frames": 0,
                    "stop": False, "gif": None, "error": None}

    def start(self, jar, java, rms, port, fps=0, trace=""):
        self.stop()
        self.error = None
        try:
            c = BridgeClient(jar, java=java, workdir=str(HERE),
                             emu_jar=str(HERE / "KEmulator-bridge.jar"),
                             rms_dir=rms or None, manual_frames=False, fps=fps,
                             port=int(port), trace=trace)
            c.start()
            with self.lock:
                self.client = c
            return True
        except Exception as e:
            self.error = str(e)
            return False

    def _stage_rms(self, src):
        """Copy a checkpoint into an ASCII staging dir and return it.

        The RMS path travels to the emulator as a -D JVM argument, and on a
        non-Chinese Windows locale the JVM decodes arguments with the ANSI code
        page - a directory name like 酒馆 becomes garbage, openRecordStore()
        then throws RecordStoreException and the save silently does not load.
        Staging also keeps the original checkpoint pristine: the game writes
        its save state into the live RMS dir.
        """
        src = Path(src)
        if not src.is_dir():
            return None
        stage = HERE / ".bridge" / "rms"
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
        shutil.copytree(src, stage)
        return stage

    def _raw(self):
        with self.lock:
            c = self.client
        if not c:
            return None
        try:
            return c.grab_frame_raw()
        except Exception:
            return None

    def wait_stable(self, settle=1.2, timeout=45.0):
        """Block until the screen has stopped changing for `settle` seconds.

        Pacing by frame count breaks as soon as the frame rate changes (the game
        throttles itself, and FrameRate=0 unlocks it), so every menu step waits
        on the picture instead of on a number.
        """
        last = None
        since = None
        t0 = time.time()
        while time.time() - t0 < timeout:
            raw = self._raw()
            if raw is None:
                return False
            if raw == last:
                if since is not None and time.time() - since >= settle:
                    return True
            else:
                last, since = raw, time.time()
            time.sleep(0.08)
        return False

    def press_and_settle(self, name, settle=1.0, timeout=30.0):
        self.press(name)
        return self.wait_stable(settle=settle, timeout=timeout)

    def load_save(self, jar, java, rms, port, fps=0, trace=""):
        """Boot with a save dir, then walk the menus: sound -> Continue -> music."""
        stage = self._stage_rms(rms)
        if stage is None:
            self.error = f"检查点目录不存在: {rms}"
            return False
        self.source_checkpoint = rms
        if not self.start(jar, java, stage, port, fps, trace):
            return False
        if not self.wait_stable(1.5, 90):      # boot screens / loading tips
            return False
        self.press_and_settle("lsk", 1.2, 40)   # 是否开启音效 -> 是
        self.press_and_settle("right", 0.8, 25) # 环形菜单 开始游戏 -> 继续游戏
        self.press_and_settle("lsk", 1.5, 40)   # 确认读档
        self.press_and_settle("rsk", 1.5, 60)   # 是否开启音乐 -> 否，直接进地图
        return True

    def stop(self):
        with self.lock:
            c = self.client
            self.client = None
        if c:
            try:
                c.stop()
            except Exception:
                pass

    def frame_bytes(self):
        with self.lock:
            c = self.client
        if not c:
            return None
        try:
            raw = c.grab_frame_raw()
            c._write_png(raw, str(self.tmp))
            return self.tmp.read_bytes()
        except Exception:
            return None

    def press(self, name):
        with self.lock:
            c = self.client
        if not c or name not in KEY_NAMES:
            return
        code = KEY_NAMES[name]
        try:
            c.send(key("D", code))
            threading.Timer(0.12, lambda: c.send(key("U", code))).start()
        except Exception:
            pass

    def record_start(self, fps=10, seconds=0, name=""):
        """Start capturing frames in the background, so keys still go through."""
        with self.lock:
            c = self.client
        if not c:
            return "not running"
        if self.rec.get("active"):
            return f"已经在录了：{self.rec['dir']}"
        out = HERE / "shots" / time.strftime(
            "rec_%H%M%S" + (f"_{name}" if name else ""))
        out.mkdir(parents=True, exist_ok=True)
        self.rec = {"active": True, "dir": str(out), "frames": 0,
                    "stop": False, "gif": None, "error": None}
        # seconds arrives as a query string; "0" must mean "until stop", not
        # "stop immediately" (a non-empty string is truthy).
        limit = float(seconds or 0)
        threading.Thread(target=self._record_loop, args=(c, out, int(fps), limit),
                         daemon=True).start()
        return f"开始录像 -> {out.name}（{fps}fps）"

    def _record_loop(self, c, out, fps, seconds):
        interval = 1.0 / max(1, fps)
        t0 = time.time()
        n = 0
        try:
            while not self.rec.get("stop"):
                if seconds and time.time() - t0 >= seconds:
                    break
                started = time.time()
                try:
                    c.save_frame(c.grab_frame_raw(), str(out / f"frame_{n:04d}.png"))
                    n += 1
                except Exception as e:
                    # a dropped frame should not end the recording
                    self.rec["error"] = str(e)
                rest = interval - (time.time() - started)
                if rest > 0:
                    time.sleep(rest)
        finally:
            self.rec["frames"] = n
            self.rec["gif"] = _make_gif(out, fps)
            self.rec["active"] = False

    def record_stop(self):
        if not self.rec.get("active"):
            return "没有在录"
        self.rec["stop"] = True
        for _ in range(100):           # wait for the loop to finalise the gif
            if not self.rec.get("active"):
                break
            time.sleep(0.1)
        gif = self.rec.get("gif")
        txt = f"录制结束：{self.rec['frames']} 帧 -> {self.rec['dir']}"
        if gif:
            txt += f"\nGIF: {gif}"
        if self.rec.get("error"):
            txt += f"\n有丢帧: {self.rec['error']}"
        return txt

    def shot(self):
        with self.lock:
            c = self.client
        if not c:
            return None
        out = HERE / "shots"
        out.mkdir(exist_ok=True)
        p = out / time.strftime("shot_%H%M%S.png")
        try:
            c.save_frame(c.grab_frame_raw(), str(p))
            return str(p)
        except Exception:
            return None

    def save(self, slot):
        with self.lock:
            c = self.client
        if not c:
            return False
        try:
            c.save_slot(int(slot))
            return True
        except Exception as e:
            self.error = str(e)
            return False

    def probe(self, spec):
        """Read live game state: 'p#a:1', 'p#a(3,1)', '#p' ..."""
        with self.lock:
            c = self.client
        if not c:
            return "not running"
        if not spec or not spec.strip():
            return "空表达式：例如 p#a:1（静态字段 a，展开一层）或 #p（p 的全部静态字段）"
        try:
            return c.probe(spec.strip())
        except Exception as e:
            return f"probe failed: {e}"

    def warp(self, spec):
        with self.lock:
            c = self.client
        if not c:
            return "not running"
        try:
            vals = [int(v) for v in spec.split(",")]
            vals = (vals + [0, 0, 0])[:4]
            c.warp(*vals)
            return f"warp -> {vals}"
        except Exception as e:
            return f"warp failed: {e}"

    def checkpoint(self, dst):
        """Copy the RMS dir currently in use into a reusable checkpoint folder.

        A bare name goes under ./checkpoints/<name>; an absolute path is used as-is.
        """
        with self.lock:
            c = self.client
        src = Path(c.rms_dir) if c and c.rms_dir else (HERE / "rms")
        if not src.is_dir():
            return None, "no rms directory yet - save a slot first"
        target = Path(dst.strip()) if dst and dst.strip() else None
        if target is None:
            return None, "empty checkpoint name"
        if not target.is_absolute():
            target = HERE / "checkpoints" / target
        try:
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(src, target)
            return str(target), None
        except Exception as e:
            return None, str(e)

    def status(self):
        with self.lock:
            c = self.client
        return {
            "running": c is not None,
            "frames": c.frames if c else 0,
            "error": self.error,
            "rms": str(c.rms_dir) if c and c.rms_dir else str(HERE / "rms"),
            "checkpoint": self.source_checkpoint,
            "recording": ({"frames": self.rec.get("frames", 0),
                           "dir": self.rec.get("dir")}
                          if self.rec.get("active") else None),
        }


B = Backend()

HTML = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>KEmulator 桥接版控制台</title>
<style>
 body{background:#16181d;color:#e8e8ee;font-family:"Microsoft YaHei",sans-serif;margin:0}
 .wrap{display:flex;gap:14px;padding:14px;height:100vh;box-sizing:border-box}
 .left{flex:1;background:#202229;border-radius:8px;display:flex;align-items:center;justify-content:center;min-width:0}
 .left img{max-width:100%;max-height:100%;image-rendering:pixelated;background:#000}
 .right{width:310px;background:#202229;border-radius:8px;padding:14px;box-sizing:border-box;overflow:auto}
 h2{margin:0 0 12px;font-size:17px}
 label{display:block;font-size:12px;color:#9aa;margin:9px 0 3px}
 input{width:100%;box-sizing:border-box;background:#14161b;color:#ddd;border:1px solid #3a3d46;padding:6px;border-radius:4px}
 button{background:#3a4255;color:#fff;border:0;border-radius:4px;padding:7px;cursor:pointer;margin:3px 2px}
 button:hover{background:#4d5870}
 .row{display:flex;gap:6px}
 .row button{flex:1}
 .keys{display:grid;grid-template-columns:repeat(3,1fr);gap:4px;margin-top:6px}
 .keys button{margin:0;padding:10px 0;font-weight:bold}
 #status{margin-top:14px;font-size:12px;color:#8e8;line-height:1.6}
 .hint{font-size:11px;color:#889;line-height:1.6;margin-top:12px}
</style></head><body>
<div class="wrap">
 <div class="left"><img id="screen" alt="等待启动" style="width:480px;height:640px;object-fit:contain"></div>
 <div class="right">
  <h2>KEmulator 控制台</h2>
  <label>游戏 JAR</label><input id="jar" value="JAR_DEFAULT">
  <label>JRE 8 的 java.exe</label><input id="java" value="JAVA_DEFAULT">
  <label>存档目录（留空=新游戏）</label><input id="rms" placeholder="例如 E:\saves\scene07">
  <label>端口</label><input id="port" value="28731">
  <label>帧率（0 = 不限，最流畅；填 60 反而会掉到 10fps）</label><input id="fps" value="0">
  <label>方法追踪过滤（Class 或 Class#method，逗号分隔，留空=关）</label><input id="trace" placeholder="例如 p#c">
  <div class="row"><button onclick="api('/api/start')">启动 / 重启</button><button onclick="api('/api/stop')">停止</button></div>
  <div class="row"><button onclick="api('/api/loadsave')">读取存档并继续</button></div>
  <label>检查点名称（或完整路径）</label><input id="cpname" placeholder="例如 scene07">
  <div class="row"><button onclick="api('/api/checkpoint?name=' + encodeURIComponent(document.getElementById('cpname').value))">保存为检查点</button></div>
  <label>调试传送：场景ID[,x,y,z]</label><input id="scene" placeholder="例如 7 或 63,0,0,0">
  <div class="row"><button onclick="api('/api/warp?scene=' + encodeURIComponent(document.getElementById('scene').value))">传送到场景</button></div>
  <label>运行时探针：类#字段[:层数]</label><input id="probe" placeholder="例如 p#a:1 或 #p">
  <div class="row"><button onclick="api('/api/probe?q=' + encodeURIComponent(document.getElementById('probe').value))">读取内存</button></div>
  <div class="row"><button onclick="api('/api/record?fps=10')">开始录像</button><button onclick="api('/api/record?stop=1')">停止并出 GIF</button></div>
  <div class="row"><button onclick="api('/api/save?slot=1')">存档 → 槽1</button><button onclick="api('/api/save?slot=2')">槽2</button></div>
  <label>按键</label>
  <div class="keys">
   <button onclick="key('lsk')">左软键</button><button onclick="key('up')">上</button><button onclick="key('rsk')">右软键</button>
   <button onclick="key('left')">左</button><button onclick="key('fire')">FIRE</button><button onclick="key('right')">右</button>
   <button onclick="key('down')">下</button><button onclick="key('1')">1</button><button onclick="key('2')">2</button>
   <button onclick="key('3')">3</button><button onclick="key('5')">5</button><button onclick="key('7')">7</button>
   <button onclick="key('9')">9</button><button onclick="key('0')">0</button><button onclick="key('#')">#</button>
  </div>
  <div id="status"></div>
  <div class="hint">读取存档：在“存档目录”填入检查点路径，然后点“读取存档并继续”。<br>它会自动过掉音效确认框，选中“继续游戏”。<br>固定场景：先点“存档 → 槽1”，再填名称点“保存为检查点”。<br>以后在“存档目录”填该检查点路径，点“读取存档并继续”。<br>调试传送直接调用游戏内部场景函数，需先进入游戏（标题页会失败）。<br>截图保存在本目录的 shots\ 下。</div>
 </div>
</div>
<script>
const params = () => {
 const g = id => encodeURIComponent(document.getElementById(id).value);
 return `jar=${g('jar')}&java=${g('java')}&rms=${g('rms')}&port=${g('port')}&fps=${g('fps')}&trace=${g('trace')}`;
};
async function api(path){
 const sep = path.includes('?') ? '&' : '?';
 const r = await fetch(path + sep + params());
 document.getElementById('status').innerText = await r.text();
 refresh();
}
function key(name){ fetch('/api/key?name=' + encodeURIComponent(name)); }
function refreshFrame(){
 if(!running) return;
 document.getElementById('screen').src = '/api/frame.png?t=' + Date.now();
}
let running = false;
async function refreshStatus(){
 try{
  const s = await (await fetch('/api/status')).json();
  running = s.running;
  document.getElementById('status').innerText =
    (s.running ? '运行中 · 帧 ' + s.frames : '未启动') + (s.error ? '\n错误: ' + s.error : '');
  if(running) refreshFrame();
 }catch(e){}
}
// status poll is cheap and rare; the frame preview runs much faster so the
// game doesn't look choppy (the emulator renders ~30fps).
setInterval(refreshStatus, 500); refreshStatus();
setInterval(refreshFrame, 80); refreshFrame();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, data, ctype="text/plain; charset=utf-8"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        p = u.path

        if p == "/":
            html = (HTML.replace("JAR_DEFAULT", DEFAULT_JAR)
                        .replace("JAVA_DEFAULT", find_java()))
            return self._send(html.encode("utf-8"), "text/html; charset=utf-8")

        if p == "/api/start":
            jar = q.get("jar", [DEFAULT_JAR])[0]
            java = q.get("java", [find_java()])[0]
            rms = q.get("rms", [""])[0]
            port = q.get("port", ["28731"])[0]
            fps = q.get("fps", ["0"])[0]
            trace = q.get("trace", [""])[0]
            ok = B.start(jar, java, rms, port, int(fps), trace)
            return self._send(("已启动" if ok else "启动失败: " + str(B.error)).encode("utf-8"))

        if p == "/api/loadsave":
            jar = q.get("jar", [DEFAULT_JAR])[0]
            java = q.get("java", [find_java()])[0]
            rms = q.get("rms", [""])[0]
            port = q.get("port", ["28731"])[0]
            fps = q.get("fps", ["0"])[0]
            trace = q.get("trace", [""])[0]
            if not rms:
                return self._send("请先填写存档目录".encode("utf-8"))
            ok = B.load_save(jar, java, rms, port, int(fps), trace)
            return self._send(("已读取存档并继续" if ok else "启动失败: " + str(B.error)).encode("utf-8"))

        if p == "/api/warp":
            return self._send(B.warp(q.get("scene", ["7"])[0]).encode("utf-8"))

        if p == "/api/probe":
            spec = q.get("q", [""])[0]
            return self._send(B.probe(spec).encode("utf-8"))



        if p == "/api/checkpoint":
            name = q.get("name", ["scene"])[0]
            path, err = B.checkpoint(name)
            return self._send((("checkpoint saved: " + path) if path
                               else ("checkpoint failed: " + err)).encode("utf-8"))

        if p == "/api/stop":
            B.stop()
            return self._send("已停止".encode("utf-8"))

        if p == "/api/status":
            return self._send(json.dumps(B.status()).encode("utf-8"), "application/json")

        if p == "/api/frame.png":
            data = B.frame_bytes()
            if data is None:
                self.send_response(503); self.end_headers(); return
            return self._send(data, "image/png")

        if p == "/api/key":
            B.press(q.get("name", ["lsk"])[0])
            return self._send("ok".encode("utf-8"))

        if p == "/api/save":
            slot = q.get("slot", ["1"])[0]
            if not B.save(slot):
                return self._send(("存档失败: " + str(B.error)).encode("utf-8"))
            # p.c() swallows its own exceptions, so check the RMS files actually exist.
            time.sleep(0.4)
            with B.lock:
                c = B.client
            rms = Path(c.rms_dir) if c and c.rms_dir else (HERE / "rms")
            written = rms.is_dir() and any(f.is_file() for f in rms.rglob("*"))
            if not written:
                return self._send("存档未生效：游戏状态还没就绪，请先进入游戏再存档".encode("utf-8"))
            return self._send(("已存入槽 " + slot).encode("utf-8"))

        if p == "/api/record":
            if q.get("stop", ["0"])[0] == "1":
                return self._send(B.record_stop().encode("utf-8"))
            return self._send(B.record_start(
                fps=q.get("fps", ["10"])[0],
                seconds=q.get("seconds", ["0"])[0],
                name=q.get("name", [""])[0]).encode("utf-8"))

        if p == "/api/shot":
            path = B.shot()
            return self._send(("已保存 " + path if path else "截图失败").encode("utf-8"))

        self.send_response(404); self.end_headers()


def console_alive(url):
    try:
        with urllib.request.urlopen(url + "/api/status", timeout=2) as r:
            return "running" in json.loads(r.read().decode("utf-8"))
    except Exception:
        return False


if __name__ == "__main__":
    import argparse
    _ap = argparse.ArgumentParser(description="KEmulator 桥接版网页控制台")
    _ap.add_argument("--port", type=int, default=PORT)
    PORT = _ap.parse_args().port
    url = f"http://localhost:{PORT}"

    # Reuse an existing console instead of fighting over the port: the game
    # process lives inside that instance, so relaunching must not throw away
    # whatever scene is on screen.
    if console_alive(url):
        print(f"控制台已经在运行：{url}")
        print("游戏进程还留在原来那个窗口里，直接刷新页面就行（场景不会丢）。")
        import webbrowser
        webbrowser.open(url)
        sys.exit(0)

    # Python sets SO_REUSEADDR by default, and on Windows that lets a second
    # process bind the same port and then silently receive nothing. Refuse it.
    ThreadingHTTPServer.allow_reuse_address = False
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as e:
        print(f"端口 {PORT} 起不来：{e}")
        print("等几秒再试；如果一直不行，换端口启动：python kem_web.py --port 8766")
        sys.exit(1)

    print(f"KEmulator console: {url}")
    print("Close this window to stop the server and the emulator.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        B.stop()
        server.shutdown()
