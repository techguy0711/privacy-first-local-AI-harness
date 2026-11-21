"""
title: Delete voice recordings
description: Deletes each voice recording and its transcript as soon as Open WebUI has transcribed it, and the audio and text Open WebUI saves for each spoken reply a minute after it is played. Installed and kept active by scripts/stack.sh.
"""
# Open WebUI event function: stack.sh stores this file in Open WebUI's database,
# and Open WebUI runs it in its own process (it is not imported by the gateway).
import asyncio
import re
import time
import uuid
from pathlib import Path

from open_webui.config import CACHE_DIR

RECORDINGS = Path(CACHE_DIR) / 'audio' / 'transcriptions'
# Files a failed transcription left behind (it publishes no event): no
# transcription runs this long, so these are no longer in use.
STALE_SECONDS = 3600
# Open WebUI saves each spoken reply as <sha256>.mp3 plus <sha256>.json (the
# request, with the reply's text), publishes this event, then sends the MP3
# within a second, and speaks a reply again from scratch if its files are
# gone. So each reply's files are deleted a minute after its event, on Open
# WebUI's event loop, and every event also deletes any older ones.
SPEECH = Path(CACHE_DIR) / 'audio' / 'speech'
SPEECH_SECONDS = 60


class Event:
    def event(self, event: dict) -> None:
        subject = str((event.get('subject') or {}).get('id'))
        if event.get('event') == 'audio.transcription_requested':
            try:
                # Open WebUI names every file of a recording after its UUID:
                # <id>.wav, <id>.mp3, <id>.json, <id>_compressed…, <id>_chunk_…
                recording = str(uuid.UUID(subject))
            except ValueError:
                recording = None
            cutoff = time.time() - STALE_SECONDS
            self.delete(RECORDINGS, lambda p: (recording and p.name.startswith(recording)) or p.stat().st_mtime < cutoff)
        elif event.get('event') == 'audio.speech_requested':
            playing = subject if re.fullmatch(r'[0-9a-f]{64}', subject) else None
            cutoff = time.time() - SPEECH_SECONDS
            self.delete(SPEECH, lambda p: p.name.split('.')[0] != playing and p.stat().st_mtime < cutoff)
            if playing:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:  # not inside Open WebUI's event loop
                    return
                loop.call_later(SPEECH_SECONDS, self.delete, SPEECH, lambda p: p.name.split('.')[0] == playing)

    @staticmethod
    def delete(folder, chosen):
        for path in folder.glob('*'):
            try:
                if path.is_file() and chosen(path):
                    path.unlink()
            except FileNotFoundError:
                pass
