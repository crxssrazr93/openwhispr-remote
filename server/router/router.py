#!/usr/bin/env python3
"""speech-router: language-routing front for llama-swap (llama-swap model id "auto").

ROUTE=script (default): every chunk goes to OTHER_MODEL (omniasr, 1600+ languages, no hint
needed). Latin-script output is checked with fastText text language ID; only English is redone
on EN_MODEL (cohere, better English), so French, Malay, Tagalog... keep omniasr's text. Output
mixing a non-Indic script (Arabic, CJK, ...) with other scripts is dropped as music/noise;
Japanese kana+kanji and drift between Indian scripts are kept. omniasr text is repaired:
spurious digits inside Indic words are removed, and a chunk written in a script confusable
with a PREFER_SCRIPTS one (Malayalam/Telugu/Kannada for Tamil) is mapped onto it unless the
last 90 s show that script is really being spoken. ROUTE=lid keeps the old faster-whisper # check-clients: allow
tiny language-ID routing (it sent Tamil 5 s chunks to cohere: empty or English-letter output).
Whisper large-v3 is not used for transcription: it writes Sinhala as gibberish (82% CER). # check-clients: allow

Endpoints: POST /v1/audio/transcriptions (OpenAI), POST /inference (whisper.cpp,
used by the OpenWhispr meeting wrapper), GET /health.
"""
import io, json, os, sys, time, urllib.error, urllib.request, uuid
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SWAP = os.environ.get("SWAP_URL", "http://127.0.0.1:8090")
EN_MODEL = os.environ.get("EN_MODEL", "cohere")
OTHER_MODEL = os.environ.get("OTHER_MODEL", "omniasr")
LID_MODEL = os.environ.get("LID_MODEL", "tiny")
# ROUTE=script (default): transcribe every chunk with OTHER_MODEL (omniasr, any language, no
# hint needed), then redo it on EN_MODEL only when the text came out in Latin script.
# ROUTE=lid: the old faster-whisper language-ID routing (sent Tamil chunks to cohere, which # check-clients: allow
# returned nothing or English-letter gibberish on 5 s meeting chunks).
ROUTE = os.environ.get("ROUTE", "script")
LATIN_MIN = float(os.environ.get("LATIN_MIN", "0.6"))
# Garbled English (omniasr mishearing English that follows other speech) reads as an unsure
# guess at some other language ("Ini osomantestalsinaselo ne nide SAR." -> id 0.25), while real
# French, Indonesian or Tagalog score 0.79 and up. Below UNSURE_MAX, ask EN_MODEL too and take its
# text when that reads as English at EN_ACCEPT or better with at least 3 words.
UNSURE_MAX = float(os.environ.get("UNSURE_MAX", "0.6"))
EN_ACCEPT = float(os.environ.get("EN_ACCEPT", "0.8"))
PORT = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8099

import unicodedata
from faster_whisper.audio import decode_audio # check-clients: allow
lid = None
if ROUTE == "lid":
    from faster_whisper import WhisperModel # check-clients: allow
    lid = WhisperModel(LID_MODEL, device="cuda", compute_type="float16")


def latin_share(text):
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    return sum(unicodedata.name(c, "").startswith("LATIN") for c in letters) / len(letters)


INDIC = {"DEVANAGARI", "BENGALI", "GURMUKHI", "GUJARATI", "ORIYA", "TAMIL", "TELUGU",
         "KANNADA", "MALAYALAM", "SINHALA"}


# Japanese mixes kana and kanji in every sentence, Korean can carry hanja: one group each way.
EAST_ASIAN = {"CJK", "HIRAGANA", "KATAKANA", "KATAKANA-HIRAGANA", "HALFWIDTH", "HANGUL"}


def script_of(c):
    if not (c.isalpha() or unicodedata.category(c).startswith("M")):
        return None
    n = unicodedata.name(c, "?").split()[0]
    return "EAST_ASIAN" if n in EAST_ASIAN else n


# Text language ID on Latin-script output: only English goes to EN_MODEL; French, Malay,
# Tagalog, Swahili... keep omniasr's text (cohere would force them into English-ish words).
TEXT_LID = os.environ.get("TEXT_LID", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "models", "lid", "lid.176.ftz"))
ftlid = None
if TEXT_LID and os.path.exists(TEXT_LID):
    import fasttext
    fasttext.FastText.eprint = lambda *a: None
    ftlid = fasttext.load_model(TEXT_LID)


