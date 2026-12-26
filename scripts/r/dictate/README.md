# Dictate

Local speech-to-text using `transcribe.cpp`.

Streaming-capable models are transcribed while recording, minimizing the wait
after the shortcut is released. Audio frames pass through a worker queue so
inference never blocks microphone capture. Batch transcription is used only
for models that do not support streaming.

```bash
cd scripts/r/dictate
uv sync
uv run dictate.py
```

- `Ctrl+Space`: start or stop recording
- `Escape`: cancel the active recording
- `Ctrl+C`: quit

Select a model with `DICTATE_MODEL`. Parakeet remains the default:

```bash
DICTATE_MODEL=parakeet uv run dictate.py  # English; default
DICTATE_MODEL=qwen uv run dictate.py      # Chinese + English
```

Hotkeys are disabled while a window whose class appears in
`IGNORED_WINDOW_CLASSES` is focused. The default list contains Remmina so its
keyboard grab sends the keys only to the remote machine.

Dictate and the [Qwen3-ASR server](../ai/qwen3_asr/qwen3_asr_server.py) share
the local file `scripts/r/dictate/.config/dictionary.txt`. Git ignores this folder. Create the folder and file
if missing and add one word or phrase per line. Changes apply
on the next transcription without restarting. Blank lines and `#` comments are
ignored. An empty list disables correction.

The server also sends the list to Qwen as vocabulary hints during recognition.
Hints can help with names and multilingual speech but do not guarantee a match.

Both apps correct transcripts after recognition using spelling distance, English
Soundex, and groups of up to three words (`Charge B` -> `ChargeBee`). It keeps
punctuation and case patterns. Fuzzy matching uses only ASCII letters and numbers.
It can change valid words, so keep the list focused on distinctive terms.

A small click-through status pill appears at the bottom center, showing animated
audio bars while listening and pulsing dots while transcribing. It stays hidden
while idle and never takes focus from your current application.

The first use of a model downloads its quantized Q8 GGUF published by Handy to
the operating system's user cache. NeMo and PyTorch are not used.

Linux needs PortAudio, `xdotool`, and an X11 session; macOS needs Accessibility
and Microphone permissions. Windows may also request Microphone permission.
