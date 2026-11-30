"""Resumable DashScope Paraformer transcription over HTTP and WebSocket."""
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit, unquote

import requests
import bailian_hotwords
import bailian_realtime
import shared_album
import timing
from artifacts import atomic_copy, atomic_json, digest, file_hash, file_lock, read_json, verified_file

GATE = threading.BoundedSemaphore(3)
DEFAULT_BASE = 'https://dashscope.aliyuncs.com/api/v1'
MODEL = 'paraformer-v2'
PARAFORMER_MODELS = (MODEL, 'paraformer-8k-v2', 'paraformer-realtime-v2',
                    'paraformer-realtime-8k-v2')
REALTIME_MODELS = PARAFORMER_MODELS[2:]
CLOUD_MODELS = PARAFORMER_MODELS


def settings(cfg):
    raw = cfg.get('asr', {})
    model = raw.get('model', MODEL)
    if model not in CLOUD_MODELS:
        raise ValueError('不支持的百炼语音识别模型: '+str(model))
    base = raw.get('api_base', DEFAULT_BASE).rstrip('/')
    parsed = urlsplit(base)
    if (parsed.scheme != 'https' or parsed.path != '/api/v1' or parsed.query or parsed.fragment
        or parsed.username or parsed.port not in (None,443)
        or not (parsed.hostname == 'dashscope.aliyuncs.com' or re.fullmatch(r'[A-Za-z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com', parsed.hostname or ''))):
        raise ValueError('百炼api_base须为北京官方HTTPS域名，路径/api/v1')
    return {'model':model,'api_base':base}


def key():
    value = os.environ.get('DASHSCOPE_API_KEY', '').strip()
    if not value: raise ValueError('缺少DASHSCOPE_API_KEY环境变量；不写入config或skill')
    return value


def identity(cfg):
    result = {'backend':'bailian_paraformer', **settings(cfg),
              'adapter_sha256': file_hash(Path(__file__)),
              'hotwords_adapter_sha256': file_hash(Path(__file__).with_name('bailian_hotwords.py'))}
    if result['model'] in REALTIME_MODELS:
        result['realtime_adapter_sha256'] = file_hash(Path(bailian_realtime.__file__))
    return result


def sanitize(value, credential=''):
    if isinstance(value, dict):
        return {k:('[redacted URL]' if k in {'file_url','transcription_url'} else sanitize(v,credential)) for k,v in value.items()}
    if isinstance(value, list): return [sanitize(v,credential) for v in value]
    if isinstance(value,str):
        if credential: value=value.replace(credential,'[redacted]')
        return re.sub(r'sk-[A-Za-z0-9._-]+','[redacted]',value)
    return value


def safe_error(value, credential=''):
    value = sanitize(str(value), credential)
    return re.sub(r"""(?:https?|oss|wss)://[^\s"'<>]+""", '[redacted URL]', value)


def private_json(path, value):
    atomic_json(path,value)
    try: path.chmod(0o600)
    except OSError: pass


def trusted_media_url(url):
    p=urlsplit(url)
    if p.scheme!='https' or p.username or not (p.hostname or '').endswith('.aliyuncs.com'):
        raise ValueError('百炼返回了非预期媒体域名')
    return url


def same_audio_url(returned,submitted):
    if not isinstance(returned,str):return False
    if returned==submitted:return True
    # OSS resolution changes scheme/host, but the complete object key must match.
    p=urlsplit(returned)
    return (submitted.startswith('oss://') and p.scheme in {'http','https'} and not p.username
        and re.fullmatch(r'dashscope-file[^.]*\.oss-cn-beijing\.aliyuncs\.com', p.hostname or '')
        and unquote(p.path).lstrip('/')==submitted.removeprefix('oss://'))


def sample_rate(model):
    if '8k' in model:
        return 8000
    return 16000 if model in REALTIME_MODELS else None


