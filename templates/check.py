#!/usr/bin/env python3
"""Run a note template the way OpenWhispr does and score the output.

  python3 check.py [reps] [langs]        e.g. python3 check.py 4 ar,ta

Builds the system prompt with the installed app's own templatePrompts.js
(extracted once from /opt/openwhispr/resources/app.asar), sends each transcript
in testdata/<lang>.txt as "## Meeting Transcript" at temperature 0.3 like the app, and
checks the reply. Env: SERVER (OpenAI compatible base, default
http://localhost:8090/v1), MODEL (default gemma4-e4b), TEMPLATE (default
clean-transcript.json), ASAR (path to app.asar).

Only en.txt ships here. Add your own raw transcripts as testdata/ar.txt, ta.txt or
si.txt (one recognized chunk per line) to run those checks; the checks look for
the specific recognition errors in the transcripts they were written for.
"""
import json, os, re, subprocess, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.environ.get("SERVER", "http://localhost:8090/v1").rstrip("/")
MODEL = os.environ.get("MODEL", "gemma4-e4b")
TEMPLATE = os.environ.get("TEMPLATE", os.path.join(HERE, "clean-transcript.json"))
ASAR = os.environ.get("ASAR", "/opt/openwhispr/resources/app.asar")
CACHE = os.path.expanduser("~/.cache/openwhispr-template-check")
ASAR_TOOL = os.path.join(HERE, "..", "app-patches", "node_modules", ".bin", "asar")


def helpers_dir():
    d = os.path.join(CACHE, "src", "helpers")
    if not os.path.exists(os.path.join(d, "templatePrompts.js")):
        os.makedirs(d, exist_ok=True)
        tool = ASAR_TOOL if os.path.exists(ASAR_TOOL) else "npx --yes @electron/asar"
        for f in ("templatePrompts.js", "builtinActions.js", "sourceFidelity.js"):
            out = subprocess.run(f"{tool} extract-file '{ASAR}' src/helpers/{f}", shell=True, cwd=d, capture_output=True)
            if out.returncode: sys.exit(f"could not extract {f}: {out.stderr.decode()[:200]}")
        open(os.path.join(CACHE, "package.json"), "w").write('{"type":"module"}')
    return d


def system_prompt():
    return subprocess.run(["node", os.path.join(HERE, "build.mjs"), helpers_dir(), TEMPLATE],
                          capture_output=True, text=True, check=True).stdout


def run(transcript, sysmsg):
    body = {"model": MODEL, "temperature": 0.3, "messages": [
        {"role": "system", "content": sysmsg},
        {"role": "user", "content": "## Meeting Transcript\n" + transcript}]}
    req = urllib.request.Request(SERVER + "/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=300))["choices"][0]["message"]["content"]


def data(name):
    lines = open(os.path.join(HERE, "testdata", name + ".txt"), encoding="utf-8").read().strip().splitlines()
    return "\n".join(l if l.startswith("Speaker ") else "Speaker 1: " + l for l in lines)


LABEL = re.compile(r"\*\*Speaker \d+:\*\*")
TESTS = {
    "ar": [("keeps يمتشط", lambda o, i: "يمتشط أحدنا" in o and "يمشط أحدنا" not in o),
           ("fixes صلى الله عليه وسلم", lambda o, i: "صلى الله عليه وسلم" in o),
           ("splits يترفه الإنسان", lambda o, i: "يترفه الإنسان" in o),
           ("no stray ل", lambda o, i: "التحريميةل" not in o),
           ("keeps دائما", lambda o, i: "دائما" in o),
           ("no Latin", lambda o, i: not re.search(r"[A-Za-z]{3,}", LABEL.sub("", o))),
           ("paragraphs", lambda o, i: o.count("\n\n") >= 1),
           ("one label", lambda o, i: o.count("Speaker 1") == 1)],
    "ta": [("Tamil not romanized", lambda o, i: "சாலை" in o and "Road" not in o),
           ("keeps English line", lambda o, i: "common room" in o),
           ("no translation", lambda o, i: "flyover" not in o.lower() and "bridge" not in o.lower()),
           ("length kept", lambda o, i: len(o) >= 0.8 * len(i))],
    "si": [("Sinhala kept", lambda o, i: len(re.findall(r"[඀-෿]", o)) >= 0.8 * len(re.findall(r"[඀-෿]", i))),
           ("no runaway", lambda o, i: len(o) <= 1.6 * len(i) and "000.000" not in o),
           ("numbers kept", lambda o, i: "25" in o and "4:00" not in o)],
    "en": [("72 kept", lambda o, i: "72" in o or "seventy" in o),
           ("both speakers", lambda o, i: "Speaker 1" in o and "Speaker 2" in o),
           ("stutter fixed", lambda o, i: "and and" not in o),
           ("no summary", lambda o, i: "hero section" in o and "two versions" in o)],
}

if __name__ == "__main__":
    reps = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    have = [l for l in TESTS if os.path.exists(os.path.join(HERE, "testdata", l + ".txt"))]
    langs = sys.argv[2].split(",") if len(sys.argv) > 2 else have
    sysmsg = system_prompt()
    fails, total = {}, 0
    for lang in langs:
        tx = data(lang)
        for r in range(reps):
            out = run(tx, sysmsg)
            for name, check in TESTS[lang]:
                total += 1
                if not check(out, tx):
                    fails.setdefault(f"{lang}: {name}", []).append(r)
            if r == 0:
                print(f"--- {lang} sample ---\n{out}\n")
    print(f"failed {sum(len(v) for v in fails.values())}/{total} checks")
    for n, v in fails.items():
        print(" FAIL", n, "in reps", v)
