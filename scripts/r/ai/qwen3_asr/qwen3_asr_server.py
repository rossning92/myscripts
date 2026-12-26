"""Serve Qwen3-ASR on GPU when available, with automatic CPU fallback."""

import os
import subprocess
from threading import Lock

import numpy as np
import transcribe_cpp
import uvicorn
from fastapi import FastAPI, Form, HTTPException, Response, UploadFile

from dictate.dictionary import apply_custom_dictionary, load_custom_dictionary
from dictate.model_cache import get_model

app = FastAPI()
lock = Lock()


def decode_audio(file: UploadFile) -> np.ndarray:
    decoded = subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-protocol_whitelist", "pipe",
            "-i", "pipe:0", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1",
        ],
        stdin=file.file,
        capture_output=True,
    )
    if decoded.returncode or not decoded.stdout:
        raise HTTPException(400, "Could not decode audio")
    return np.frombuffer(decoded.stdout, dtype=np.float32)


@app.post("/v1/audio/transcriptions")
def transcribe(
    file: UploadFile,
    language: str | None = Form(None),
    response_format: str = Form("json"),
):
    if response_format not in ("json", "text"):
        raise HTTPException(400, "Use json or text for response_format")
    if language and language not in recognizer.capabilities.languages:
        raise HTTPException(400, f"Unsupported language: {language}")

    with lock:
        samples = decode_audio(file)
        words = load_custom_dictionary()
        text = session.run(samples, language=language, vocabulary=words).text.strip()
    text = apply_custom_dictionary(text, words)
    if response_format == "text":
        return Response(text, media_type="text/plain")
    return {"text": text}


if __name__ == "__main__":
    with (
        transcribe_cpp.Model(get_model("qwen")) as recognizer,
        recognizer.session() as session,
    ):
        uvicorn.run(
            app,
            host="127.0.0.1",
            port=int(os.getenv("QWEN_ASR_PORT", "8000")),
            ws="none",
        )