def recognition_parameters(model=MODEL):
    if model in REALTIME_MODELS:
        params = {'format':'pcm', 'sample_rate':sample_rate(model),
                  'disfluency_removal_enabled':False}
        if model == 'paraformer-realtime-v2':
            params['language_hints'] = ['zh']
        return params
    params = {'channel_id':[0], 'disfluency_removal_enabled':False,
              'timestamp_alignment_enabled':True,'special_word_filter':'{"system_reserved_filter":false}'}
    if model == MODEL:
        params['language_hints'] = ['zh']
    return params


def remote_entry(cfg,audio_sha,names,credential):
    # Adapter/normalizer updates invalidate normalized output, not the paid remote request.
    selected = settings(cfg)
    signature={'audio_sha256':audio_sha,**selected,'hotwords':names,
               'parameters':recognition_parameters(selected['model'])}
    return shared_album.album_root(cfg)/'asr-requests'/digest(signature)/'tasks'/digest(credential)


class APIError(RuntimeError):
    def __init__(self,status,code,message):
        self.status=status;self.code=code
        self.definite_rejection=status in {400,401,403,404,413,415,422,429}
        super().__init__(f'百炼HTTP {status} [{code}]: '+str(message)[:500])


class DefiniteFailure(RuntimeError):
    """A model was definitively unavailable or ended unsuccessfully."""


def rejected_receipt(path,state,error):
    if error.definite_rejection:
        state.update(status='rejected',http_status=error.status,error_code=error.code,error=str(error))
        private_json(path,state)


class Client:
    def __init__(self,cfg):
        self.base=settings(cfg)['api_base'];self.credential=key()
        self.timeout=float(cfg.get('asr',{}).get('http_timeout_seconds',30))
        if not math.isfinite(self.timeout) or not 1<=self.timeout<=120:raise ValueError('HTTP超时须为1–120秒')

    def request(self,method,path,**kwargs):
        extra=kwargs.pop('headers',{})
        try:
            response=requests.request(method,self.base+path,headers={'Authorization':'Bearer '+self.credential,**extra},
                                      timeout=self.timeout,allow_redirects=False,**kwargs)
        except requests.RequestException as exc:
            raise RuntimeError('百炼网络异常: '+type(exc).__name__) from None
        try:body=response.json()
        except ValueError:body={}
        if response.status_code!=200 or not isinstance(body,dict) or body.get('code'):
            message=safe_error(body.get('message','') if isinstance(body,dict) else '',self.credential)
            code=safe_error(body.get('code','') if isinstance(body,dict) else '',self.credential)
            raise APIError(response.status_code,code,message)
        return body

    def vocabulary(self,action,**fields):
        return self.request('POST','/services/audio/asr/customization',json={
            'model':'speech-biasing','input':{'action':action,**fields}})


def ensure_vocabulary(client,cfg,names):
    model = settings(cfg)['model']
    if not names:
        return None
    scope=digest({'base':client.base,'credential':digest(client.credential),'model':model,'names':names})
    root=shared_album.album_root(cfg)/'bailian-vocabularies'/scope;path=root/'record.json'
    with file_lock(root/'vocabulary.lock'):
        saved=read_json(path,{})
        options = cfg.get('asr', {})
        model_ids = options.get('vocabulary_ids', {})
        if not isinstance(model_ids, dict):
            raise ValueError('asr.vocabulary_ids 须为按模型区分的热词 ID 字典')
        identifier = model_ids.get(model)
        if model == MODEL:
            identifier = identifier or options.get('vocabulary_id')
        identifier = identifier or saved.get('vocabulary_id')
        if (saved.get('status')=='ready' and saved.get('vocabulary_id')==identifier
            and saved.get('names')==names and time.time()-saved.get('checked_at',0)<900):return identifier
        if not identifier:
            if saved.get('status')=='submitting':raise ValueError('热词创建结果未知，不自动重建；核实后在asr.vocabulary_id指定已有ID')
            private_json(path,{'status':'submitting','names':names,'model':model})
            try:
                with timing.span('asr_hotwords_create'):
                    created=client.vocabulary('create_vocabulary',target_model=model,prefix='nvf'+scope[:7],vocabulary=names)
            except APIError as exc:
                rejected_receipt(path,{'names':names,'model':model},exc)
                raise
            identifier=created['output']['vocabulary_id']
            private_json(path,{'status':'created','names':names,'model':model,'vocabulary_id':identifier})
        deadline=time.monotonic()+30
        with timing.span('asr_hotwords_check'):
            while True:
                query=client.vocabulary('query_vocabulary',vocabulary_id=identifier)['output']
                actual=[{k:row.get(k) for k in ('text','weight','lang')} for row in query.get('vocabulary',[])]
                if query.get('target_model')!=model or sorted(actual,key=lambda x:x['text'])!=sorted(names,key=lambda x:x['text']):
                    raise ValueError('云端热词表与本专辑当前人名/模型不符，不混用')
                if query.get('status')=='OK':break
                if time.monotonic()>=deadline:raise ValueError('热词表尚不可用；保留ID，下次仅查询')
                time.sleep(1)
        private_json(path,{'status':'ready','names':names,'model':model,'vocabulary_id':identifier,'checked_at':time.time()})
        return identifier


