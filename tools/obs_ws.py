r"""obs_ws.py - minimal obs-websocket v5 client (Python stdlib only).

Password: environment variable OBS_WS_PASSWORD, else read from OBS's own
%APPDATA%\obs-studio\plugin_config\obs-websocket\config.json (never printed).

  python -I obs_ws.py info                         version, video settings, record dir, sources
  python -I obs_ws.py shot [-s "Game Capture"] [-w 1280] [-o out.png] [--nits [--white 300] [--peak 1000]]
  python -I obs_ws.py series <every_s> <count> [-s ..] [-w ..] [-d dir] [--nits ..]
                                                   The PNG is an SDR view image: with the Game Capture source
                                                   set to Rec.2100 PQ (rgb10a2_space = 2100pq), OBS tone-maps
                                                   the HDR game into it (highlights compressed, no exact nits).
                                                   --nits: also record 1 s and decode its middle frame with
                                                   hdr_view.py: <name>_view.png + exact nits stats; the
                                                   recording is deleted afterwards
  python -I obs_ws.py rec start|stop|status
  python -I obs_ws.py clip <seconds>               start, wait, stop; prints the file path
  python -I obs_ws.py clip <s> --frames <every_s> [-d dir] [--keep] [--white 300] [--peak 1000]
                                                   review PNG + nits stats every N s (hdr_view.py),
                                                   then the recording is deleted unless --keep
Output folder default: ./captures (git-ignored in MoodyLab).
  python -I obs_ws.py raw <RequestType> ['{"json":"data"}']
"""
import argparse, base64, hashlib, json, os, socket, struct, subprocess, sys, time

HOST, PORT = os.environ.get("OBS_WS_HOST", "127.0.0.1"), int(os.environ.get("OBS_WS_PORT", "4455"))


class OBS:
    def __init__(self, host=HOST, port=PORT, password=None, timeout=10):
        self.s = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                        "Sec-WebSocket-Protocol: obswebsocket.json\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.s.recv(1)
            if not chunk:
                raise ConnectionError("handshake closed")
            head += chunk
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError(head.decode(errors="replace"))
        hello = self._recv()
        ident = {"rpcVersion": 1, "eventSubscriptions": 0}
        auth = hello["d"].get("authentication")
        if auth:
            if not password:
                raise SystemExit("OBS wants a password: set OBS_WS_PASSWORD")
            secret = base64.b64encode(hashlib.sha256((password + auth["salt"]).encode()).digest()).decode()
            ident["authentication"] = base64.b64encode(
                hashlib.sha256((secret + auth["challenge"]).encode()).digest()).decode()
        self._send({"op": 1, "d": ident})
        msg = self._recv()
        if msg.get("op") != 2:
            raise ConnectionError(f"identify failed: {msg}")
        self.n = 0

    def _send(self, obj):
        data = json.dumps(obj).encode()
        mask = os.urandom(4)
        n = len(data)
        hdr = bytes([0x81])
        if n < 126:
            hdr += bytes([0x80 | n])
        elif n < 65536:
            hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
        self.s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.s.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("socket closed")
            buf += chunk
        return buf

    def _recv(self):
        while True:
            b0, b1 = self._exact(2)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._exact(8))[0]
            payload = self._exact(n)
            op = b0 & 0x0F
            if op == 0x8:
                raise ConnectionError("closed by OBS: " + payload[2:].decode(errors="replace"))
            if op == 0x9:  # ping -> pong
                self.s.sendall(bytes([0x8A, 0x80 | len(payload)]) + b"\0\0\0\0" + payload)
                continue
            if op == 0x1:
                return json.loads(payload)

    def req(self, rtype, data=None):
        self.n += 1
        rid = str(self.n)
        self._send({"op": 6, "d": {"requestType": rtype, "requestId": rid, "requestData": data or {}}})
        while True:
            m = self._recv()
            if m.get("op") == 7 and m["d"].get("requestId") == rid:
                st = m["d"]["requestStatus"]
                if not st.get("result"):
                    raise RuntimeError(f"{rtype}: {st.get('code')} {st.get('comment', '')}")
                return m["d"].get("responseData", {})


def config_password():
    """Password from OBS's own websocket config (never printed)."""
    p = os.path.join(os.environ.get("APPDATA", ""), "obs-studio", "plugin_config", "obs-websocket", "config.json")
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f).get("server_password") or None
    except (OSError, ValueError):
        return None


def wait_closed(path, timeout=20):
    """Wait until OBS has finished writing the file (size stable and the file can be renamed)."""
    last, t0 = -1, time.time()
    while time.time() - t0 < timeout:
        try:
            size = os.path.getsize(path)
            if size == last:
                os.replace(path, path)  # fails on Windows while OBS still holds the file
                return True
            last = size
        except OSError:
            pass
        time.sleep(0.5)
    return False


PQ_GONE = ("--pq is gone: the source screenshot is no longer PQ. With Game Capture on rgb10a2_space = 2100pq\n"
           "OBS tone-maps the HDR game into an SDR PNG (read as PQ it showed ~4x the real nits).\n"
           "Look at the PNG as it is; for exact nits use --nits (a 1 s recording, PQ decoded).")


