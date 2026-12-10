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


class Backend:
    def __init__(self):
        self.client = None
        self.error = None
        self.lock = threading.Lock()
        self.tmp = HERE / "_web_frame.png"

    def start(self, jar, java, rms, port, fps=60):
        self.stop()
        self.error = None
        try:
            c = BridgeClient(jar, java=java, workdir=str(HERE),
                             emu_jar=str(HERE / "KEmulator-bridge.jar"),
                             rms_dir=rms or None, manual_frames=False, fps=fps,
                             port=int(port))
            c.start()
            with self.lock:
                self.client = c
            return True
        except Exception as e:
            self.error = str(e)
            return False

    def load_save(self, jar, java, rms, port, fps=60):
        """Boot with a save dir and drive the menu: dismiss sound, Continue, confirm."""
        if not self.start(jar, java, rms, port, fps):
            return False
        def wait_frames(n, timeout=25):
            end = time.time() + timeout
            while time.time() < end:
                st = self.status()
                if st["frames"] >= n and st["running"]:
                    return True
                time.sleep(0.2)
            return False
        wait_frames(60)
        self.press("lsk")          # sound prompt
        wait_frames(150)
        self.press("6")            # jump to "Continue"
        time.sleep(0.6)
        self.press("lsk")          # confirm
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

    def warp(self, spec):
        """spec like '7' or '7,0,0,0'."""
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
  <label>帧率（60 流畅 / 30 更稳截图 / 0 不限）</label><input id="fps" value="60">
  <div class="row"><button onclick="api('/api/start')">启动 / 重启</button><button onclick="api('/api/stop')">停止</button></div>
  <div class="row"><button onclick="api('/api/loadsave')">读取存档并继续</button></div>
  <label>检查点名称（或完整路径）</label><input id="cpname" placeholder="例如 scene07">
  <div class="row"><button onclick="api('/api/checkpoint?name=' + encodeURIComponent(document.getElementById('cpname').value))">保存为检查点</button></div>
  <label>调试传送：场景ID[,x,y,z]</label><input id="scene" placeholder="例如 7 或 63,0,0,0">
  <div class="row"><button onclick="api('/api/warp?scene=' + encodeURIComponent(document.getElementById('scene').value))">传送到场景</button></div>
  <div class="row"><button onclick="api('/api/shot')">截图</button></div>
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
 return `jar=${g('jar')}&java=${g('java')}&rms=${g('rms')}&port=${g('port')}&fps=${g('fps')}`;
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
            fps = q.get("fps", ["60"])[0]
            ok = B.start(jar, java, rms, port, int(fps))
            return self._send(("已启动" if ok else "启动失败: " + str(B.error)).encode("utf-8"))

        if p == "/api/loadsave":
            jar = q.get("jar", [DEFAULT_JAR])[0]
            java = q.get("java", [find_java()])[0]
            rms = q.get("rms", [""])[0]
            port = q.get("port", ["28731"])[0]
            fps = q.get("fps", ["60"])[0]
            if not rms:
                return self._send("请先填写存档目录".encode("utf-8"))
            ok = B.load_save(jar, java, rms, port, int(fps))
            return self._send(("已读取存档并继续" if ok else "启动失败: " + str(B.error)).encode("utf-8"))

        if p == "/api/warp":
            return self._send(B.warp(q.get("scene", ["7"])[0]).encode("utf-8"))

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

        if p == "/api/shot":
            path = B.shot()
            return self._send(("已保存 " + path if path else "截图失败").encode("utf-8"))

        self.send_response(404); self.end_headers()


if __name__ == "__main__":
    print(f"KEmulator console: http://localhost:{PORT}")
    print("Close this window to stop the server and the emulator.")
    try:
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        B.stop()
