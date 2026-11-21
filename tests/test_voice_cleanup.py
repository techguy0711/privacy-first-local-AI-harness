import asyncio
import os
import sys
import tempfile
import time
import types
import unittest
import uuid
from pathlib import Path
from unittest import mock

SOURCE = Path(__file__).resolve().parents[1] / 'services' / 'voice_cleanup.py'


class VoiceCleanupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / 'audio' / 'transcriptions'
        self.dir.mkdir(parents=True)
        self.speech = Path(tmp.name) / 'audio' / 'speech'
        self.speech.mkdir(parents=True)
        # Loaded the way Open WebUI loads a function: exec'd, with its CACHE_DIR.
        config = types.SimpleNamespace(CACHE_DIR=tmp.name)
        with mock.patch.dict(sys.modules, {'open_webui': types.ModuleType('open_webui'), 'open_webui.config': config}):
            self.module = {}
            exec(SOURCE.read_text(), self.module)
        self.handler = self.module['Event']()

    def files(self, *names, age=0, folder=None):
        for name in names:
            path = (folder or self.dir) / name
            path.write_bytes(b'audio')
            if age:
                os.utime(path, (time.time() - age, time.time() - age))

    def left(self, folder=None):
        return sorted(p.name for p in (folder or self.dir).iterdir())

    def test_deletes_the_transcribed_recording_only(self):
        done, busy = str(uuid.uuid4()), str(uuid.uuid4())
        self.files(f'{done}.wav', f'{done}.mp3', f'{done}.json', f'{done}_compressed_chunk_0.json', f'{busy}.wav')
        self.handler.event({'event': 'audio.transcription_requested', 'subject': {'type': 'audio', 'id': done}})
        self.assertEqual(self.left(), [f'{busy}.wav'])

    def test_deletes_files_failed_transcriptions_left(self):
        failed, busy = str(uuid.uuid4()), str(uuid.uuid4())
        self.files(f'{failed}.wav', f'{failed}.mp3', age=7200)
        self.files(f'{busy}.wav')
        self.handler.event({'event': 'audio.transcription_requested', 'subject': {'id': str(uuid.uuid4())}})
        self.assertEqual(self.left(), [f'{busy}.wav'])

    def test_ignores_other_events_and_ids_that_are_not_uuids(self):
        rec = str(uuid.uuid4())
        self.files(f'{rec}.wav')
        for event in ({'event': 'chat.created', 'subject': {'id': rec}},
                      {'event': 'audio.transcription_requested', 'subject': {'id': ''}},
                      {'event': 'audio.transcription_requested', 'subject': {'id': '../x'}},
                      {'event': 'audio.transcription_requested'}):
            self.handler.event(event)
        self.assertEqual(self.left(), [f'{rec}.wav'])

    def test_deletes_spoken_replies_once_played(self):
        playing, played, fresh = 'a' * 64, 'b' * 64, 'c' * 64
        self.files(f'{playing}.mp3', f'{playing}.json', f'{played}.mp3', f'{played}.json', age=600, folder=self.speech)
        self.files(f'{fresh}.mp3', f'{fresh}.json', folder=self.speech)
        self.handler.event({'event': 'audio.speech_requested', 'subject': {'type': 'audio', 'id': playing}})
        # The reply being sent stays (its event comes first), and so does one
        # saved moments ago for another paragraph or user.
        self.assertEqual(self.left(self.speech), [f'{playing}.json', f'{playing}.mp3', f'{fresh}.json', f'{fresh}.mp3'])

    def test_deletes_a_played_reply_a_minute_later_without_another_event(self):
        async def session():
            playing, other = 'e' * 64, 'f' * 64
            self.files(f'{playing}.mp3', f'{playing}.json', f'{other}.mp3', folder=self.speech)
            self.module['SPEECH_SECONDS'] = 0.05
            self.handler.event({'event': 'audio.speech_requested', 'subject': {'id': playing}})
            self.assertEqual(len(self.left(self.speech)), 3)  # still being sent
            await asyncio.sleep(0.2)
            return self.left(self.speech)
        # Open WebUI runs event functions on its event loop.
        self.assertEqual(asyncio.run(session()), ['f' * 64 + '.mp3'])

    def test_each_event_cleans_only_its_own_folder(self):
        rec, reply = str(uuid.uuid4()), 'd' * 64
        self.files(f'{rec}.wav', age=7200)
        self.files(f'{reply}.mp3', age=7200, folder=self.speech)
        self.handler.event({'event': 'audio.speech_requested', 'subject': {'id': '../x'}})
        self.assertEqual((self.left(), self.left(self.speech)), ([f'{rec}.wav'], []))
        self.files(f'{reply}.mp3', age=7200, folder=self.speech)
        self.handler.event({'event': 'audio.transcription_requested', 'subject': {'id': str(uuid.uuid4())}})
        self.assertEqual((self.left(), self.left(self.speech)), ([], [f'{reply}.mp3']))


if __name__ == '__main__':
    unittest.main()
