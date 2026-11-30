"""DashScope Paraformer full-duplex transport for a local PCM source."""
from __future__ import annotations

import json
from pathlib import Path
from queue import Empty, SimpleQueue
import threading
import time
import uuid

WS_PATH = '/api-ws/v1/inference'
FRAME_SECONDS = 0.1


class Unavailable(RuntimeError):
    """The transport or task was definitely rejected."""


def _command(action, task_id, payload):
    return json.dumps({'header': {'action': action, 'task_id': task_id, 'streaming': 'duplex'},
                       'payload': payload}, ensure_ascii=False)


def _event(socket, task_id):
    raw = socket.recv()
    if not isinstance(raw, str) or not raw:
        raise RuntimeError('百炼实时连接已断开或返回非文本事件')
    try:
        event = json.loads(raw)
        header = event['header']
        if header['task_id'] != task_id:
            raise ValueError('event task_id mismatch')
        return header['event'], header, event.get('payload') or {}
    except (KeyError, TypeError, ValueError):
        raise RuntimeError('百炼实时返回无效或非本次任务的事件') from None


def _send_audio(socket, pcm, rate, task_id, stop, errors):
    try:
        step = int(rate * FRAME_SECONDS * 2)
        with pcm.open('rb') as stream:
            deadline = time.monotonic()
            for chunk in iter(lambda: stream.read(step), b''):
                if stop.is_set():
                    return
                socket.send_binary(chunk)
                deadline += len(chunk) / (rate * 2)
                if stop.wait(max(0, deadline - time.monotonic())):
                    return
        socket.send(_command('finish-task', task_id, {'input': {}}))
    except Exception as exc:
        errors.put(type(exc).__name__)


def recognize(host, credential, model, params, pcm: Path, timeout, record, sanitize):
    try:
        import websocket
        create_connection = websocket.create_connection
    except (ImportError, AttributeError):
        raise Unavailable('本机缺少可用的 websocket-client 依赖') from None

    task_id = str(uuid.uuid4())
    try:
        socket = create_connection('wss://' + host + WS_PATH, timeout=min(30, timeout),
                                   header={'Authorization': 'Bearer ' + credential},
                                   enable_multithread=True, suppress_origin=True, redirect_limit=0)
    except websocket.WebSocketBadStatusException as exc:
        if exc.status_code in {400, 401, 403, 404, 415, 422, 429}:
            raise Unavailable('百炼实时握手被拒绝 HTTP ' + str(exc.status_code)) from None
        raise RuntimeError('百炼实时握手失败 HTTP ' + str(exc.status_code)) from None
    except (OSError, websocket.WebSocketException) as exc:
        raise RuntimeError('百炼实时连接异常: ' + type(exc).__name__) from None

    def check_failure(kind, header):
        if kind == 'task-failed':
            code = sanitize(str(header.get('error_code', ''))[:120])
            message = sanitize(str(header.get('error_message', ''))[:400])
            raise Unavailable('百炼实时任务失败 [' + code + ']: ' + message)

    stop = threading.Event()
    errors = SimpleQueue()
    sender = None
    rate = params['sample_rate']
    try:
        record('submitting', task_id=task_id)
        socket.send(_command('run-task', task_id, {'task_group': 'audio', 'task': 'asr',
                   'function': 'recognition', 'model': model, 'parameters': params, 'input': {}}))
        kind, header, _ = _event(socket, task_id)
        check_failure(kind, header)
        if kind != 'task-started':
            raise RuntimeError('百炼实时任务未确认启动')
        record('streaming')
        socket.settimeout(min(2, timeout))
        sender = threading.Thread(target=_send_audio, args=(socket, pcm, rate, task_id, stop, errors),
                                  daemon=True)
        sender.start()
        deadline = time.monotonic() + pcm.stat().st_size / (rate * 2) + timeout
        sentences, usage = [], None
        while time.monotonic() < deadline:
            try:
                error = errors.get_nowait()
            except Empty:
                error = None
            if error:
                raise RuntimeError('百炼实时音频传输异常: ' + error)
            try:
                kind, header, payload = _event(socket, task_id)
            except websocket.WebSocketTimeoutException:
                continue
            check_failure(kind, header)
            if kind == 'result-generated':
                sentence = (payload.get('output') or {}).get('sentence') or {}
                if sentence.get('heartbeat') or not sentence.get('sentence_end'):
                    continue
                if sentence.get('text'):
                    sentences.append(sentence)
                usage = payload.get('usage') or usage
            elif kind == 'task-finished':
                return {'transcripts': [{'channel_id': 0, 'sentences': sentences}],
                        'usage': payload.get('usage') or usage}
        raise RuntimeError('百炼实时等待结束事件超时')
    except (OSError, websocket.WebSocketException) as exc:
        raise RuntimeError('百炼实时任务连接异常: ' + type(exc).__name__) from None
    finally:
        stop.set()
        try:
            socket.close(timeout=1)
        except (OSError, websocket.WebSocketException):
            pass
        if sender is not None:
            sender.join(timeout=3)