def nits_view(obs, path, width, white, peak, sec=1.0):
    """Exact nits for a shot: record `sec` s of the same view, decode the middle frame with hdr_view.py into
    <name>_view.png, delete the recording. Returns (view path, nits line). Source screenshots cannot give exact
    nits since OBS tone-maps them (measured 2026-12-04, OBS 33.0.3: about gamma 2.2 + Reinhard, ~245 nits = 1.0)."""
    obs.req("StartRecord")
    time.sleep(sec)
    rec = obs.req("StopRecord").get("outputPath")
    if not rec or not wait_closed(rec):
        sys.exit(f"recording not ready, kept: {rec}")
    viewer = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hdr_view.py")
    out = os.path.splitext(path)[0] + "_view.png"
    r = subprocess.run([sys.executable, "-I", viewer, rec, "--at", f"{sec / 2:.2f}", "--white", str(white),
                        "--peak", str(peak), "--width", str(width or 100000), "-o", out],
                       capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"hdr_view failed, recording kept: {rec}\n{r.stderr.strip()[-300:]}")
    os.remove(rec)
    stats = [l for l in r.stdout.splitlines() if l.startswith("nits")]
    return out, stats[0] if stats else ""


def clip_frames(path, sec, every, out_dir, width, white, peak, keep):
    """Review frames from a PQ recording via hdr_view.py, then delete the recording unless keep."""
    if not wait_closed(path):
        sys.exit(f"recording still busy, kept: {path}")
    os.makedirs(out_dir, exist_ok=True)
    viewer = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hdr_view.py")
    base = os.path.splitext(os.path.basename(path))[0].replace(" ", "_")
    ok = True
    t = min(0.1, sec / 2)
    while t < sec:
        out = os.path.join(out_dir, f"{base}_t{t:05.1f}.png")
        r = subprocess.run([sys.executable, "-I", viewer, path, "--at", f"{t:.2f}", "--white", str(white),
                            "--peak", str(peak), "--width", str(width), "-o", out], capture_output=True, text=True)
        stats = [l for l in r.stdout.splitlines() if l.startswith("nits")]
        print(f"t={t:5.1f}s {out} | {stats[0] if stats else r.stderr.strip()[-200:]}", flush=True)
        ok = ok and r.returncode == 0
        t += every
    if keep or not ok:
        print("recording kept" + ("" if ok else " (a frame failed)"))
    else:
        os.remove(path)
        print("recording deleted")


def shot(obs, source, width, path, fmt=None):
    path = os.path.abspath(path)
    fmt = fmt or os.path.splitext(path)[1][1:].lower() or "png"
    data = {"sourceName": source, "imageFormat": fmt, "imageFilePath": path}
    if width:
        data["imageWidth"] = width
    t = time.time()
    obs.req("SaveSourceScreenshot", data)
    return path, time.time() - t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd")
    ap.add_argument("args", nargs="*")
    ap.add_argument("-s", "--source", default="Game Capture")
    ap.add_argument("-w", "--width", type=int, default=0, help="0 = full size")
    ap.add_argument("-o", "--out")
    ap.add_argument("-d", "--dir", default="captures")
    ap.add_argument("--frames", type=float, default=0, help="clip: extract a review frame every N s")
    ap.add_argument("--keep", action="store_true", help="clip: keep the recording after extracting")
    ap.add_argument("--nits", action="store_true",
                    help="shot/series: also record 1 s and write a PQ-decoded _view.png with exact nits")
    ap.add_argument("--pq", action="store_true", help=argparse.SUPPRESS)  # removed 2026-12-04: explains why
    ap.add_argument("--white", type=float, default=300, help="clip/--nits: nits shown as SDR white (OBS SDR white level)")
    ap.add_argument("--peak", type=float, default=1000, help="clip/--nits: display peak nits")
    a = ap.parse_args()
    if a.pq:
        sys.exit(PQ_GONE)
    obs = OBS(password=os.environ.get("OBS_WS_PASSWORD") or config_password())
    stamp = lambda: time.strftime("%Y%m%d_%H%M%S") + f"_{int(time.time() * 1000) % 1000:03d}"

    if a.cmd == "info":
        print(json.dumps({k: obs.req(k) for k in ("GetVersion", "GetVideoSettings", "GetRecordDirectory",
                                                     "GetRecordStatus", "GetCurrentProgramScene")}, indent=1))
        print(json.dumps(obs.req("GetInputList"), indent=1))
    elif a.cmd == "shot":
        p, dt = shot(obs, a.source, a.width, a.out or os.path.join(a.dir, f"obs_{stamp()}.png"))
        print(f"{p}  ({dt * 1000:.0f} ms)")
        if a.nits:
            v, stats = nits_view(obs, p, a.width, a.white, a.peak)
            print(f"{v}  {stats}")
    elif a.cmd == "series":
        every, count = float(a.args[0]), int(a.args[1])
        os.makedirs(a.dir, exist_ok=True)
        t0 = time.time()
        for i in range(count):
            p, dt = shot(obs, a.source, a.width, os.path.join(a.dir, f"obs_{stamp()}.png"))
            print(f"{i + 1}/{count} {p} ({dt * 1000:.0f} ms)", flush=True)
            if a.nits:
                v, stats = nits_view(obs, p, a.width, a.white, a.peak)
                print(f"    {v}  {stats}", flush=True)
            time.sleep(max(0, t0 + (i + 1) * every - time.time()))
    elif a.cmd == "rec":
        sub = (a.args or ["status"])[0]
        r = obs.req({"start": "StartRecord", "stop": "StopRecord", "status": "GetRecordStatus"}[sub])
        print(json.dumps(r))
    elif a.cmd == "clip":
        sec = float(a.args[0])
        obs.req("StartRecord")
        time.sleep(sec)
        path = obs.req("StopRecord").get("outputPath")
        print(path, flush=True)
        if a.frames:
            clip_frames(path, sec, a.frames, a.dir, a.width or 1280, a.white, a.peak, a.keep)
    elif a.cmd == "raw":
        print(json.dumps(obs.req(a.args[0], json.loads(a.args[1]) if len(a.args) > 1 else None), indent=1))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
