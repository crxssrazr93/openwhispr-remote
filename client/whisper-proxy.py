#!/usr/bin/env python3
"""Stand-in for OpenWhispr's bundled whisper.cpp `whisper-server`. # check-clients: allow

OpenWhispr's Local Whisper path (Note Recording meetings, and any local Whisper
dictation) spawns `whisper-server --host H --port P ...` and POSTs 5 s WAV chunks # check-clients: allow
to /inference. This script takes that place: it listens on the same host/port and
sends each chunk to the speech router behind llama-swap, the current chunk route:

    POST REMOTE_URL/v1/audio/transcriptions   model=auto  response_format=json  word_timestamps=1

The router detects the language itself (omniASR for most languages, cohere for English)
and repairs the script. The proxy sends no language and no model other than `auto`
(only a REMOTE_MODEL you set on purpose). It never asks for verbose_json, because that
skips the script repair. It reads the detected language from the reply's `language`
(then the X-Detected-Language header, then the script of the text), writes it to the log,
and answers OpenWhispr in whisper.cpp's shape: {"text": "...", "segments": [{start, end, text}]}, with
the language added as `language` and as a header.

If the remote is disabled or unreachable at startup, it execs the real binary
(<wrapped path>.real) with the original arguments, so OpenWhispr still works
offline on the laptop's own GPU.

Config: ~/.config/openwhispr-remote.env (KEY=VALUE lines)
  ENABLED=1
  REMOTE_URL=http://192.168.1.50:8090
  REMOTE_MODEL=auto
  TIMEOUT=180
"""
import email
import email.policy
import json
import os
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONF_PATH = os.path.expanduser("~/.config/openwhispr-remote.env")
LOG_PATH = os.path.expanduser("~/.cache/openwhispr-remote.log")

SCRIPT_LANG = {"TAMIL": "ta", "SINHALA": "si", "TELUGU": "te", "KANNADA": "kn", "MALAYALAM": "ml", "GUJARATI": "gu",
               "GURMUKHI": "pa", "THAI": "th", "HEBREW": "he", "GREEK": "el", "HANGUL": "ko", "DEVANAGARI": "hi",
               "BENGALI": "bn", "ARABIC": "ar", "CYRILLIC": "ru", "CJK": "zh"}
SHARED_SCRIPTS = {"ARABIC", "CYRILLIC", "DEVANAGARI", "BENGALI", "CJK"}


def log(msg):
    try:
        with open(LOG_PATH, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {msg}\n")
    except OSError:
        pass


def lang_code(value):
    c = str(value or "").strip().lower().replace("_", "-").split("-")[0]
    return "" if c in ("other", "und", "unknown", "auto", "none", "null") else c


def script_language(text):
    runs = {}
    for ch in text or "":
        if ch.isalpha():
            s = unicodedata.name(ch, "?").split()[0]
            runs[s] = runs.get(s, 0) + 1
    if "HIRAGANA" in runs or "KATAKANA" in runs:
        return "ja", False
    other = {s: n for s, n in runs.items() if s != "LATIN"}
    if not other:
        return "", False
    script = max(other, key=other.get)
    lang = SCRIPT_LANG.get(script, "")
    return lang, script in SHARED_SCRIPTS or not lang


def detect_language(reply, headers=None):
    """(code, unsure): the reply's `language`, then the X-Detected-Language header, then the script of the text."""
    reply = reply if isinstance(reply, dict) else {}
    lang = lang_code(reply.get("language"))
    unsure = bool(reply.get("language_unsure")) if lang else False
    if not lang and headers is not None:
        lang = lang_code(headers.get("X-Detected-Language"))
    if not lang:
        lang, unsure = script_language(reply.get("text") or "")
    return lang or "und", bool(unsure and lang)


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
        with urllib.request.urlopen(base + "/health", timeout=2) as r:   # llama-swap's own health route
            return r.status == 200
    except (urllib.error.URLError, OSError):
        return False


def chunk_file(content_type, body):
    """(filename, content type, bytes) of the `file` part of whisper.cpp's multipart request, or None."""
    msg = email.message_from_bytes(
        b"Content-Type: " + content_type.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + body,
        policy=email.policy.default)
    for part in msg.iter_parts():
        if part.get_param("name", header="content-disposition") == "file":
            return part.get_filename() or "chunk.wav", part.get_content_type(), part.get_payload(decode=True)
    return None


def segments_from(reply, gap=0.45):
    """whisper.cpp style segments ({start, end, text}, seconds from the chunk start) from the router's text and words.
    A pause of `gap` seconds or more starts a new segment."""
    text = (reply.get("text") or "").strip()
    words = [w for w in reply.get("words") or [] if isinstance(w, dict) and str(w.get("word", w.get("text", ""))).strip()]
    if not text:
        return []
    if not words:
        return [{"start": 0.0, "end": 0.0, "text": text}]
    groups = [[words[0]]]
    for w in words[1:]:
        if float(w.get("start", 0)) - float(groups[-1][-1].get("end", 0)) >= gap:
            groups.append([w])
        else:
            groups[-1].append(w)
    return [{"start": round(float(g[0].get("start", 0)), 3), "end": round(float(g[-1].get("end", 0)), 3),
             "text": " ".join(str(w.get("word", w.get("text", ""))).strip() for w in g)} for g in groups]


def router_request(url, model, filename, ctype, audio):
    """The chunk route of the speech router: OpenAI style, model, response_format json and word times."""
    boundary = f"----OW{uuid.uuid4().hex}"
    parts = []
    for k, v in (("model", model), ("response_format", "json"), ("word_timestamps", "1")):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                 f"Content-Type: {ctype}\r\n\r\n".encode())
    parts.append(audio)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return urllib.request.Request(url, data=b"".join(parts), method="POST",
                                  headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})