def text_lang(text):
    """('en', p) style guess for Latin text; very short text counts as English."""
    if ftlid is None or len(text.split()) < 3:
        return "en", 1.0
    p, label = ftlid.f.predict(text.replace("\n", " "), 1, 0.0, "strict")[0]
    return label.replace("__label__", ""), p


def noise(text):
    """True for music/noise salad: a non-Latin, non-Indic script (Arabic, CJK, ...) mixed with
    other scripts. Drift between Indian scripts (omniasr 3B sometimes slides from Tamil into
    Malayalam or Sinhala mid-sentence) is real speech and is kept."""
    seen = {script_of(c) for c in text} - {None, "LATIN"}
    foreign = seen - INDIC
    return bool(foreign) and len(seen) >= 2


# ---- omniasr text repairs -------------------------------------------------------------
def _indic(c):
    return script_of(c) in INDIC


def fix_digits(text):
    """omniasr 3B sometimes emits a digit in place of an Indic consonant ("மூப்பன6ர்",
    "4ான்ு"). A digit run is spurious when a vowel sign/virama follows it (no real number
    takes one) or when Indic letters sit directly on both sides. "24ක්", "1,977" survive."""
    out, i, n = [], 0, len(text)
    while i < n:
        if text[i].isdigit():
            j = i
            while j < n and text[j].isdigit():
                j += 1
            before = text[i - 1] if i else ""
            after = text[j] if j < n else ""
            mark_after = bool(after) and unicodedata.category(after) in ("Mn", "Mc")
            sandwiched = bool(before) and bool(after) and _indic(before) and _indic(after)
            if not (mark_after or sandwiched):
                out.append(text[i:j])
            i = j
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


# Whole chunks sometimes come out in a neighbouring South Indian script (Tamil speech written
# in Malayalam/Telugu/Kannada letters). PREFER_SCRIPTS lists the user's scripts; a chunk in
# a confusable script is mapped onto the preferred one unless the recent chunks show that
# script is really being spoken.
PREFER_SCRIPTS = [x for x in os.environ.get("PREFER_SCRIPTS", "").split(",") if x]
BRAHMIC_BASE = {"TAMIL": 0x0B80, "TELUGU": 0x0C00, "KANNADA": 0x0C80, "MALAYALAM": 0x0D00}
CONFUSABLE = {"TAMIL": {"MALAYALAM", "TELUGU", "KANNADA"}}
CHILLU_TO_TAMIL = {"\u0D7A": "ண்", "\u0D7B": "ன்", "\u0D7C": "ர்", "\u0D7D": "ல்", "\u0D7E": "ள்", "\u0D7F": "க்",
                   "\u0D02": "ம்", "\u0D54": "ம்", "\u0D55": "ய்", "\u0D56": "ழ்"}
_recent = []   # (time, dominant script) of recent omniasr chunks


def dominant(text):
    count = {}
    for c in text:
        sc = script_of(c)
        if sc and sc != "LATIN":
            count[sc] = count.get(sc, 0) + 1
    return max(count, key=count.get) if count else None


def fix_script(text):
    now = time.time()
    _recent[:] = [(t, sc) for t, sc in _recent if now - t < 90][-8:]
    dom = dominant(text)
    present = {script_of(c) for c in text} - {None}
    for pref in PREFER_SCRIPTS:
        for src in CONFUSABLE.get(pref, ()):
            if src not in present or sum(sc == src for _, sc in _recent) >= 3:
                continue
            base_from, base_to = BRAHMIC_BASE[src], BRAHMIC_BASE[pref]
            out = []
            for c in text:
                if src == "MALAYALAM" and pref == "TAMIL" and c in CHILLU_TO_TAMIL:
                    out.append(CHILLU_TO_TAMIL[c]); continue
                if script_of(c) == src:
                    m = chr(ord(c) - base_from + base_to)
                    out.append(m if unicodedata.name(m, None) else c)
                else:
                    out.append(c)
            text = "".join(out)
            if dom == src:
                dom = pref
    if dom:
        _recent.append((now, dom))
    return text


def repair(text):
    return fix_digits(fix_script(text))


def srt_time(ms):
    ms = int(ms); h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); sec, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"


def to_srt(segments):
    """segments: [{t0, t1 (ms), text}] -> SRT body (empty string when nothing was said)."""
    out, n = [], 0
    for sg in segments:
        t = (sg.get("text") or "").strip()
        if not t:
            continue
        n += 1
        # leading space like whisper.cpp: OpenWhispr joins segment texts with ""
        out.append(f"{n}\n{srt_time(sg.get('t0', 0))} --> {srt_time(sg.get('t1', 0))}\n {t}\n")
    return "\n".join(out)


