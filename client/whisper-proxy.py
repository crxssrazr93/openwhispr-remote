#!/usr/bin/env python3
"""Stand-in for OpenWhispr's bundled whisper.cpp `whisper-server`.

OpenWhispr's Local Whisper path (Note Recording meetings, and any local Whisper
dictation) spawns `whisper-server --host H --port P ...` and POSTs 5 s WAV chunks
to /inference. This script takes that place: it listens on the same host/port and
forwards /inference to a remote CrispASR model behind llama-swap
(REMOTE_URL/upstream/REMOTE_MODEL/inference).

If the remote is disabled or unreachable at startup, it execs the real binary
(<wrapped path>.real) with the original arguments, so OpenWhispr still works
offline on the laptop's own GPU.

Config: ~/.config/openwhispr-remote.env (KEY=VALUE lines)
  ENABLED=1
  REMOTE_URL=http://192.168.1.50:8090
  REMOTE_MODEL=auto
  TIMEOUT=180
"""
import os
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONF_PATH = os.path.expanduser("~/.config/openwhispr-remote.env")
LOG_PATH = os.path.expanduser("~/.cache/openwhispr-remote.log")


def log(msg):
    try:
        with open(LOG_PATH, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {msg}\n")
    except OSError:
        pass


def load_conf():
    conf = {"ENABLED": "1", "REMOTE_URL": "", "REMOTE_MODEL": "auto", "TIMEOUT": "180"}
    try:
        with open(CONF_PATH) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    conf[k.strip()] = v.strip().strip("'\"")
    except OSError:
        pass
    return conf


def arg_value(args, flag, default):
    if flag in args:
        i = args.index(flag)
        if i + 1 < len(args):
            return args[i + 1]
    return default


def run_real(real, args, reason):
    log(f"fallback to real binary ({reason}): {real}")
    os.execv(real, [real] + args)


def remote_alive(base):
    try:
        with urllib.request.urlopen(base + "/health", timeout=2) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError):
        return False


def main():
    argv = sys.argv[1:]
    if len(argv) < 2 or argv[0] != "--real":
        sys.exit("usage: whisper-proxy.py --real <real-binary> [whisper-server args]")
    real, args = argv[1], argv[2:]

    conf = load_conf()
    base = conf["REMOTE_URL"].rstrip("/")
    if conf["ENABLED"] != "1" or not base:
        run_real(real, args, "disabled")
    if not remote_alive(base):
        run_real(real, args, f"{base} unreachable")

    host = arg_value(args, "--host", "127.0.0.1")
    port = int(arg_value(args, "--port", "8178"))
    target = f"{base}/upstream/{conf['REMOTE_MODEL']}/inference"
    timeout = float(conf["TIMEOUT"])
    save_dir = os.path.expanduser(conf.get("SAVE_DIR", ""))
    if save_dir:
        os.makedirs(save_dir, exist_ok=True)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send(self, code, body, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # OpenWhispr health checks poll GET /
            self._send(200, b'{"status":"ok"}')

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.path.rstrip("/") == "/load":
                return self._send(200, b'{"status":"ok"}')
            if self.path.rstrip("/") != "/inference":
                return self._send(404, b'{"error":"not found"}')
            t0 = time.time()
            req = urllib.request.Request(
                target,
                data=body,
                method="POST",
                headers={"Content-Type": self.headers.get("Content-Type", "")},
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    data, code = r.read(), r.status
            except urllib.error.HTTPError as e:
                data, code = e.read(), e.code
            except (urllib.error.URLError, OSError) as e:
                log(f"inference error after {time.time() - t0:.2f}s: {e}")
                return self._send(502, b'{"error":"remote transcription failed"}')
            log(f"inference {code} {len(body)}B in {time.time() - t0:.2f}s")
            if save_dir:  # keep the request and reply so chunks can be replayed against other models
                stem = os.path.join(save_dir, f"{time.strftime('%Y%m%d-%H%M%S')}-{int(t0 * 1000) % 1000:03d}")
                try:
                    with open(stem + ".req", "wb") as f:
                        f.write(self.headers.get("Content-Type", "").encode() + b"\n" + body)
                    with open(stem + ".json", "wb") as f:
                        f.write(data)
                except OSError as e:
                    log(f"save failed: {e}")
            self._send(code, data)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    log(f"proxy {host}:{port} -> {target}")
    server.serve_forever()


if __name__ == "__main__":
    main()