def normalize(raw,model=MODEL):
    if not isinstance(raw,dict):raise ValueError('百炼结果必须为JSON对象')
    transcripts=raw.get('transcripts',[])
    selected=[t for t in transcripts if t.get('channel_id')==0]
    if len(selected)!=1:raise ValueError('百炼缺少唯一的channel_id=0结果')
    segments=[];last=0
    from subtitle_review import normalized
    for sentence in selected[0].get('sentences',[]):
        words=sentence.get('words',[])
        if not words:raise ValueError('百炼缺少词级时码，不按字数补造')
        joined=''.join(w['text']+w.get('punctuation','') for w in words)
        if normalized(joined)!=normalized(sentence['text']):raise ValueError('百炼句段与词级文字覆盖不一致')
        for w in words:
            a,b=w['begin_time'],w['end_time']
            if any(isinstance(x,bool) or not isinstance(x,(int,float)) or not math.isfinite(x) for x in (a,b)) or a<last or b<=a:
                raise ValueError('百炼词级时码倒序/重叠/无效')
            last=b
        segments.append({'start':words[0]['begin_time']/1000,'end':words[-1]['end_time']/1000,'text':sentence['text'],
                         'words':[{'word':w['text']+w.get('punctuation',''),'start':w['begin_time']/1000,'end':w['end_time']/1000} for w in words]})
    if not segments:raise ValueError('百炼没有有效识别内容')
    return {'backend':'bailian_paraformer','model':model,'segments':segments}