SENT_END = set(".?!।॥。？！")


def sentence_segments(j):
    """Timed sentence segments from a CrispASR JSON reply. Uses token times when the backend
    gives them (cohere); otherwise splits each segment's text at sentence ends and shares its
    time span out by length (omniasr returns one span per request)."""
    out = []
    for sg in j.get("segments") or []:
        t0, t1 = sg.get("t0", 0), sg.get("t1", 0)
        toks = sg.get("tokens") or []
        if toks:
            cur, start = "", None
            for tk in toks:
                tt = tk.get("text", "")
                if start is None and tt.strip():
                    start = tk.get("t0", t0)
                cur += tt
                if tt.strip() and tt.strip()[-1] in SENT_END:
                    out.append({"t0": start or t0, "t1": tk.get("t1", t1), "text": cur.strip()}); cur, start = "", None
            if cur.strip():
                out.append({"t0": start or t0, "t1": t1, "text": cur.strip()})
            continue
        text = (sg.get("text") or "").strip()
        parts, cur = [], ""
        for c in text:
            cur += c
            if c in SENT_END:
                parts.append(cur.strip()); cur = ""
        if cur.strip():
            parts.append(cur.strip())
        total = sum(len(x) for x in parts) or 1
        pos = t0
        for x in parts:
            end = pos + (t1 - t0) * len(x) / total
            out.append({"t0": int(pos), "t1": int(end), "text": x}); pos = end
    return out


def probe(fields, file, model=OTHER_MODEL):
    """Transcribe with `model` (OTHER_MODEL by default) as JSON; returns (text, raw_json_bytes)."""
    f = [(k, v) for k, v in fields if k not in ("model", "language", "response_format")]
    f.append(("response_format", "json"))
    ct, body = build_multipart(f, file)
    req = urllib.request.Request(f"{SWAP}/upstream/{model}/inference", data=body, method="POST",
                                 headers={"Content-Type": ct})
    with urllib.request.urlopen(req, timeout=600) as r:
        raw = r.read()
    return (json.loads(raw).get("text") or "").strip(), raw


def second_opinion_is_english(fields, file, tl, tp):
    """True when EN_MODEL's transcript of an unsure non-English chunk reads as English."""
    try:
        etext, _ = probe(fields, file, EN_MODEL)
    except Exception as e:
        log(f"second opinion {EN_MODEL} failed: {e}")
        return False
    el, ep = text_lang(etext) if etext else ("", 0.0)
    ok = el == "en" and ep >= EN_ACCEPT and len(etext.split()) >= 3
    log(f"unsure {tl}:{tp:.2f}, {EN_MODEL} says {el}:{ep:.2f} -> {'take ' + EN_MODEL if ok else 'keep ' + OTHER_MODEL}")
    return ok


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def parse_multipart(ctype, body):
    msg = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body)
    fields, file = [], None
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        fname = part.get_filename()
        data = part.get_payload(decode=True) or b""
        if fname is not None:
            file = (name, fname, part.get_content_type(), data)
        else:
            fields.append((name, data.decode("utf-8", "replace")))
    return fields, file


