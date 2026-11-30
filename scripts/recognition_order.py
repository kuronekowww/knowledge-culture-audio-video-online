"""Explicit recognition policies for recorded video workflows."""
import config
from artifacts import atomic_json, digest, read_json

RECORD = 'caption_recognition_route.json'


def local_asr(cfg):
    if cfg.get('local_asr'):
        value = cfg['local_asr']
        if not isinstance(value, dict) or value.get('backend') not in {'whisper', 'funasr'}:
            raise ValueError('local_asr.backend 须为 whisper 或 funasr')
        return value
    current = cfg.get('asr', {})
    if current.get('backend') in {'whisper', 'funasr'}:
        return current
    if config.FUNASR_PYTHON and config.FUNASR_MODEL:
        return {'backend': 'funasr', 'model': config.FUNASR_MODEL}
    if config.WHISPER_MODEL:
        return {'backend': 'whisper', 'model': config.WHISPER_MODEL, 'gpu': False}
    return None


def candidates(cfg, mode):
    import bailian_asr

    requested = cfg.get('asr', {})
    selected = requested.get('backend', 'bailian_paraformer')
    if mode != 'realtime' and (selected != 'bailian_paraformer' or requested.get('model')):
        return [(selected, requested)]
    cloud = requested if selected == 'bailian_paraformer' else {}
    result = [(model, {**cloud, 'backend': 'bailian_paraformer', 'model': model})
              for model in bailian_asr.PARAFORMER_MODELS]
    local = local_asr(cfg)
    return [*result, (local['backend'], local)] if local is not None else result


def effective(job, cfg, mode):
    saved = read_json(job / RECORD, {})
    if saved.get('status') != 'succeeded' or saved.get('mode') != mode:
        return cfg
    choices = candidates(cfg, mode)
    if saved.get('recipe') != digest(choices):
        return cfg
    for label, settings in choices:
        if saved.get('selected') == label:
            return {**cfg, 'asr': settings}
    return cfg


def transcribe(job, cfg, mode):
    import bailian_asr
    import transcription_cache

    ordered = candidates(cfg, mode)
    history = []
    recipe = digest(ordered)
    saved = read_json(job / RECORD, {})
    # Resume only the recorded uncertain candidate. Prior terminal rejections are stable
    # for this input until that attempt is settled.
    import subtitle_review
    from artifacts import file_hash
    audio_sha = file_hash(subtitle_review.audio_path(job))
    resume = (saved.get('recipe') == recipe and saved.get('audio_sha256') == audio_sha
              and saved.get('status') == 'unresolved')
    if resume:
        history = [item for item in saved.get('attempts', []) if item['status'] == 'failed']
    terminal = {item['model'] for item in history}
    for label, settings in ordered:
        if label in terminal:
            continue
        active = {**cfg, 'asr': settings}
        if settings.get('backend', 'bailian_paraformer') == 'bailian_paraformer':
            result = bailian_asr.transcribe_attempt(job, active)
        else:
            error = transcription_cache.transcribe(job, active)
            result = {'status': 'failed' if error else 'succeeded', 'error': error}
        status = result['status']
        if (status == 'unresolved' and not resume
                and (result.get('error') or '').startswith('缺少DASHSCOPE_API_KEY')):
            status = 'failed'
        history.append({'model': label, 'status': status, 'error': result.get('error')})
        atomic_json(job / RECORD, {'mode': mode, 'recipe': recipe, 'audio_sha256': audio_sha,
                    'attempts': history, 'status': status, 'selected': label if status == 'succeeded' else None})
        if status == 'succeeded':
            return ''
        if status == 'unresolved':
            return result.get('error') or f'{label} 任务状态未确认，保留原回执后续查'
    return '识别失败：' + '；'.join(f'{x["model"]} {x.get("error") or "失败"}' for x in history)
