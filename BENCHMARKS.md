# Benchmarks

Measured in November 2026 on an RTX 3060 12 GB. ASR sets are FLEURS style, 25 clips per language, sent with no language hint (the way a mixed meeting arrives). CER is character error rate, WER word error rate; lower is better.

## Speech to text

| Setup | English WER | Tamil CER | Sinhala CER |
|---|---|---|---|
| Router (OmniASR 3B Q4_K, English on Cohere, repairs) | 2.6% | 12.0 to 12.3% | 26% |
| OmniASR 3B Q4_K alone | 2.8% | 13.6% | 26.0% |
| OmniASR 3B Q8_0 alone | same as Q4_K | same | same |

* The OmniASR 1B scored slightly better than the 3B on the clean set (Tamil 11.3%) but worse on real meeting audio, so the 3B is used.
* Cohere is far better at English than OmniASR (2.6% vs 8.5% WER on meeting audio), which is why English chunks are redone on it.
* A small Whisper language ID model in front of the router sent Tamil chunks to the English model; deciding from OmniASR's output script fixed that.
* OmniASR LLM 300M was rejected: CrispASR cannot condition it on a language, and it took 9 to 15 s per 5 s chunk.
* Latency once loaded: about 0.4 s per 5 s chunk. A cold model load costs 9 to 12 s.

### Masking scripts during decoding (tried, not used)

A CrispASR patch that masks Malayalam, Telugu and Kannada pieces during greedy CTC decoding:

| | Tamil CER | Deleted letters |
|---|---|---|
| No fix | 13.6% | |
| Masking during decoding | 12.4 to 12.8% | 96 |
| Router remap after decoding | 12.0% | 37 |

Masking turns the model's wrong script letter into a CTC blank, so the sound disappears. Remapping keeps the sound and only changes the script, so it wins.

## Text model

Gemma 4 E4B QAT (Q4_K_XL) against Qwen 3.5 4B (Q4_K_M), same prompts:

| Task | Gemma 4 E4B | Qwen 3.5 4B |
|---|---|---|
| Dictation cleanup, held out set | 49/54, 0.22 s | 51/54, 0.36 s |
| Dictation cleanup, tricky set | 48/54 | 45/54 |
| Voice agent | 25/30, 0.30 s | 25/30, 0.49 s |
| Translation | 33/36 | 28/36 |
| Chat | 22/24, 0.28 s | 21/24, 0.53 s |
| Meeting summary (mixed Tamil, Sinhala, English) | faithful | invented decisions and a figure |

Gemma now does every text job; one model also frees VRAM.

## Clean transcript template

Checked through OpenWhispr's own prompt builder at temperature 0.3 on Arabic, Tamil, Sinhala and English transcripts: 127 of 128 checks passed (one run kept an English stutter).