def build_multipart(fields, file):
    b = uuid.uuid4().hex
    out = io.BytesIO()
    for k, v in fields:
        out.write(f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    name, fname, ctype, data = file
    out.write(f"--{b}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{fname}\"\r\nContent-Type: {ctype}\r\n\r\n".encode())
    out.write(data + f"\r\n--{b}--\r\n".encode())
    return f"multipart/form-data; boundary={b}", out.getvalue()


def detect(audio_bytes):
    audio = decode_audio(io.BytesIO(audio_bytes), sampling_rate=16000)[: 16000 * 30]
    lang, prob, _ = lid.detect_language(audio)
    return lang, prob


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def send(self, code, body, ctype="application/json", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send(200, b'{"status":"ok"}')

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/")
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        ctype = self.headers.get("Content-Type", "")
        if path not in ("/v1/audio/transcriptions", "/inference"):
            return self.send(404, b'{"error":"not found"}')
        t0 = time.time()
        try:
            fields, file = parse_multipart(ctype, body)
            if not file:
                return self.send(400, b'{"error":"missing file"}')
            if ROUTE == "lid":
                lang, prob = detect(file[3])
        except Exception as e:
            log(f"bad request: {e}")
            return self.send(400, json.dumps({"error": f"cannot read audio: {e}"}).encode())
        if ROUTE == "lid":
            target = EN_MODEL if lang == "en" else OTHER_MODEL
        else:
            try:
                text, raw = probe(fields, file)
            except Exception as e:
                log(f"probe {OTHER_MODEL} failed: {e}")
                text, raw = "", None
            if noise(text):  # e.g. Tamil+Arabic or Arabic+CJK: music/noise, not speech
                log(f"{path} dropped mixed-script output {text[:40]!r}")
                if dict(fields).get("response_format") == "srt":
                    return self.send(200, b"", "application/x-subrip", {"X-Routed-Model": "dropped"})
                return self.send(200, b'{"text": ""}', "application/json", {"X-Routed-Model": "dropped"})
            prob = latin_share(text)
            # empty probe -> let EN_MODEL try (quiet English); Latin text -> EN_MODEL; else keep
            lang = "en" if (not text or prob >= LATIN_MIN) else "other"
            if lang == "en" and text:
                tl, tp = text_lang(text)
                if tl != "en":
                    lang = tl
                    if tp < UNSURE_MAX and second_opinion_is_english(fields, file, tl, tp):
                        lang = "en"
            target = EN_MODEL if lang == "en" else OTHER_MODEL
            want = dict(fields).get("response_format", "json")
            if target == OTHER_MODEL and raw is not None and want == "srt":
                j = json.loads(raw)
                j["segments"] = [{**sg, "text": repair(sg.get("text", ""))} for sg in (j.get("segments") or [])]
                segs = sentence_segments(j)
                log(f"{path} script latin={prob:.2f} -> {target} (probe reused, srt) total={time.time()-t0:.2f}s")
                return self.send(200, to_srt(segs).encode(), "application/x-subrip",
                                 {"X-Detected-Language": lang, "X-Routed-Model": target})
            if target == OTHER_MODEL and raw is not None and want == "json":
                fixed = repair(text)
                if fixed != text or path != "/inference":
                    j = json.loads(raw)
                    j["text"] = fixed
                    if j.get("segments"):
                        j["segments"] = [{**j["segments"][0], "text": fixed}] if len(j["segments"]) == 1 else \
                            [{**sg, "text": repair(sg.get("text", ""))} for sg in j["segments"]]
                        for sg in j["segments"]:
                            sg.pop("tokens", None)
                    raw = json.dumps(j, ensure_ascii=False).encode() if path == "/inference" else \
                        json.dumps({"text": fixed}, ensure_ascii=False).encode()
                log(f"{path} script latin={prob:.2f} -> {target} (probe reused) total={time.time()-t0:.2f}s")
                return self.send(200, raw, "application/json", {"X-Detected-Language": lang, "X-Routed-Model": target})
        t_lid = time.time() - t0
        # model field -> target; drop a language hint that disagrees with detection
        fields = [(k, v) for k, v in fields if k not in ("model", "language")]
        if path == "/v1/audio/transcriptions":
            fields.append(("model", target))
            url = f"{SWAP}/v1/audio/transcriptions"
        else:
            url = f"{SWAP}/upstream/{target}/inference"
        want_srt = path == "/inference" and dict(fields).get("response_format") == "srt"
        if want_srt:
            fields = [(k, v) for k, v in fields if k != "response_format"] + [("response_format", "json")]
        nctype, nbody = build_multipart(fields, file)
        req = urllib.request.Request(url, data=nbody, method="POST", headers={"Content-Type": nctype})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                data, code, rct = r.read(), r.status, r.headers.get("Content-Type", "application/json")
        except urllib.error.HTTPError as e:
            data, code, rct = e.read(), e.code, "application/json"
        except Exception as e:
            log(f"upstream {target} failed: {e}")
            return self.send(502, json.dumps({"error": f"upstream {target} failed"}).encode())
        if want_srt and code == 200:
            try:
                data, rct = to_srt(sentence_segments(json.loads(data))).encode(), "application/x-subrip"
            except Exception as e:
                log(f"srt conversion failed: {e}")
        log(f"{path} lang={lang} p={prob:.2f} -> {target} {code} lid={t_lid*1000:.0f}ms total={time.time()-t0:.2f}s")
        self.send(code, data, rct, {"X-Detected-Language": lang, "X-Routed-Model": target})

    def log_message(self, *a):
        pass


log(f"speech-router :{PORT} route={ROUTE} en->{EN_MODEL} other->{OTHER_MODEL}")
ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