def prepared_audio(audio, entry, rate, pcm=False):
    """Transcode first channel only, keeping the original duration and clock."""
    suffix = '.pcm' if pcm else '.wav'
    destination = entry / f'channel0-{rate}{suffix}'
    fd, name = tempfile.mkstemp(prefix='.prepared-', suffix=suffix, dir=entry)
    os.close(fd)
    pending = Path(name)
    try:
        subprocess.run(
            ['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(audio), '-map', '0:a:0',
             '-af', 'pan=mono|c0=c0', '-ar', str(rate), '-ac', '1', '-c:a', 'pcm_s16le',
             '-f', 's16le' if pcm else 'wav', str(pending)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=120,
        )
        if not pending.stat().st_size:
            raise ValueError('百炼音频重采样结果为空')
        pending.replace(destination)
        return destination
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise ValueError(f'百炼音频转换至 {rate} Hz 失败') from None
    finally:
        pending.unlink(missing_ok=True)


def archive_raw(raw, credential, raw_path, state_path, state):
    raw = sanitize(raw, credential)
    private_json(raw_path, raw)
    state['raw_sha256'] = file_hash(raw_path)
    private_json(state_path, state)
    return raw


def recognize_realtime(client, cfg, audio, entry, names, model, timeout):
    state_path, raw_path = entry/'task.json', entry/'asr_raw.json'
    state = read_json(state_path, {})
    if verified_file(raw_path, state.get('raw_sha256')):
        return read_json(raw_path)
    if state.get('status') == 'rejected':
        raise DefiniteFailure(state.get('error', '百炼实时任务已明确失败'))
    if state.get('task_id'):
        raise RuntimeError('百炼实时任务结果未核实，保留现有回执，不重复提交')

    def record(status, **fields):
        state.update(status=status, model=model, transport='websocket', **fields)
        private_json(state_path, state)

    params = recognition_parameters(model)
    pcm = prepared_audio(audio, entry, params['sample_rate'], pcm=True)
    vocabulary_id = ensure_vocabulary(client, cfg, names)
    if vocabulary_id:
        params['vocabulary_id'] = vocabulary_id
    try:
        with timing.span('asr_realtime'):
            raw = bailian_realtime.recognize(
                urlsplit(client.base).hostname, client.credential, model, params, pcm, timeout,
                record, lambda message: safe_error(message, client.credential),
            )
    except bailian_realtime.Unavailable as exc:
        record('rejected', error=str(exc))
        raise DefiniteFailure(str(exc)) from None
    finally:
        pcm.unlink(missing_ok=True)
    state.update(status='SUCCEEDED', usage=raw.get('usage'))
    return archive_raw(raw, client.credential, raw_path, state_path, state)


def query_task(client, task_id):
    if not isinstance(task_id, str) or not re.fullmatch(r'[A-Za-z0-9-]{1,128}', task_id):
        raise ValueError('百炼 task_id 无效')
    return client.request('POST', '/tasks/' + task_id)


def result_url(output, state):
    items = output.get('results', [])
    if len(items) != 1:
        raise ValueError('百炼没有返回唯一子任务结果')
    result = items[0]
    status = result.get('subtask_status')
    if status in {'FAILED','CANCELED','CANCELLED'}:
        raise DefiniteFailure('百炼确认子任务未成功: '+status)
    if status != 'SUCCEEDED':
        raise ValueError('百炼子任务结果未核实')
    if state.get('uploaded_url') and not same_audio_url(result.get('file_url',''), state['uploaded_url']):
        raise ValueError('任务返回的音频URL与本次提交不一致')
    return trusted_media_url(result['transcription_url'])


def recognize(client,cfg,audio,entry,names):
    model = settings(cfg)['model']
    timeout = float(cfg.get('asr', {}).get('timeout_seconds', 600))
    if not math.isfinite(timeout) or not 1 <= timeout <= 900:
        raise ValueError('ASR等待超时须为1–900秒')
    if model in REALTIME_MODELS:
        return recognize_realtime(client, cfg, audio, entry, names, model, timeout)
    state_path=entry/'task.json';state=read_json(state_path,{})
    raw_path=entry/'asr_raw.json'
    if verified_file(raw_path,state.get('raw_sha256')):return read_json(raw_path)
    if state.get('status') == 'rejected':
        raise DefiniteFailure(state.get('error', '百炼明确拒绝任务'))
    if state.get('status') in {'FAILED','CANCELED','CANCELLED'}:
        raise DefiniteFailure('此前的百炼任务已确认失败: '+state['status'])
    if not state.get('task_id'):
        if state.get('status')=='submitting':raise ValueError('ASR提交结果未知，禁止自动重发；核实服务端任务后使用recover-task')
        vocabulary_id=ensure_vocabulary(client,cfg,names) if names else None
        params=recognition_parameters(model)
        if vocabulary_id:params['vocabulary_id']=vocabulary_id
        if not state.get('uploaded_url') or state.get('expires_at',0)<time.time()+300:
            source_audio = prepared_audio(audio, entry, 8000) if sample_rate(model) == 8000 else audio
            try:
                with timing.span('asr_upload_policy'):
                    policy=client.request('GET','/uploads',params={'action':'getPolicy','model':model})['data']
                if source_audio.stat().st_size>min(int(policy['max_file_size_mb'])*1024*1024,1024**3):
                    raise DefiniteFailure('音频超过该模型的上传限制')
                obj=policy['upload_dir']+'/'+file_hash(source_audio)[:24]+source_audio.suffix
                fields={'OSSAccessKeyId':policy['oss_access_key_id'],'Signature':policy['signature'],'policy':policy['policy'],
                        'key':obj,'success_action_status':'200','x-oss-object-acl':policy['x_oss_object_acl'],
                        'x-oss-forbid-overwrite':str(policy['x_oss_forbid_overwrite']).lower()}
                with source_audio.open('rb') as source,timing.span('asr_upload'):
                    uploaded=requests.post(trusted_media_url(policy['upload_host']),data=fields,
                        files={'file':(Path(obj).name,source,'application/octet-stream')},timeout=60,allow_redirects=False)
                if uploaded.status_code not in (200,201,204):
                    raise ValueError('百炼音频上传失败 HTTP '+str(uploaded.status_code))
            finally:
                if source_audio != audio:
                    source_audio.unlink(missing_ok=True)
            state.update(status='uploaded',model=model,uploaded_url='oss://'+obj,expires_at=time.time()+48*3600)
            private_json(state_path,state)
        state.update(status='submitting',parameters=params);private_json(state_path,state)
        file_url = state['uploaded_url']
        try:
            with timing.span('asr_submit'):
                submitted=client.request('POST','/services/audio/asr/transcription',headers={
                    'X-DashScope-Async':'enable','X-DashScope-OssResourceResolve':'enable'},
                    json={'model':model,'input':{'file_urls':[file_url]},'parameters':params})
        except APIError as exc:
            rejected_receipt(state_path,state,exc)
            if exc.definite_rejection:
                raise DefiniteFailure(str(exc)) from None
            raise
        state.update(task_id=submitted['output']['task_id'],request_id=submitted.get('request_id'),status='submitted')
        private_json(state_path,state)
    deadline=time.monotonic()+timeout
    with timing.span('asr_poll'):
        while not state.get('result_url'):
            try:
                response = query_task(client, state['task_id'])
            except APIError as exc:
                raise RuntimeError('百炼任务查询失败，保留task_id，仅继续查询: '+str(exc)) from None
            output=response['output'];status=output['task_status']
            state.update(status=status,usage=response.get('usage'),request_id=response.get('request_id'))
            private_json(state_path,state)
            if status=='SUCCEEDED':
                state['result_url'] = result_url(output, state)
                private_json(state_path,state)
                break
            if status in {'FAILED','CANCELED','CANCELLED'}:
                code = safe_error(str(output.get('code', '')), client.credential)
                raise DefiniteFailure('百炼任务明确失败: '+status+(' ['+code+']' if code else ''))
            if status not in {'PENDING','RUNNING'}:
                raise RuntimeError('百炼任务状态未核实: '+status+'；保留task_id，不重发')
            if time.monotonic()>=deadline:raise ValueError('百炼识别仍在等待；task_id已保存，resume仅继续查询')
            time.sleep(2)
    with timing.span('asr_result_download'):
        response=requests.get(trusted_media_url(state['result_url']),timeout=client.timeout,allow_redirects=False)
        if response.status_code!=200:raise ValueError('百炼结果下载失败；resume仅重试下载，结果链接通常24小时过期')
        raw=response.json()
    return archive_raw(raw, client.credential, raw_path, state_path, state)


def transcribe_attempt(job,cfg):
    """Return failure certainty so callers only move on after a definitive rejection."""
    import subtitle_review
    model = cfg.get('asr', {}).get('model', MODEL)
    try:
        audio=subtitle_review.audio_path(job);audio_sha=file_hash(audio);ident=identity(cfg)
        names=bailian_hotwords.vocabulary(cfg);prompt=bailian_hotwords.prompt(cfg)
        signature={'audio_sha256':audio_sha,'backend_identity':ident,'hotwords':names,'settings':cfg.get('asr',{})}
        cache_key=digest(signature);entry=shared_album.album_root(cfg)/'asr'/cache_key
        cached=entry/'transcript.json'
        with file_lock(entry/'asr.lock'):
            record=read_json(entry/'record.json',{})
            if not verified_file(cached,record.get('sha256')):
                client=Client(cfg)
                # Account-specific task receipts avoid querying another account's in-flight task.
                task_entry=remote_entry(cfg,audio_sha,names,client.credential);task_entry.mkdir(parents=True,exist_ok=True)
                with timing.span('asr_cloud_queue'):GATE.acquire()
                try:
                    with file_lock(task_entry/'request.lock'):
                        raw=recognize(client,cfg,audio,task_entry,names)
                finally:GATE.release()
                if file_hash(audio)!=audio_sha or bailian_hotwords.vocabulary(cfg)!=names:raise ValueError('识别期间音频或人名词典发生变化')
                duration = subtitle_review.duration_us(audio)
                try:
                    normalized = normalize(raw, model)
                    subtitle_review.units_from_asr(normalized, duration)
                except (KeyError, TypeError, ValueError) as exc:
                    raise DefiniteFailure('模型已返回结果，但没有可用的字幕时码：' + str(exc)) from None
                atomic_json(cached,normalized)
                atomic_json(entry/'record.json',{'sha256':file_hash(cached),'key':cache_key,
                    'raw_path':str(task_entry/'asr_raw.json'),'raw_sha256':file_hash(task_entry/'asr_raw.json'),
                    'usage':read_json(task_entry/'task.json',{}).get('usage')})
                record=read_json(entry/'record.json')
            else:timing.emit('asr_cache_hit',0)
            if file_hash(audio)!=audio_sha or bailian_hotwords.vocabulary(cfg)!=names:raise ValueError('识别期间输入变化，旧稿未覆盖')
            raw=Path(record.get('raw_path',''))
            if not verified_file(raw,record.get('raw_sha256')):raise ValueError('百炼缓存缺少有效原始响应，不能仅凭转写文件放行')
            atomic_copy(raw,job/'bailian_asr_raw.json');atomic_copy(cached,job/'final_transcript.json')
            atomic_json(job/'final_transcript.meta.json',{'schema':1,'request_hash':cache_key,
                'audio_sha256':audio_sha,'transcript_sha256':file_hash(cached),'backend_identity':ident,
                'asr_settings_hash':digest(cfg.get('asr',{})),'prompt_hash':digest(prompt),
                'hotwords':names,'usage':record.get('usage')})
        return {'status':'succeeded','model':model,'error':''}
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,requests.RequestException) as exc:
        # Do not emit request headers, signed URLs, credentials or raw network exceptions.
        definite = isinstance(exc,DefiniteFailure) or (isinstance(exc,APIError) and exc.definite_rejection)
        return {'status':'failed' if definite else 'unresolved','model':model,
                'error':safe_error(type(exc).__name__ if isinstance(exc,requests.RequestException) else exc,
                                   os.environ.get('DASHSCOPE_API_KEY',''))}


