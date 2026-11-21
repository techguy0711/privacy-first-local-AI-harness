import unittest

import httpx
from services.config import Settings
from services.tts import MAX_INPUT, create_app, local_config

KEY = {'authorization': 'Bearer test-service'}
# The parts of Pocket TTS's english.yaml that name files.
ENGLISH = {
    'weights_path': 'hf://kyutai/pocket-tts/languages/english/model.safetensors@db04f0e',
    'weights_path_without_voice_cloning': 'hf://kyutai/pocket-tts-without-voice-cloning/languages/english/model.safetensors@a7056f5',
    'default_temperature': 0.3,
    'flow_lm': {'lookup_table': {'dim': 1024, 'tokenizer': 'tokenizers',
                                 'tokenizer_path': 'hf://kyutai/pocket-tts-without-voice-cloning/languages/english/tokenizer.json@00eac05'}},
    'mimi': {'sample_rate': 24000},
}


class FakeSpeaker:
    model = None

    def __init__(self):
        self.calls = []

    def voices(self):
        return ['alba', 'bill_boerst']

    def speak(self, text, voice):
        self.calls.append((text, voice))
        return b'ID3 fake mp3'


class TTSTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.speaker = FakeSpeaker()
        app = create_app(Settings.read({'GATEWAY_SERVICE_KEY': 'test-service'}), self.speaker)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')
        self.addAsyncCleanup(self.client.aclose)

    async def speak(self, body, headers=KEY):
        return await self.client.post('/v1/audio/speech', json=body, headers=headers)

    async def test_speech_needs_the_service_key(self):
        for headers in ({}, {'authorization': 'Bearer wrong'}, {'authorization': 'Bearer tëst'.encode()}):
            self.assertEqual((await self.speak({'input': 'Hi'}, headers)).status_code, 401)
        self.assertEqual(self.speaker.calls, [])

    async def test_speech_returns_mp3_in_the_default_voice(self):
        response = await self.speak({'model': 'pocket-tts', 'input': '  The build passed.  '})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-type'], 'audio/mpeg')
        self.assertEqual(response.content, b'ID3 fake mp3')
        self.assertEqual(self.speaker.calls, [('The build passed.', 'alba')])

    async def test_speech_in_the_voice_a_user_picked(self):
        await self.speak({'input': 'Hi', 'voice': 'bill_boerst', 'speed': 1.2})
        self.assertEqual(self.speaker.calls, [('Hi', 'bill_boerst')])

    async def test_refuses_voices_that_are_not_installed(self):
        for voice in ('cosette', '../embeddings/alba', 'alba.safetensors'):
            self.assertEqual((await self.speak({'input': 'Hi', 'voice': voice})).status_code, 400)
        self.assertEqual(self.speaker.calls, [])

    async def test_refuses_bad_requests(self):
        for body in ({'input': ''}, {'input': '   '}, {'input': 7}, {}, {'input': 'x' * (MAX_INPUT + 1)},
                     {'input': 'Hi', 'model': 'tts-1'}, ['Hi']):
            self.assertEqual((await self.speak(body)).status_code, 400, body)
        response = await self.client.post('/v1/audio/speech', content=b'not json', headers=KEY)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.speaker.calls, [])

    async def test_a_failure_is_a_503_without_the_text(self):
        def broken(text, voice):
            raise RuntimeError(f'cannot say {text}')
        self.speaker.speak = broken
        with self.assertLogs('tts', 'ERROR') as logs:
            response = await self.speak({'input': 'private words'})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('private words', response.text + ''.join(logs.output))

    async def test_lists_voices_and_model_without_a_key(self):
        voices = (await self.client.get('/v1/audio/voices')).json()
        self.assertEqual(voices, {'voices': [{'id': 'alba', 'name': 'Alba'}, {'id': 'bill_boerst', 'name': 'Bill Boerst'}]})
        self.assertEqual((await self.client.get('/v1/audio/models')).json(), {'models': [{'id': 'pocket-tts'}]})
        health = (await self.client.get('/health')).json()
        self.assertEqual(health, {'model': 'pocket-tts', 'voices': 2, 'default_voice': 'alba', 'loaded': False})

    def test_will_not_start_without_a_service_key(self):
        with self.assertRaises(RuntimeError):
            create_app(Settings.read({}), FakeSpeaker())


class LocalConfigTests(unittest.TestCase):
    def test_points_at_the_pinned_files_only(self):
        config = local_config(ENGLISH, '/data/tts')
        self.assertEqual(config['weights_path'], '/data/tts/languages/english/model.safetensors')
        self.assertNotIn('weights_path_without_voice_cloning', config)
        self.assertEqual(config['flow_lm']['lookup_table']['tokenizer_path'], '/data/tts/languages/english/tokenizer.json')
        self.assertEqual(config['mimi'], ENGLISH['mimi'])
        self.assertTrue(ENGLISH['weights_path'].startswith('hf://'))  # the package's copy is left as it was

    def test_refuses_any_other_remote_file(self):
        for extra in ({'mimi': {'weights_path': 'hf://kyutai/other/codec.safetensors'}},
                      {'voices': ['https://example.test/voice.wav']}):
            with self.assertRaises(ValueError):
                local_config({**ENGLISH, **extra}, '/data/tts')


class TTSConfigTests(unittest.TestCase):
    def test_port_default_and_override(self):
        self.assertEqual(Settings.read({}).tts, 'http://127.0.0.1:8788')
        shell = Settings.read({'TTS_PORT': '9000'}).shell()
        self.assertIn('TTS_BASE_URL=http://127.0.0.1:9000', shell)
        self.assertIn('TTS_MODEL=pocket-tts', shell)
        self.assertIn('TTS_VOICE=alba', shell)
        with self.assertRaises(ValueError):
            Settings.read({'TTS_PORT': '0'})


if __name__ == '__main__':
    unittest.main()
