"""Spoken replies for Open WebUI: Kyutai's Pocket TTS behind the three
OpenAI-style routes that Open WebUI's "openai" speech engine calls. Listens on
127.0.0.1 only, reads only the pinned files setup.sh downloaded (TTS_DIR), and
makes no outbound connection. Nothing it is asked to say is written to disk or
logged. It is its own process, not part of Open WebUI's or the gateway's:
importing pocket_tts sets torch to one thread for the whole process."""
import asyncio
import copy
import hmac
import io
import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from services.config import LOOPBACK, TTS_MODEL, TTS_VOICE, Settings

log = logging.getLogger('tts')
FILES = Path('languages') / 'english'
MAX_INPUT = 4096  # characters per request, as OpenAI's speech API
MAX_BODY = 65536


def strings(node):
    if isinstance(node, dict):
        for value in node.values():
            yield from strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from strings(value)
    elif isinstance(node, str):
        yield node


def local_config(config, model_dir):
    """Pocket TTS's own English config, pointed at the pinned files. As
    shipped, it first asks Hugging Face for Kyutai's gated voice-cloning
    weights and falls back to these only after that fails. Any file the config
    still names remotely (a new one in a later version) stops the load instead
    of being downloaded."""
    config = copy.deepcopy(config)
    files = Path(model_dir) / FILES
    config['weights_path'] = str(files / 'model.safetensors')
    config.pop('weights_path_without_voice_cloning', None)
    config['flow_lm']['lookup_table']['tokenizer_path'] = str(files / 'tokenizer.json')
    remote = [s for s in strings(config) if s.startswith(('hf://', 'http://', 'https://'))]
    if remote:
        raise ValueError(f'Pocket TTS config names files that are not local: {remote}')
    return config


class PocketTTS:
    """Loaded on the first spoken reply (about 1 GB of memory) and kept until
    the service stops. One Pocket TTS model generates one reply at a time, so
    requests take turns."""

    def __init__(self, model_dir):
        self.dir = Path(model_dir)
        self.lock = threading.Lock()
        self.model = None
        self.states = {}

    def voices(self):
        return sorted(p.stem for p in (self.dir / FILES / 'embeddings').glob('*.safetensors'))

    def load(self):
        # torch and pocket_tts load here, not at startup: the service stays
        # small until someone has a reply read aloud.
        import yaml
        from pocket_tts import TTSModel
        from pocket_tts.utils.config import CONFIGS_DIR
        config = local_config(yaml.safe_load((CONFIGS_DIR / 'english.yaml').read_text()), self.dir)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'english.yaml'
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            return TTSModel.load_model(config=path)

    def speak(self, text, voice):
        """MP3 bytes, which Open WebUI saves and plays as they are (no ffmpeg)."""
        import soundfile
        with self.lock:
            if self.model is None:
                self.model = self.load()
            if voice not in self.states:
                self.states[voice] = self.model.get_state_for_audio_prompt(
                    self.dir / FILES / 'embeddings' / f'{voice}.safetensors')
            audio = self.model.generate_audio(self.states[voice], text)
            rate = self.model.sample_rate
        out = io.BytesIO()
        soundfile.write(out, audio.flatten().numpy(), rate, format='MP3')
        return out.getvalue()


def create_app(cfg=None, speaker=None):
    cfg = cfg or Settings.read()
    if not cfg.service_key:
        raise RuntimeError('GATEWAY_SERVICE_KEY is empty; run ./scripts/setup.sh')
    speaker = speaker or PocketTTS(os.environ['TTS_DIR'])
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get('/health')
    async def health():
        voices = speaker.voices()
        return {'model': TTS_MODEL, 'voices': len(voices), 'default_voice': TTS_VOICE if TTS_VOICE in voices else None,
                'loaded': speaker.model is not None}

    # Open WebUI asks for these two without a key; they hold no user data.
    @app.get('/v1/audio/models')
    async def models():
        return {'models': [{'id': TTS_MODEL}]}

    @app.get('/v1/audio/voices')
    async def voices():
        return {'voices': [{'id': v, 'name': v.replace('_', ' ').title()} for v in speaker.voices()]}

    @app.post('/v1/audio/speech')
    async def speech(request: Request):
        # Bytes: compare_digest raises TypeError (a 500) on non-ASCII str.
        if not hmac.compare_digest(request.headers.get('authorization', '').encode(),
                                   ('Bearer ' + cfg.service_key).encode()):
            raise HTTPException(401, 'A valid service key is required')
        body = await request.body()
        if len(body) > MAX_BODY:
            raise HTTPException(413, 'Request too large')
        try:
            payload = json.loads(body)
        except ValueError:
            raise HTTPException(400, 'The body must be JSON') from None
        if not isinstance(payload, dict):
            raise HTTPException(400, 'The body must be a JSON object')
        text = payload.get('input')
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(400, 'input must be nonempty text')
        if len(text) > MAX_INPUT:
            raise HTTPException(400, f'input is limited to {MAX_INPUT} characters')
        if payload.get('model', TTS_MODEL) != TTS_MODEL:
            raise HTTPException(400, f'The only model is {TTS_MODEL}')
        voice = payload.get('voice') or TTS_VOICE
        available = speaker.voices()
        if voice not in available:
            raise HTTPException(400, f'Unknown voice; choose one of: {", ".join(available)}')
        try:
            audio = await asyncio.to_thread(speaker.speak, text.strip(), voice)
        except Exception as exc:
            # The type only: an exception's message could quote the text.
            log.error('Speech failed (voice %s): %s', voice, type(exc).__name__)
            raise HTTPException(503, 'Speech failed; see logs/tts.log') from None
        return Response(audio, media_type='audio/mpeg')

    return app


if __name__ == '__main__':
    import uvicorn
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(levelname)s %(message)s')
    port = int(urlparse(Settings.read().tts).port)
    # 127.0.0.1 only: Open WebUI, on the same machine, is the only client.
    uvicorn.Server(uvicorn.Config(create_app, factory=True, host=LOOPBACK, port=port, access_log=False)).run()
