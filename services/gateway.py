"""Single-process, bounded fair queue. No prompt logs or on-disk job store;
the optional audit log (GATEWAY_AUDIT_LOG) holds metadata only."""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import socket
import time
import uuid
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from logging.handlers import TimedRotatingFileHandler
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from services.config import ROOT, Settings

TERMINAL = {'completed', 'failed', 'cancelled', 'expired'}
# A running job's status carries the end of the reply written so far, enough
# for acp-bridge's loop check (it reads the last 4,000 characters).
PROGRESS_CHARS = 6000


def foreign_web_search(tool):
    """A web search tool an IDE offers that is not Brave-backed, such as
    Android Studio's Gemini web_search. Brave tools name Brave in their name
    (brave_web_search) or description (the Xcode agent's web_search)."""
    fn = tool.get('function') if isinstance(tool, dict) else None
    if not isinstance(fn, dict):
        return False
    name, desc = str(fn.get('name', '')).lower(), str(fn.get('description', '')).lower()
    web = 'search' in name and any(w in name for w in ('web', 'internet', 'google', 'bing'))
    return web and 'brave' not in name and 'brave' not in desc


def inline_image(part):
    """An image_url content part rebuilt as just its data URL, plus the image's
    decoded size. Only PNG, JPEG and WebP sent inline (data:image/...;base64)
    pass: the gateway never fetches a URL, and Ollama answers "invalid image
    input" for GIF and doesn't take image links either."""
    url = part.get('image_url')
    url = url.get('url') if isinstance(url, dict) else url
    head, _, data = url.partition(';base64,') if isinstance(url, str) else ('', '', '')
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        raw = b''
    known = raw.startswith((b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff')) or raw[:4] == b'RIFF' and raw[8:12] == b'WEBP'
    if head not in ('data:image/png', 'data:image/jpeg', 'data:image/jpg', 'data:image/webp') or not known:
        raise HTTPException(400, 'Images must be PNG, JPEG or WebP sent inline as data:image/...;base64 URLs; '
                                 'image links are not fetched')
    return {'type': 'image_url', 'image_url': {'url': url}}, len(raw)


class ClosingStreamingResponse(StreamingResponse):
    """Closes its generator however the response ends, so the generator's
    finally always ends the job. A client that hangs up while the response
    waits in send() cancels the response outside the generator, which then
    stayed suspended at its yield until a garbage collection freed it: the
    job ran on in Ollama to max_tokens, once for 6 minutes (2026-11-01)."""
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.body_iterator.aclose()


def audit_logger(path):
    """One JSON line per request and per finished job -- who, when, what,
    outcome -- never message content. '' turns it off. Rotated at midnight UTC;
    old files are left for the operator to archive or forward, never deleted."""
    log = logging.getLogger('gateway.audit')
    log.propagate = False
    for handler in list(log.handlers):
        log.removeHandler(handler)
        handler.close()
    if not path:
        return lambda **fields: None
    handler = TimedRotatingFileHandler(path, when='midnight', utc=True)
    handler.setFormatter(logging.Formatter('%(message)s'))
    log.addHandler(handler)
    log.setLevel(logging.INFO)

    def audit(**fields):
        ts = datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        log.info(json.dumps({'ts': ts, **fields}))
    return audit


@dataclass
class Job:
    id: str
    user: str
    body: dict
    kind: str
    fingerprint: str
    key: str | None
    created: float = field(default_factory=time.monotonic)
    started: float = 0
    finished: float = 0
    state: str = 'queued'
    result: dict | None = None
    error: str | None = None
    chunks: list = field(default_factory=list)
    size: int = 0
    task: asyncio.Task | None = None
    code: int = 200
    # Jobs submitted to /v1/jobs: streamed from the backend, with the reply so
    # far (text fragments by message field) in `partial` while it runs.
    progress: bool = False
    partial: dict | None = None


class Queue:
    def __init__(self, cfg, client, audit=None):
        self.cfg, self.client = cfg, client
        self.audit = audit or (lambda **fields: None)
        self.jobs = {}
        self.keys = {}
        self.users = OrderedDict()
        self.running = set()
        self.wakeup = asyncio.Event()
        self.last_user = None
        self.prompt = (ROOT / 'prompts/system.md').read_text()

    def prune(self):
        now = time.monotonic()
        for jid, j in list(self.jobs.items()):
            if j.state in TERMINAL and now - j.finished > self.cfg.retention:
                self.jobs.pop(jid)
                if j.key:
                    self.keys.pop((j.user, j.key), None)

    def submit(self, user, body, kind, key=None, progress=False):
        self.prune()
        fingerprint = hashlib.sha256(json.dumps([kind, body], sort_keys=True).encode()).hexdigest()
        if key:
            if len(key) > 128:
                raise HTTPException(400, 'Idempotency-Key is too long')
            old = self.keys.get((user, key))
            if old:
                j = self.jobs[old]
                if j.fingerprint != fingerprint:
                    raise HTTPException(409, 'Idempotency-Key already used with a different request')
                return j
        pending = [j for j in self.jobs.values() if j.state not in TERMINAL]
        if (sum(j.user == user for j in pending) >= self.cfg.per_user
                or sum(j.state == 'queued' for j in pending) >= self.cfg.waiting
                or len(self.jobs) >= self.cfg.max_jobs):
            raise HTTPException(429, 'Server busy: queue or per-user limit reached. Retry later.', headers={'Retry-After': '5'})
        j = Job(str(uuid.uuid4()), user, body, kind, fingerprint, key, progress=progress and kind == 'chat')
        self.jobs[j.id] = j
        if key:
            self.keys[user, key] = j.id
        self.users.setdefault(user, deque()).append(j.id)
        self.wakeup.set()
        return j

    def owned(self, jid, user):
        self.prune()
        j = self.jobs.get(jid)
        if j is None or j.user != user:
            raise HTTPException(404, 'Request not found or retention expired')
        return j

    def finish(self, j, state, error=None, code=200):
        first = j.state not in TERMINAL
        j.state, j.error, j.code, j.finished = state, error, code, time.monotonic()
        j.body = {}  # release source code as soon as the request ends
        j.partial = None
        if first:
            self.audit(event='job', job=j.id, user=j.user, kind=j.kind,
                       model=self.cfg.model if j.kind == 'chat' else 'nomic-embed-text', state=state, code=code,
                       wait_s=round((j.started or j.finished) - j.created, 1),
                       run_s=round(j.finished - j.started, 1) if j.started else 0)
        self.wakeup.set()

    def cancel(self, j):
        if j.state not in TERMINAL:
            if j.task:
                j.task.cancel()
            self.finish(j, 'cancelled', 'Request cancelled', 409)

    def forget(self, j):
        """End a standard request once its response is sent. Only a request
        with an Idempotency-Key can fetch its result again, so the rest free
        their QUEUE_MAX_JOBS slot at once: Open WebUI embeds a document one
        chunk per request, and retained results filled the queue for all."""
        self.cancel(j)
        if not j.key:
            self.jobs.pop(j.id, None)

    def order(self):
        queues = OrderedDict((u, deque(i for i in ids if i in self.jobs and self.jobs[i].state == 'queued'))
                             for u, ids in self.users.items())
        if self.last_user in queues:
            queues.move_to_end(self.last_user)
        ordered = []
        while queues:
            for u in list(queues):
                if queues[u]:
                    ordered.append(queues[u].popleft())
                if not queues[u]:
                    del queues[u]
        return ordered

    def status(self, j):
        order = self.order()
        status = dict(id=j.id, state=j.state,
                      position=(order.index(j.id) + 1 if j.id in order else None),
                      elapsed_seconds=round(time.monotonic() - j.created),
                      error=j.error, result=j.result if j.state == 'completed' else None)
        if j.state == 'running' and j.partial is not None:
            texts = {k: ''.join(v) for k, v in j.partial.items()}
            reasoning = texts.get('reasoning') or texts.get('reasoning_content') or ''
            content = texts.get('content', '')
            status['progress'] = dict(reasoning=reasoning[-PROGRESS_CHARS:], content=content[-PROGRESS_CHARS:],
                                      reasoning_chars=len(reasoning), content_chars=len(content))
        return status

    async def scheduler(self):
        while True:
            self.wakeup.clear()
            now = time.monotonic()
            for j in list(self.jobs.values()):
                if j.state == 'queued' and now - j.created >= self.cfg.wait_seconds:
                    self.finish(j, 'expired', 'Queue wait limit reached; retry later', 504)
            # Remove terminal entries before prune removes their job objects.
            for u, ids in list(self.users.items()):
                remaining = deque(i for i in ids if i in self.jobs and self.jobs[i].state == 'queued')
                if remaining:
                    self.users[u] = remaining
                else:
                    del self.users[u]
            self.prune()
            while len(self.running) < self.cfg.active and self.users:
                if self.last_user in self.users:
                    self.users.move_to_end(self.last_user)
                user = next(iter(self.users))
                jid = self.users[user].popleft()
                if not self.users[user]:
                    del self.users[user]
                else:
                    self.users.move_to_end(user)
                self.last_user = user
                j = self.jobs[jid]
                j.state, j.started = 'running', time.monotonic()
                self.running.add(jid)
                j.task = asyncio.create_task(self.run(j))
                j.task.add_done_callback(lambda task, jid=jid: self.release(jid))
            try:
                async with asyncio.timeout(0.25):
                    await self.wakeup.wait()
            except asyncio.TimeoutError:
                pass

    def release(self, jid):
        self.running.discard(jid)
        self.wakeup.set()

    async def collect(self, j, response):
        """Read a streamed chat reply for a job: what has been written so far
        stays in j.partial for status polls (acp-bridge stops a looping reply
        early), and the reply is returned as the JSON the same request gets
        without streaming (checked against Ollama 0.35: the same apart from
        ids, timestamps and cache counts)."""
        j.partial = {}
        first, calls, finish, usage, done = None, {}, None, None, False
        async for line in response.aiter_lines():
            if not line.startswith('data:'):
                continue
            data = line[5:].strip()
            if not data:
                continue
            if data == '[DONE]':
                done = True
                break
            j.size += len(data.encode())
            if j.size > self.cfg.max_result:
                raise ValueError('Result exceeds configured limit')
            chunk = json.loads(data)
            if not isinstance(chunk, dict) or 'error' in chunk or not isinstance(chunk.get('choices'), list):
                raise ValueError('Invalid backend stream')
            first = first or chunk
            usage = chunk.get('usage') or usage
            for choice in chunk['choices']:
                for key, value in (choice.get('delta') or {}).items():
                    if key == 'tool_calls':
                        # Ollama sends each call whole; others send the
                        # arguments in pieces under the same index.
                        for call in value or []:
                            slot = calls.setdefault(call.get('index', len(calls)), {})
                            for k, v in call.items():
                                if k != 'function':
                                    slot[k] = v
                                    continue
                                fn = slot.setdefault('function', {})
                                for fk, fv in (v or {}).items():
                                    fn[fk] = fn.get(fk, '') + (fv or '') if fk == 'arguments' else fv
                    elif key != 'role' and isinstance(value, str) and value:
                        j.partial.setdefault(key, []).append(value)
                finish = choice.get('finish_reason') or finish
        if not done:
            raise ValueError('Backend disconnected before completion')
        message = {'role': 'assistant', 'content': ''}
        message.update({k: ''.join(v) for k, v in j.partial.items()})
        if calls:
            message['tool_calls'] = [calls[k] for k in sorted(calls)]
        result = {k: first[k] for k in ('id', 'created', 'system_fingerprint') if first and k in first}
        result.update(object='chat.completion', model=self.cfg.model,
                      choices=[{'index': 0, 'message': message, 'finish_reason': finish}])
        if usage:
            result['usage'] = usage
        return result

    async def run(self, j):
        try:
            body = dict(j.body)
            if j.kind == 'chat':
                body['model'] = self.cfg.model
                messages = list(body['messages'])
                # Per request, so a long-running gateway never serves a stale date.
                prompt = f"{self.prompt.rstrip()}\n\nToday's date is {date.today():%A %d %B %Y}."
                body['messages'] = [{'role': 'system', 'content': prompt}] + messages
                base, route = self.cfg.upstream, '/chat/completions'
            else:
                base, route = self.cfg.ollama + '/v1', '/embeddings'
            if j.progress:
                body = {**body, 'stream': True, 'stream_options': {'include_usage': True}}
            async with asyncio.timeout(self.cfg.run_seconds):
                async with self.client.stream('POST', base + route, json=body) as response:
                    if response.status_code >= 400:
                        self.finish(j, 'failed', f'Inference backend returned HTTP {response.status_code}', 502)
                        return
                    if j.progress:
                        j.result = await self.collect(j, response)
                    elif body.get('stream'):
                        done = False
                        async for line in response.aiter_lines():
                            if not line.startswith('data:'):
                                continue
                            data = line[5:].strip()
                            if not data:
                                continue
                            if data == '[DONE]':
                                done = True
                            else:
                                chunk = json.loads(data)
                                if 'error' in chunk:
                                    raise ValueError('Backend stream failed')
                                if 'choices' not in chunk:
                                    raise ValueError('Invalid backend stream')
                                chunk['model'] = self.cfg.model
                                data = json.dumps(chunk)
                            j.size += len(data.encode())
                            if j.size > self.cfg.max_result:
                                raise ValueError('Result exceeds configured limit')
                            j.chunks.append(data)
                            if done:
                                break
                        if not done:
                            raise ValueError('Backend disconnected before completion')
                    else:
                        content = bytearray()
                        async for chunk in response.aiter_bytes():
                            content.extend(chunk)
                            if len(content) > self.cfg.max_result:
                                raise ValueError('Result exceeds configured limit')
                        j.result = json.loads(content)
                        expected = 'choices' if j.kind == 'chat' else 'data'
                        if not isinstance(j.result, dict) or expected not in j.result:
                            raise ValueError('Invalid backend result')
                        if j.kind == 'chat':
                            j.result['model'] = self.cfg.model
                self.finish(j, 'completed')
        except asyncio.CancelledError:
            self.finish(j, 'cancelled', 'Request cancelled', 409)
        except TimeoutError:
            self.finish(j, 'failed', 'Inference time limit reached', 504)
        except Exception:
            # Every job must end: an unexpected error (e.g. a non-object
            # stream chunk) used to leave it 'running', holding a per-user slot.
            self.finish(j, 'failed', 'Inference failed or response limit exceeded; request was not replayed', 502)
        finally:
            self.running.discard(j.id)
            self.wakeup.set()


def create_app(cfg=None, transport=None):
    cfg = cfg or Settings.read()

    @asynccontextmanager
    async def lifespan(app):
        if not cfg.service_key:
            raise RuntimeError('GATEWAY_SERVICE_KEY missing; run setup.sh')
        async with httpx.AsyncClient(timeout=httpx.Timeout(cfg.run_seconds, connect=5),
                                     trust_env=False, transport=transport) as client:
            q = Queue(cfg, client, audit_logger(cfg.audit_log))
            app.state.queue = q
            worker = asyncio.create_task(q.scheduler())
            try:
                yield
            finally:
                worker.cancel()
                tasks = [j.task for j in q.jobs.values() if j.task and not j.task.done()]
                for t in tasks:
                    t.cancel()
                await asyncio.gather(worker, *tasks, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware('http')
    async def no_cache(request, call_next):
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.middleware('http')
    async def audit(request, call_next):
        start = time.monotonic()
        response = await call_next(request)
        q = getattr(request.app.state, 'queue', None)
        if q and request.url.path.startswith('/v1/'):
            # Refused requests too (401, 403, 429); a stream's status is its first byte's.
            q.audit(event='request', user=getattr(request.state, 'user', None), method=request.method,
                    path=request.url.path, status=response.status_code,
                    ms=round((time.monotonic() - start) * 1000))
        return response

    async def user(request):
        request.state.user = await identify(request)
        return request.state.user

    async def identify(request):
        token = request.headers.get('authorization', '')
        # Bytes: compare_digest raises TypeError (a 500) on non-ASCII str.
        if hmac.compare_digest(token.encode(), ('Bearer ' + cfg.service_key).encode()):
            return request.headers.get('x-openwebui-user-id') or 'webui-service'
        if cfg.mode == 'local':
            return 'local'
        if not token.startswith('Bearer ') or len(token) > 4096 or not token.isascii():
            raise HTTPException(401, 'A personal Open WebUI API key is required')
        try:
            # Never share WebUI session cookies between users or with inference.
            # The signed-in user's own record; since Open WebUI 0.12 /api/v1/auths/
            # answers browser sessions only, not API keys.
            async with httpx.AsyncClient(timeout=5, trust_env=False, transport=transport) as auth_client:
                response = await auth_client.get(cfg.webui + '/api/v1/users/user/status',
                                                 headers={'Authorization': token})
            if response.status_code == 403:
                raise HTTPException(403, 'Open WebUI does not allow API keys for this account')
            if response.status_code != 200:
                raise HTTPException(401, 'Invalid API key')
            identity = response.json()
            if identity.get('role') not in ('user', 'admin') or not identity.get('id'):
                raise HTTPException(403, 'Account is not approved')
            return identity['id']
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, 'Authentication service unavailable')

    async def parse(request, kind):
        # Inline images have their own budget (QUEUE_MAX_IMAGE_BYTES, decoded;
        # base64 is 4/3 of that) on top of QUEUE_MAX_BODY_BYTES, which still
        # limits everything else in the request.
        limit = cfg.max_body + (4 * -(-cfg.max_image // 3) + 4096 if kind == 'chat' else 0)
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > limit:
                raise HTTPException(413, 'Request exceeds configured limit')
        try:
            body = json.loads(data)
        except ValueError:
            if len(data) > cfg.max_body:
                raise HTTPException(413, 'Request exceeds configured limit')
            raise HTTPException(400, 'Invalid JSON')
        if not isinstance(body, dict):
            raise HTTPException(400, 'Expected a JSON object')
        if kind == 'chat':
            if body.get('model') not in (cfg.model, cfg.model.removesuffix(':latest')):
                raise HTTPException(400, 'Model is not enabled for this mode')
            if not isinstance(body.get('messages'), list) or not body['messages']:
                raise HTTPException(400, 'messages must be a nonempty list')
            if not isinstance(body.get('stream', False), bool):
                raise HTTPException(400, 'stream must be a boolean')
            # Text, plus inline images in user messages. Keep backend-only paths,
            # remote media and arbitrary backend parameters out.
            image_bytes = image_chars = 0
            for message in body['messages']:
                if not isinstance(message, dict):
                    raise HTTPException(400, 'Invalid message')
                content = message.get('content')
                if content is not None and not isinstance(content, (str, list)):
                    raise HTTPException(400, 'Invalid content')
                if isinstance(content, list):
                    parts = []
                    for p in content:
                        if isinstance(p, dict) and p.get('type') == 'text':
                            parts.append(p)
                        elif isinstance(p, dict) and p.get('type') == 'image_url' and message.get('role') == 'user':
                            part, size = inline_image(p)
                            image_bytes += size
                            image_chars += len(part['image_url']['url'])
                            parts.append(part)
                        else:
                            raise HTTPException(400, 'Messages may contain only text, plus inline images in user messages')
                    message['content'] = parts
            if image_bytes > cfg.max_image:
                raise HTTPException(413, 'Images exceed the configured limit (QUEUE_MAX_IMAGE_BYTES)')
            if len(data) - image_chars > cfg.max_body:
                raise HTTPException(413, 'Request exceeds configured limit')
            allowed = {'model', 'messages', 'stream', 'temperature', 'top_p', 'max_tokens',
                       'stop', 'tools', 'tool_choice', 'parallel_tool_calls', 'seed',
                       'frequency_penalty', 'presence_penalty', 'stream_options', 'response_format'}
            if cfg.backend == 'ollama':
                allowed.add('reasoning_effort')
            body = {k: v for k, v in body.items() if k in allowed}
            # Web search leaves only through Brave, so the model never sees
            # another provider's search tool (the prompt alone didn't stop it).
            if isinstance(body.get('tools'), list):
                kept = [t for t in body['tools'] if not foreign_web_search(t)]
                if len(kept) != len(body['tools']):
                    names = {t['function'].get('name') for t in kept
                             if isinstance(t, dict) and isinstance(t.get('function'), dict)}
                    choice = body.get('tool_choice')
                    chosen = choice.get('function') if isinstance(choice, dict) else None
                    if not kept or (isinstance(chosen, dict) and chosen.get('name') not in names):
                        body.pop('tool_choice', None)
                    if kept:
                        body['tools'] = kept
                    else:
                        body.pop('tools')
                        body.pop('parallel_tool_calls', None)
        else:
            if body.get('model') != 'nomic-embed-text' or 'input' not in body:
                raise HTTPException(400, 'Only nomic-embed-text embeddings are enabled')
            body = {k: v for k, v in body.items() if k in {'model', 'input', 'encoding_format'}}
        return body

    @app.get('/health')
    async def health():
        q = app.state.queue
        return dict(status='ok', backend=cfg.backend, model=cfg.model,
                    running=len(q.running), waiting=len(q.order()))

    @app.get('/v1/models')
    async def models(request: Request):
        await user(request)
        # context_length lets clients that read it (Android Studio) compress
        # their history before it fills the model's context.
        return {'object': 'list', 'data': [{'id': cfg.model, 'object': 'model', 'owned_by': 'local-stack',
                                            'context_length': cfg.context}]}

    @app.post('/v1/jobs', status_code=202)
    async def submit(request: Request):
        identity = await user(request)
        body = await parse(request, 'chat')
        if body.get('stream'):
            raise HTTPException(400, 'Jobs return a complete result; use stream=false')
        j = app.state.queue.submit(identity, body, 'chat', request.headers.get('idempotency-key'), progress=True)
        return app.state.queue.status(j)

    @app.get('/v1/jobs/{jid}')
    async def status(jid: str, request: Request):
        identity = await user(request)
        q = app.state.queue
        return q.status(q.owned(jid, identity))

    @app.delete('/v1/jobs/{jid}')
    async def cancel(jid: str, request: Request):
        identity = await user(request)
        q = app.state.queue
        j = q.owned(jid, identity)
        q.cancel(j)
        return q.status(j)

    async def completion(request, kind):
        identity = await user(request)
        body = await parse(request, kind)
        q = app.state.queue
        j = q.submit(identity, body, kind, request.headers.get('idempotency-key'))
        headers = {'X-Request-ID': j.id, 'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'}
        if body.get('stream'):
            async def events():
                index = 0
                try:
                    while True:
                        while index < len(j.chunks):
                            yield 'data: ' + j.chunks[index] + '\n\n'
                            index += 1
                        if j.state in TERMINAL:
                            if j.state != 'completed':
                                yield 'data: ' + json.dumps({'error': {'message': j.error, 'type': j.state}}) + '\n\n'
                                yield 'data: [DONE]\n\n'
                            break
                        # SSE comments keep idle streams alive without polluting model output.
                        yield ': ' + j.state + '\n\n'
                        await asyncio.sleep(1)
                finally:
                    # Standard streams cannot safely replay partially consumed tool calls.
                    q.forget(j)
            return ClosingStreamingResponse(events(), media_type='text/event-stream', headers=headers)
        try:
            while j.state not in TERMINAL:
                if await request.is_disconnected():
                    q.cancel(j)
                    break
                await asyncio.sleep(0.1)
            if j.state == 'completed':
                return JSONResponse(j.result, headers=headers)
            return JSONResponse({'error': {'message': j.error, 'type': j.state}}, status_code=j.code, headers=headers)
        finally:
            q.forget(j)

    @app.post('/v1/chat/completions')
    async def chat(request: Request):
        return await completion(request, 'chat')

    @app.post('/v1/embeddings')
    async def embeddings(request: Request):
        return await completion(request, 'embed')

    return app


def loopback_sockets(port):
    """Bound sockets on 127.0.0.1 and ::1, never another interface. ::1 too
    because clients that try "localhost" as ::1 first can otherwise get stuck:
    Android Studio's OpenAI client (OkHttp with retryOnConnectionFailure off)
    marks 127.0.0.1 failed after one timed-out request and then only tries ::1
    until restarted. Skips ::1 where IPv6 is unavailable."""
    sockets = []
    for family, host in ((socket.AF_INET, '127.0.0.1'), (socket.AF_INET6, '::1')):
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            if family == socket.AF_INET6:
                continue
            raise
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        try:
            sock.bind((host, port))
        except OSError:
            sock.close()
            if family == socket.AF_INET6 and sockets:
                continue
            raise
        sockets.append(sock)
    return sockets


if __name__ == '__main__':
    import uvicorn
    port = int(urlparse(Settings.read().gateway).port)
    # One process for both sockets: the queue state is in memory.
    uvicorn.Server(uvicorn.Config(create_app, factory=True, access_log=False)).run(sockets=loopback_sockets(port))