def transcribe(job,cfg):
    result = transcribe_attempt(job,cfg)
    if result['status'] == 'succeeded':
        return ''
    return '百炼ASR未完成，保留原任务和旧稿: '+result['error']

def recover_task(job,cfg,task_id):
    import subtitle_review
    if settings(cfg)['model'] in REALTIME_MODELS:
        raise ValueError('百炼实时任务没有 REST 查询接口，保留原回执')
    if not re.fullmatch(r'[A-Za-z0-9-]{8,128}',task_id):raise ValueError('task_id格式无效')
    client=Client(cfg);audio=subtitle_review.audio_path(job);names=bailian_hotwords.vocabulary(cfg)
    entry=remote_entry(cfg,file_hash(audio),names,client.credential)
    with file_lock(entry/'request.lock'):
        path=entry/'task.json';state=read_json(path,{})
        if state.get('status')!='submitting' or not state.get('uploaded_url'):raise ValueError('当前输入没有待核实提交，不替换已有任务')
        response=query_task(client,task_id)
        output=response['output']
        if output.get('task_status') not in {'SUCCEEDED','PENDING','RUNNING'}:raise ValueError('指定任务不可恢复')
        results=output.get('results',[])
        if results and any(not same_audio_url(x.get('file_url',''),state['uploaded_url']) for x in results):raise ValueError('指定任务不属于本次音频')
        state.update(task_id=task_id,status='recovered');private_json(path,state)
    return {'status':'recovered','task_id':task_id,'note':'resume继续查询/下载，不重新提交'}
