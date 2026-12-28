import os
import time
import uuid
import wave
import threading

import numpy as np
from fastapi import APIRouter, Body, HTTPException
from faster_whisper import WhisperModel
from faster_whisper.vad import VadOptions, get_speech_timestamps

RATE = 16000
LIVE_MODEL_SIZE = os.getenv("LIVE_MODEL", "small")
PAUSE_SECONDS = 0.6      # a pause this long ends a phrase
MAX_PHRASE_SECONDS = 12  # show text at least this often during non-stop speech
IDLE_LIMIT = 3600        # forget abandoned sessions after 1 hour


def create_live_router(upload_dir, device, compute_type,
                       transcribe_audio, save_transcript_files, log_job):
    router = APIRouter(prefix="/live")
    sessions = {}
    model_lock = threading.Lock()
    live_model = None

    def get_model():
        nonlocal live_model
        with model_lock:
            if live_model is None:
                print(f"Loading live model '{LIVE_MODEL_SIZE}'...")
                live_model = WhisperModel(LIVE_MODEL_SIZE, device=device,
                                          compute_type=compute_type)
            return live_model

    def get_session(session_id):
        session = sessions.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Live session not found")
        session["seen"] = time.time()
        return session

    def to_float(pcm: bytes):
        return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0

    def phrase_text(audio):
        segments, _ = get_model().transcribe(
            audio,
            task="translate",  # same as uploads: output is English
            beam_size=1,
            temperature=0.0,
            vad_filter=True,
            condition_on_previous_text=False,
        )
        return " ".join(s.text.strip() for s in segments if s.text.strip())

    def take_phrase(session, flush=False):
        """Return the text of the next finished phrase, or "" if not ready."""
        pending = bytes(session["pending"])
        audio = to_float(pending)
        if len(audio) < RATE:
            return ""

        speech = get_speech_timestamps(audio, VadOptions(
            threshold=0.3, min_silence_duration_ms=300, speech_pad_ms=200))
        if not speech:
            # Silence only: keep the last half second in case a word is starting
            del session["pending"][:-RATE]
            return ""

        paused = len(audio) - speech[-1]["end"] >= PAUSE_SECONDS * RATE
        too_long = len(audio) >= MAX_PHRASE_SECONDS * RATE
        if not (paused or too_long or flush):
            return ""

        cut = len(audio)
        if not paused and not flush and len(speech) > 1:
            cut = speech[-2]["end"]  # cut at an earlier gap, not mid-word

        text = phrase_text(audio[:cut])
        del session["pending"][:cut * 2]  # 2 bytes per sample
        return text

    # These are plain "def" routes on purpose: FastAPI runs them in a thread,
    # so transcription does not freeze the rest of the server.
    @router.post("/start")
    def start():
        try:
            get_model()
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Could not load live model: {e}")

        now = time.time()
        for old_id, old in list(sessions.items()):
            if now - old["seen"] > IDLE_LIMIT:
                sessions.pop(old_id, None)

        session_id = str(uuid.uuid4())
        sessions[session_id] = {
            "audio": bytearray(),    # everything, for the final pass
            "pending": bytearray(),  # not yet shown in the live preview
            "lock": threading.Lock(),
            "seen": now,
        }
        return {"session_id": session_id}

    @router.post("/{session_id}/chunk")
    def chunk(session_id: str,
              pcm: bytes = Body(..., media_type="application/octet-stream")):
        session = get_session(session_id)
        if len(pcm) % 2:
            raise HTTPException(status_code=400, detail="Invalid audio data")
        with session["lock"]:
            session["audio"].extend(pcm)
            session["pending"].extend(pcm)
            try:
                text = take_phrase(session)
            except Exception as e:
                # The audio is already stored, so the final transcript is safe
                print(f"Live preview error: {e}")
                text = ""
        return {"text": text}

    @router.post("/{session_id}/stop")
    def stop(session_id: str):
        session = get_session(session_id)
        with session["lock"]:
            if not session["audio"]:
                sessions.pop(session_id, None)
                raise HTTPException(status_code=422, detail="No audio was recorded")

            audio_path = os.path.join(upload_dir, f"{session_id}.wav")
            try:
                with wave.open(audio_path, "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(RATE)
                    w.writeframes(bytes(session["audio"]))

                segments, language, lang_prob = transcribe_audio(audio_path)
                if not segments:
                    sessions.pop(session_id, None)
                    raise HTTPException(status_code=422, detail="No speech detected")

                txt_path, srt_path = save_transcript_files(session_id, segments, language)
                log_job(session_id, "live-recording", language, len(segments), txt_path, srt_path)
                sessions.pop(session_id, None)
            except HTTPException:
                raise
            except Exception as e:
                # Session is kept so the person can press the button and retry
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                if os.path.exists(audio_path):
                    os.remove(audio_path)

        return {
            "job_id": session_id,
            "detected_language": language,
            "language_confidence": round(lang_prob, 2),
            "output_language": "English (translated)",
            "total_segments": len(segments),
            "transcript": " ".join(s["text"] for s in segments),
            "segments": segments,
            "download_txt": f"/download/{session_id}/txt",
            "download_srt": f"/download/{session_id}/srt",
        }

    return router