def main():
    argv = sys.argv[1:]
    if len(argv) < 2 or argv[0] != "--real":
        sys.exit("usage: whisper-proxy.py --real <real-binary> [whisper-server args]")  # check-clients: allow
    real, args = argv[1], argv[2:]

    conf = load_conf()
    base = conf["REMOTE_URL"].rstrip("/")
    if conf["ENABLED"] != "1" or not base:
        run_real(real, args, "disabled")
    if not remote_alive(base):
        run_real(real, args, f"{base} unreachable")

    host = arg_value(args, "--host", "127.0.0.1")
    port = int(arg_value(args, "--port", "8178"))
    target = f"{base}/v1/audio/transcriptions"
    model = conf["REMOTE_MODEL"] or "auto"
    timeout = float(conf["TIMEOUT"])
    save_dir = os.path.expanduser(conf.get("SAVE_DIR", ""))
    if save_dir:
        os.makedirs(save_dir, exist_ok=True)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send(self, code, body, ctype="application/json", extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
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
            chunk = chunk_file(self.headers.get("Content-Type", ""), body)
            if chunk is None:
                return self._send(400, b'{"error":"no file part"}')
            req = router_request(target, model, *chunk)
            headers = {}
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    data, code, headers = r.read(), r.status, r.headers
            except urllib.error.HTTPError as e:
                data, code = e.read(), e.code
            except (urllib.error.URLError, OSError) as e:
                log(f"transcription error after {time.time() - t0:.2f}s: {e}")
                return self._send(502, b'{"error":"remote transcription failed"}')
            try:
                reply = json.loads(data)
            except ValueError:
                reply = {}
            lang, unsure = detect_language(reply, headers) if code == 200 else ("und", False)
            log(f"transcription {code} {len(body)}B in {time.time() - t0:.2f}s language={lang}{' unsure' if unsure else ''}")
            if save_dir:  # keep the request and reply so chunks can be replayed
                stem = os.path.join(save_dir, f"{time.strftime('%Y%m%d-%H%M%S')}-{int(t0 * 1000) % 1000:03d}")
                try:
                    with open(stem + ".req", "wb") as f:
                        f.write(self.headers.get("Content-Type", "").encode() + b"\n" + body)
                    with open(stem + f".{lang}.json", "wb") as f:
                        f.write(data)
                except OSError as e:
                    log(f"save failed: {e}")
            if code != 200:
                return self._send(code, data)
            # whisper.cpp's answer: text and segments; the detected language goes in a header and in `language`
            answer = {"text": reply.get("text", ""), "segments": segments_from(reply), "language": lang}
            self._send(200, json.dumps(answer, ensure_ascii=False).encode(), extra={"X-Detected-Language": lang})

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    log(f"proxy {host}:{port} -> {target} (model {model})")
    server.serve_forever()


if __name__ == "__main__":
    main()
