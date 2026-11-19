# openwhispr-remote

Run every [OpenWhispr](https://github.com/OpenWhispr/openwhispr) feature on a GPU box on your network instead of the laptop: dictation, cleanup, the voice assistant, chat, file transcription, and Note Recording (meetings). It handles meetings that mix languages (tested with English, Tamil, Sinhala and Arabic) without telling it the language.

```
laptop (OpenWhispr)                         GPU box, port 8090 (llama-swap "speech-swap")
  dictation, uploads  ── OpenAI API ──────▶  auto ── router: OmniASR on every chunk,
  Note Recording      ── wrapper ─────────▶         English redone on Cohere
  cleanup, agent,     ── OpenAI API ──────▶  cohere      (CrispASR, English)
  chat, notes                                omniasr     (CrispASR, 1600+ languages)
                                             gemma4-e4b  (llama.cpp, every text job)
```

## What is here

| Folder | What it does |
|---|---|
| `server/` | llama-swap config, the language router, a GPU memory guard, model download script, systemd unit |
| `client/` | Wrapper that sends Note Recording audio to the server (OpenWhispr 1.12 has no Self-Hosted option for meetings yet) |
| `app-patches/` | Applies upstream PRs [#3123](https://github.com/OpenWhispr/openwhispr/pull/3123) and [#3124](https://github.com/OpenWhispr/openwhispr/pull/3124) to the installed app, so meeting audio is cut at pauses instead of every 5 seconds mid word |
| `templates/` | A "Clean transcript" note template, an installer for it, and a harness that tests templates with the app's exact prompt |
| `BENCHMARKS.md` | Measurements behind the choices below |

## How the router works

OpenWhispr sends meeting audio in short chunks, and a meeting can switch language between chunks. Language ID on audio proved unreliable for this (a small Whisper model labelled Tamil chunks as English), so the router decides from the text instead:

1. Every chunk goes to OmniASR, which covers 1600+ languages.
2. If the text is in Latin script and fastText says it is English, the chunk is transcribed again on Cohere, which is much better at English.
3. Output that mixes unrelated scripts in one chunk (noise, music) is dropped.
4. Known OmniASR slips are repaired: digits stuck inside words, and (when `PREFER_SCRIPTS=TAMIL` is set) Tamil that drifted into Malayalam, Telugu or Kannada letters, mapped back by Unicode block offset.

The router also answers `response_format=srt`, which the patched app uses for per sentence timestamps.

## Requirements

* **Server:** Linux, NVIDIA GPU with 12 GB (all four models resident use about 8 to 9 GB), [llama-swap](https://github.com/mostlygeek/llama-swap), a CUDA build of [CrispASR](https://github.com/CrispStrobe/CrispASR) and of [llama.cpp](https://github.com/ggml-org/llama.cpp), `uv`, and the `hf` CLI.
* **Client:** OpenWhispr 1.12 on Linux. The wrapper and app patch are written for the Arch package (`/opt/openwhispr`); other installs need the paths in `client/install.sh` and `app-patches/apply.sh` changed.

## Server setup

1. Put CrispASR in `~/speech-serve/crispasr-bin/` and llama.cpp in `~/speech-serve/llama-cpp/`, then edit the paths at the top of `server/speech-swap.yaml` (replace `/home/USER`).
2. Copy `server/router/`, `server/gpu-guard.sh` and `server/speech-swap.yaml` to `~/speech-serve/`.
3. Run `server/download-models.sh` (about 10 GB). It also creates the router's Python venv.
4. Install the unit: `cp server/speech-swap.service ~/.config/systemd/user/ && systemctl --user enable --now speech-swap`.
5. Allow port 8090 from your LAN only, and check: `curl http://<server>:8090/v1/models`.

The OmniASR 3B GGUF used here is published at [crxssrazr93/omniASR-CTC-3B-v2-GGUF](https://huggingface.co/crxssrazr93/omniASR-CTC-3B-v2-GGUF); no other GGUF of that model existed.

`gpu-guard.sh` runs before each model starts. If another GPU service shares the card, set `GPU_GUARD_EVICT_HEALTH` and `GPU_GUARD_EVICT_UNIT` so the guard can stop it while it sits idle instead of letting the model fail to load.

## Client setup

**App settings** (Settings, then Speech to Text and Language Model). For each item, choose Self-Hosted, use `http://<server>:8090/v1` as the URL, and pick the model shown:

| Setting | Model |
|---|---|
| Dictation | `cohere` for English only, `auto` for any language |
| File upload transcription | `auto` |
| Dictation Cleanup, Voice Assistant, Chat, Note Formatting, Translation | `gemma4-e4b` |
| Note Recording | Local, OpenAI tab, any Whisper model (the wrapper below takes over) |

**Note Recording wrapper:**

```
cp client/openwhispr-remote.env.example ~/.config/openwhispr-remote.env   # set REMOTE_URL
./client/install.sh            # wraps the user Whisper binaries
sudo ./client/install.sh       # also the packaged one in /opt
```

Restart OpenWhispr. If the server is unreachable, the wrapper runs the real local binary, so meetings still transcribe offline. Set `SAVE_DIR` in the env file to keep every chunk and reply for debugging. To reapply after OpenWhispr updates, set the path in `client/openwhispr-remote.hook` and copy it to `/etc/pacman.d/hooks/`.

OpenWhispr drops meeting lines in languages that are not in your spoken languages list, so add every language you speak there.

**Pause based meeting chunks** (optional, recommended):

```
cd app-patches && npm i --prefix . @electron/asar@3.2.17
./apply.sh --check && sudo ./apply.sh        # sudo ./apply.sh --restore to undo
```

The patch is skipped automatically once an OpenWhispr release contains it. The hook in this folder reapplies it after updates.

**Clean transcript template:** `python3 templates/install-template.py`, then restart OpenWhispr. It returns the whole transcript with recognition errors fixed, in the language that was spoken, instead of a summary. Run it from the arrow next to a note's summary, or set it as the default template.

## Notes

* Templates run inside OpenWhispr's own note taking prompt. That prompt made the model translate an Arabic note into English and expand a Sinhala number into a runaway string until the template overrode it explicitly. Test template changes with `templates/check.py`, which builds the app's real prompt; a hand written prompt passed while the app failed.
* Remove the wrapper once OpenWhispr supports Self-Hosted for Note Recording (upstream PR [#1337](https://github.com/OpenWhispr/openwhispr/pull/1337)): `sudo ./client/install.sh --uninstall`.

## License

MIT. `app-patches/0001-pr3123-3124-meeting-pause-chunking.diff` is taken from OpenWhispr pull requests and stays under OpenWhispr's MIT license.
