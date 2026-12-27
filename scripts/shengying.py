#!/usr/bin/env python3
"""Modal SDK record reads + direct Modal media. Credentials live only in process memory."""
import argparse
import http.client
from concurrent.futures import ThreadPoolExecutor
import json
import mimetypes
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

VERSION = "3.2.0"

class SafeError(Exception):
    pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def load_api_key():
    source = 'SHENGYING_API_KEY'
    key = os.environ.get(source)
    if not key:
        for folder in ('shengying', 'shengying-h3'):
            source = f'~/.config/{folder}/config.json'
            try:
                with Path(source).expanduser().open(encoding='utf-8-sig') as stream:
                    if os.name == 'posix' and os.fstat(stream.fileno()).st_mode & 0o077:
                        raise SafeError(f'{source} 权限过宽，请设为 0600')
                    config = json.load(stream)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, RecursionError):
                raise SafeError(f'无法读取 {source}，请检查权限和 JSON 格式') from None
            key = config.get('api_key') if isinstance(config, dict) else None
            break
        else:
            raise SafeError('请配置 SHENGYING_API_KEY 或 ~/.config/shengying/config.json 的 api_key')
    if not isinstance(key, str) or not re.fullmatch(r'syak_[a-f0-9]{64}', key):
        raise SafeError(f'{source} 中的声影 API Key 无效')
    return key


def public_source(value):
    """A persistent external address must not carry temporary credentials."""
    try:
        u = urllib.parse.urlsplit(value)
        if (isinstance(value, str) and value.startswith('https://') and len(value) <= 8192
                and u.hostname and '.' in u.hostname and u.port in (None, 443)
                and not re.search(r'[?#@\\\s]', value) and not u.hostname.endswith('.local')
                and not re.fullmatch(r'[0-9.]+', u.hostname)):
            return value
    except (TypeError, ValueError, AttributeError):
        pass
    raise SafeError('请提供无凭据、无查询参数的公开 HTTPS 地址')


class Client:
    def __init__(self):
        self.key = load_api_key()
        self.base = 'https://modalweb.qiumuai.com'
        self.http = urllib.request.build_opener(NoRedirect())
        self.http.addheaders = [('User-Agent', 'ShengyingSkill/' + VERSION)]
        self.config = None
        self.index_session = None
        self.index_auth = None

    def request(self, url, method='GET', data=None, key=None, headers=None):
        h = dict(headers or {})
        if key:
            h['Authorization'] = 'Bearer ' + key
        if isinstance(data, dict):
            data = json.dumps(data).encode()
            h['Content-Type'] = 'application/json'
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        # Only replay read-only requests. Claims, uploads and inference are single-shot.
        reading = method == 'GET' and data is None
        # Only retry 500 on idempotent reference lookups. Never include the
        # actual URL, query, response body or authorization in diagnostics.
        reference = reading and re.fullmatch(r'/files/[^/]+', urllib.parse.urlsplit(url).path)
        transient = (408, 502, 503, 504) + ((500,) if reference else ())
        for attempt in range(2 if reading else 1):
            try:
                with self.http.open(req, timeout=30 if reading else 120) as response:
                    return json.load(response)
            except urllib.error.HTTPError as exc:
                exc.close()
                if not reading or attempt or exc.code not in transient:
                    if reference:
                        hint = {410: '素材不可用，请核对原件和有效期', 401: '请核对模型服务授权'}.get(
                            exc.code, '素材查询失败，请先查询原任务状态')
                        raise SafeError(f'GET /files/{{file_id}} 返回 HTTP {exc.code}，{hint}') from None
                    raise SafeError(f'接口返回 HTTP {exc.code}，请核对权限或原任务状态') from None
            except (OSError, http.client.HTTPException, ValueError) as exc:
                if not reading or attempt or isinstance(exc, ValueError):
                    raise SafeError('网络或响应异常，涉及提交时只查询原任务，勿重新生成') from None
            time.sleep(0.35)

    def cloud(self, path, method='GET', data=None):
        if not path.startswith('/records/'):
            return self.request(self.base+'/api/agent'+path, method, data, self.key)
        import drive
        if self.config is None:
            self.config = self.cloud('/config')
        if self.index_auth is None:
            self.index_auth = self.cloud('/drive', 'POST', {})
            self.index_session = drive.Connection()
        route = path[len('/records'):]
        request = dict(owner=self.config['user']['id'], route=route,
                       deployments={d['id']:d['module'] for d in self.config['deployments']})
        request.update(method=method, query=data, source='agent')
        try:
            return drive.run(self.index_auth, connection=self.index_session, op='records', request=request)
        except drive.DriveError as exc:
            raise SafeError(str(exc)) from None

    def deployment(self, module=None, deployment_id=None):
        if self.config is None:
            self.config = self.cloud('/config')
        rows = self.config['deployments']
        d = next((x for x in rows if (x['id'] == deployment_id if deployment_id else x['module'] == module)), None)
        if not d:
            raise SafeError('所需部署未授权或已移除；请检查账号和模型授权')
        u = urllib.parse.urlsplit(d['base_url'])
        if u.scheme != 'https' or not u.hostname or not u.hostname.endswith('.modal.run') or u.username or u.password or u.query or u.fragment or u.path not in ('', '/'):
            raise SafeError('模型配置无效')
        return d

    def model(self, d, path, method='GET', data=None, headers=None):
        return self.request(d['base_url']+path, method, data, d['api_key'], headers)

    def signed(self, url, d):
        u = urllib.parse.urlsplit(url)
        q = urllib.parse.parse_qs(u.query)
        if (u.scheme != 'https' or u.netloc != urllib.parse.urlsplit(d['base_url']).netloc
                or u.username or u.password or u.fragment
                or not re.fullmatch(r'/(files|image/generations|audio/speech|video/generations)/[a-f0-9]{32}(?:\.[a-z0-9]+)?/download', u.path)
                or not re.fullmatch(r'[a-f0-9]{64}', q.get('signature', [''])[0])
                or not q.get('expires', [''])[0].isdigit()
                or int(q['expires'][0]) <= time.time()):
            raise SafeError('模型返回了无效或过期的下载链接')
        return url

    def models(self, selected=None):
        if getattr(self, 'config', None) is None:
            self.config = self.cloud('/config')
        modules = list(dict.fromkeys(r['module'] for r in self.config['deployments']))
        if selected:
            modules = [selected]
        targets = [(m, self.deployment(module=m)) for m in modules]

        def probe(pair):
            module, d = pair
            try:
                health = self.model(d, '/health')
                if not isinstance(health, dict):
                    raise SafeError('模型状态响应异常')
                result = {k: health[k] for k in (
                    'client_task_id', 'voice_design', 'image_to_image', 'multi_reference',
                    'max_reference_images', 'generation_modes', 'task_types', 'durations', 'aspect_ratios') if k in health}
                result['reachable'] = True
                return module, result
            except SafeError:
                return module, {'reachable': False}

        with ThreadPoolExecutor(max_workers=3) as pool:
            return {'models': dict(pool.map(probe, targets))}

    def asset_url(self, a):
        source = self.deployment(deployment_id=a['deployment_id'])
        data = self.model(source, '/files/'+a['file_id'])
        if data['file_id'] != a['file_id']:
            raise SafeError('素材编号不匹配')
        return self.signed(data['url'], source)

    def save_asset(self, asset_id, out):
        for a in self.cloud('/records/assets')['assets']:
            if a['id'] == asset_id:
                return self.download(self.asset_url(a), out)
        raise SafeError('素材不存在或已过期')

    def upload(self, module, kind, file):
        d = self.deployment(module=module)
        p = Path(file).resolve()
        size = p.stat().st_size
        if not 0 < size <= 500_000_000:
            raise SafeError('文件大小须在 1–500,000,000 字节之间')
        mime = mimetypes.guess_type(p.name)[0] or {'video':'video/mp4','audio':'audio/wav','image':'image/png'}[kind]
        if kind not in {'voice':['audio'], 'image':['image'], 'shuziren':['audio','video'],
                        'video':['audio','video','image']}[module] or not mime.startswith(kind+'/'):
            raise SafeError('素材类型与模块或文件不匹配')
        if module == 'image' and (size > 20*1024*1024 or mime not in ('image/png','image/jpeg','image/webp')):
            raise SafeError('图片须为 20 MB 以内的 PNG、JPEG 或 WebP')
        query = urllib.parse.urlencode({'filename':p.name,'kind':kind})
        # urllib streams the file, no local business index or binary cache.
        with p.open('rb') as f:
            data = self.model(d, '/files?'+query, 'POST', f, {'Content-Type':mime,'Content-Length':str(size)})
        return self.cloud('/records/assets','POST',{'module':module,'kind':kind,'file_id':data['file_id'],'name':p.name,'size':size,'content_type':mime,'deployment_id':d['id']})

    def upload_voice(self, module, name, text, file):
        if module not in ('vox', 'qwen'):
            raise SafeError('音色模块无效')
        name, text = name.strip(), text.strip()
        if not name or len(name) > 70:
            raise SafeError('音色名称须为 1–70 个字符')
        if not text or len(text) > 1000:
            raise SafeError('样音原文须为 1–1000 个字符')
        p = Path(file).resolve()
        size, suffix = p.stat().st_size, p.suffix.lower()
        if suffix not in ('.wav', '.mp3'):
            raise SafeError('音色仅支持 WAV 或 MP3 音频')
        if not 0 < size <= 20 * 1024 * 1024:
            raise SafeError('音色文件须大于 0 且不超过 20 MB')
        d = self.deployment(module=module)
        if not self.model(d, '/health').get('upload_voice'):
            raise SafeError('当前音色部署需更新，以支持上传音色')
        task_id = uuid.uuid4().hex
        query = urllib.parse.urlencode({'task_id': task_id, 'filename': 'voice' + suffix})
        result = self.model(d, '/audio/voices?' + query, 'POST', p.read_bytes(),
                            {'Content-Type': 'application/octet-stream', 'Content-Length': str(size)})
        if result.get('task_id') != task_id or result.get('status') != 'completed' or not isinstance(result.get('audio'), dict):
            raise SafeError('音色上传响应异常')
        try:
            return self.cloud('/records/voices', 'POST', {
                'module': module, 'deployment_id': d['id'], 'task_id': task_id,
                'name': name, 'text': text, 'audio': result['audio'],
            })
        except SafeError:
            raise SafeError('音频已上传到 Modal，但声影记录保存失败；请刷新 voices 核对，避免重复上传') from None

    def reserve(self, payload):
        payload = dict(payload)
        for field, target in (('reference_images','reference_ids' if payload['module']=='image' else 'image_ids'),
                              ('reference_videos','video_ids'), ('reference_audios','audio_ids'),
                              ('audio','audio_id'), ('video','video_id'), ('image','image_id'),
                              ('first_frame','first_id'), ('last_frame','last_id')):
            if field in payload:
                if target in payload:
                    raise SafeError('请勿重复指定素材')
                payload[target] = payload.pop(field)

        fields = {
            'vox': 'name prompt text language',
            'qwen': 'name prompt text language',
            'voice': 'audio_id voice_task_id text reference_text speed',
            'image': 'task_type prompt aspect_ratio seed reference_ids reference_id second_reference_id strength',
            'video': ('task_type prompt aspect_ratio width height seed duration generation_mode image_id '
                      'image_task_id first_id last_id image_ids video_ids audio_ids'),
            'shuziren': 'audio_id video_id resolution',
        }
        if set(payload) - {'request_id', 'module'} - set(fields[payload['module']].split()):
            raise SafeError('包含不支持的参数，请核对参数表')
        for value in payload.values():
            for ref in (value if isinstance(value, list) else [value]):
                if isinstance(ref, dict) and ref.get('source') == 'url':
                    public_source(ref.get('url'))
        d = self.deployment(module=payload['module'])
        # request_id must come from the authored payload, never regenerated on retry.
        if not re.fullmatch(r'[a-f0-9-]{36}', payload.get('request_id','')):
            raise SafeError('payload 中需要稳定的 request_id（UUID）；重试须使用相同值')
        return self.cloud('/records/tasks','POST',{**payload,'deployment_id':d['id']})

    def task(self, task_id):
        if not re.fullmatch(r'[a-f0-9-]{36}', task_id):
            raise SafeError('任务编号无效')
        return self.cloud('/records/tasks/'+task_id)

    @staticmethod
    def route(module):
        if module == 'image':
            return '/image/generations'
        return '/audio/speech' if module in ('voice','vox','qwen') else '/video/generations'

    def submission(self, t, d):
        p = t['payload']
        if t['module'] in ('vox','qwen'):
            return dict(prompt=p['prompt'],text=p['text'],language=p.get('language','Auto'))
        def design_url():
            sample = self.task(p['voice_task_id'])
            if sample['module'] not in ('vox','qwen') or sample['status'] != 'completed':
                raise SafeError('音色不可用')
            source = self.deployment(deployment_id=sample['deployment_id'])
            data = self.model(source, '/audio/speech/'+sample['modal_id'])
            if data.get('task_id') != sample['modal_id'] or data.get('status') != 'completed':
                raise SafeError('音色状态异常')
            return self.signed(data['audio_url'],source)
        assets = None
        def url(ref):
            nonlocal assets
            if isinstance(ref, dict):
                if ref.get('source') == 'drive':
                    import drive
                    try:
                        info = drive.run(self.cloud('/drive', 'POST', {}), op='url', remote=ref['path'])
                    except drive.DriveError as exc:
                        raise SafeError(str(exc)) from None
                    if ref.get('version', info['version']) != info['version']:
                        raise SafeError('云盘文件已更新，请重新选择')
                    return info['url']
                if ref.get('source') == 'task':
                    sample = self.task(ref['task_id'])
                    source = self.deployment(deployment_id=sample['deployment_id'])
                    data = self.model(source, self.route(sample['module'])+'/'+sample['modal_id'])
                    if data.get('task_id') != sample['modal_id'] or data.get('status') != 'completed':
                        raise SafeError('引用作品不可用')
                    return self.signed(data.get('image_url') or data.get('video_url') or data.get('audio_url'), source)
                if ref.get('source') == 'url':
                    return public_source(ref['url'])
                ref = ref['asset_id']
            if assets is None:
                assets = {x['id']:x for x in self.cloud('/records/assets')['assets']}
            a = assets.get(ref)
            if not a:
                raise SafeError('素材不存在或已过期')
            return self.asset_url(a)

        def many(refs):
            nonlocal assets
            if any(isinstance(r, str) or r.get('source') == 'asset' for r in refs):
                assets = {x['id']:x for x in self.cloud('/records/assets')['assets']}
            keys = [json.dumps(r, sort_keys=True) for r in refs]
            unique = dict(zip(keys, refs))
            with ThreadPoolExecutor(max_workers=4) as pool:
                resolved = dict(zip(unique, pool.map(url, unique.values())))
            return [resolved[key] for key in keys]

        if t['module'] == 'image':
            w, h = {'1:1':(1024,1024),'16:9':(1280,720),'9:16':(720,1280)}[p['aspect_ratio']]
            q = dict(prompt=p['prompt'].strip(), width=w, height=h, seed=p['seed'])
            refs = p.get('reference_ids') or [p[k] for k in ('reference_id','second_reference_id') if k in p]
            if refs:
                q['reference_image_urls'] = many(refs)
        elif t['module'] == 'shuziren':
            video, audio = many([p['video_id'],p['audio_id']])
            q = dict(resolution=p['resolution'], video_url=video, audio_url=audio)
        elif t['module'] == 'voice':
            q = {k:p[k] for k in ('text','reference_text','speed')}
            q['reference_audio_url'] = design_url() if 'voice_task_id' in p else url(p['audio_id'])
        else:
            q = {k:p[k] for k in ('task_type','prompt','duration')}
            ratio = p.get('aspect_ratio') or ('16:9' if p.get('width') == 1280 else '9:16')
            w, h = (1280,720) if ratio == '16:9' else (720,1280)
            q.update(aspect_ratio=ratio, width=w, height=h)
            if p.get('generation_mode', 'fast') != 'fast':
                q['generation_mode'] = p['generation_mode']
            if p['task_type'] == 'image_to_video' and 'image_task_id' in p:
                image = self.task(p['image_task_id'])
                if image['module'] != 'image' or image['status'] != 'completed':
                    raise SafeError('图片作品不可用')
                source = self.deployment(deployment_id=image['deployment_id'])
                data = self.model(source, '/image/generations/'+image['modal_id'])
                if data['task_id'] != image['modal_id']:
                    raise SafeError('图片任务编号不匹配')
                q['image_url'] = self.signed(data['image_url'], source)
            if 'seed' in p:
                q['seed'] = p['seed']
            for dest,src in [('image_url','image_id'),('first_frame_url','first_id'),('last_frame_url','last_id')]:
                if src in p and p['task_type'] == ('image_to_video' if src == 'image_id' else 'first_last_frame'):
                    q[dest] = url(p[src])
            if p['task_type'] == 'reference_to_video':
                groups = [('reference_image_urls','image_ids'),('reference_video_urls','video_ids'),('reference_audio_urls','audio_ids')]
                inputs = [x for _,src in groups for x in p.get(src,[])]
                urls = iter(many(inputs))
                for dest,src in groups:
                    q[dest] = [next(urls) for _ in p.get(src,[])]
        return q

    def submit(self, task_id):
        t = self.task(task_id)
        if t['status'] != 'reserved':
            return self._sync_status(task_id, t)  # Recovery is GET-only at Modal.
        d = self.deployment(deployment_id=t['deployment_id'])
        health = self.model(d, '/health')
        p = t['payload']
        if (t['module'] == 'video' and p.get('generation_mode', 'fast') != 'fast'
                and p['generation_mode'] not in health.get('generation_modes', [])):
            raise SafeError('当前部署不支持所选视频模式，请更新视频服务')
        if t['module'] == 'image' and p.get('task_type') == 'image_to_image':
            if (not health.get('image_to_image')
                    or ('second_reference_id' in p and not health.get('multi_reference'))
                    or len(p.get('reference_ids', [])) > health.get('max_reference_images', 0)):
                raise SafeError('当前部署不支持所选参考图参数，请更新图片服务')
        if (t['module'] == 'shuziren' or t['module'] == 'image' and p.get('task_type') == 'image_to_image') and not health.get('url_inputs'):
            raise SafeError('请先更新模型以支持 HTTPS 素材')
        if not health.get('client_task_id'):
            raise SafeError('管理员需先更新模型，以支持稳定任务编号')
        q = self.submission(t, d)  # Resolve and validate materials before claiming.
        try:
            claim = self.cloud('/records/tasks/'+task_id+'/claim','POST',{})
            t = claim['task']
            if not claim['should_submit']:
                return t
        except (SafeError, KeyError, TypeError):
            raise SafeError('任务 '+task_id+' 领取结果待确认，请先用 status 查询原任务') from None
        q['task_id' if t['module'] == 'image' else 'client_task_id'] = t['modal_id']
        try:
            data = self.model(d, self.route(t['module']), 'POST', q)
            if data['task_id'] != t['modal_id']:
                raise SafeError('执行编号不匹配')
            return self.cloud('/records/tasks/'+task_id+'/state','POST',data if data.get('status') == 'completed' else {'task_id':t['modal_id'],'status':data.get('status','queued')})
        except Exception:
            try:
                self.cloud('/records/tasks/'+task_id+'/state','POST',{'task_id':t['modal_id'],'status':'uncertain','error':'提交结果待确认，只查询原任务，不重复生成'})
            except Exception:
                pass
            raise SafeError('任务 '+task_id+' 提交结果待确认；运行 status 查询，不要新建任务') from None

    def voices(self):
        voices, pending = [], []
        for t in self.cloud('/records/tasks')['tasks']:
            if t['module'] not in ('vox','qwen') or t['status'] in ('failed','expired','deleted','reserved'):
                continue
            if t['status'] != 'completed' and t.get('modal_id'):
                try:
                    t = self.status(t['id'])
                except SafeError:
                    pending.append(t['id'])
                    continue
            if t['status'] == 'completed' and t['expires_at'] > time.time()*1000:
                voices.append(t)
            elif t['status'] not in ('completed','failed','expired','deleted'):
                pending.append(t['id'])
        return {'voices':voices,'pending':pending}

    def status(self, task_id, download=None):
        return self._sync_status(task_id, self.task(task_id), download)

    def _sync_status(self, task_id, t, download=None):
        if not t.get('modal_id') or t['status'] in ('failed','expired','deleted'):
            if download:
                raise SafeError('任务尚无可下载结果')
            return t
        d = self.deployment(deployment_id=t['deployment_id'])
        data = self.model(d, self.route(t['module'])+'/'+t['modal_id'])
        if data.get('task_id') != t['modal_id']:
            raise SafeError('执行编号不匹配')
        result = self.cloud('/records/tasks/'+task_id+'/state','POST',data)
        if download:
            if data.get('status') != 'completed':
                raise SafeError('任务未完成')
            return self.download(self.signed(data.get('audio_url') or data.get('video_url') or data.get('image_url'),d), download)
        return result

    def download(self, url, output):
        # Explicit user-selected artifact, never an authoritative metadata cache.
        if callable(output):
            return output(self.http, url)
        p = Path(output).absolute()
        created = False
        try:
            # Open first so an existing user's file is never modified or deleted.
            with p.open('xb') as f:
                created = True
                with self.http.open(urllib.request.Request(url),timeout=120) as response:
                    import shutil
                    expected = response.headers.get('Content-Length')
                    shutil.copyfileobj(response,f,1024*1024)
                    if not f.tell() or (expected is not None and f.tell() != int(expected)):
                        raise SafeError('下载不完整')
        except BaseException as exc:
            if created:
                p.unlink(missing_ok=True)
            if not isinstance(exc, Exception):
                raise
            raise SafeError('下载失败或目标已存在；不会重新生成') from None
        return {'saved_to':str(p)}


def main():
    parser = argparse.ArgumentParser(description="声影通用创作工具")
    parser.add_argument('--version', action='version', version=VERSION)
    sub = parser.add_subparsers(dest='cmd', required=True)
    sub.add_parser('models').add_argument('--module', choices=['voice','video','image','shuziren','vox','qwen'])
    for command in ('whoami', 'assets', 'tasks', 'voices', 'uuid', 'reserve'):
        sub.add_parser(command)
    upload = sub.add_parser('upload')
    upload.add_argument('--module', choices=['voice','video','image','shuziren'], required=True)
    upload.add_argument('--kind', choices=['audio','video','image'], required=True)
    upload.add_argument('--file', required=True)
    voice = sub.add_parser('upload-voice')
    voice.add_argument('--module', choices=['vox','qwen'], required=True)
    voice.add_argument('--name', required=True)
    voice.add_argument('--text', required=True)
    voice.add_argument('--file', required=True)
    for command in ('submit','status','download','download-asset','inspect'):
        x = sub.add_parser(command)
        x.add_argument('--asset' if command == 'download-asset' else '--task', required=True)
        if command.startswith('download'):
            x.add_argument('--out', required=True)
    drive_parser = sub.add_parser('drive').add_subparsers(dest='op', required=True)
    drive_parser.add_parser('url').add_argument('remote')
    for op in ('ls','read','write','upload','download','mkdir','rm','save-task','save-asset'):
        cmd = drive_parser.add_parser(op)
        if op in ('upload','save-task','save-asset'):
            cmd.add_argument('source')
        cmd.add_argument('remote')
        if op == 'ls':
            cmd.add_argument('more', nargs='*')
        if op == 'download':
            cmd.add_argument('target')
        if op in ('upload','write'):
            cmd.add_argument('--overwrite', action='store_true')
        if op == 'rm':
            cmd.add_argument('--confirm', action='store_true', required=True)
    args = parser.parse_args()
    try:
        if args.cmd == 'uuid':
            import uuid
            print(json.dumps({'request_id': str(uuid.uuid4())}))
            return 0
        c = Client()
        if args.cmd in ('download', 'download-asset') and os.path.lexists(args.out):
            raise SafeError('目标已存在，请更换文件名')
        if args.cmd == 'drive' and args.op == 'download' and os.path.lexists(args.target):
            raise SafeError('目标已存在，请更换文件名')
        if args.cmd == 'drive':
            import drive
            credentials = c.cloud('/drive','POST',{})
            opts = dict(op=args.op, remote=args.remote, overwrite=getattr(args,'overwrite',False))
            if args.op == 'ls' and args.more:
                opts.update(op='list_many', names=[args.remote, *args.more])
            if args.op == 'upload':
                opts['local'] = args.source
            if args.op == 'download':
                opts['local'] = args.target
            if args.op == 'write':
                opts['data'] = sys.stdin.buffer.read()
            if args.op in ('save-task','save-asset'):
                opts.update(op='write', data=(c.status if args.op=='save-task' else c.save_asset)(args.source, drive.fetch))
            try:
                result = drive.run(credentials, **opts)
                if args.op == 'save-task':
                    try:
                        c.cloud('/records/tasks/'+args.source+'/saved','POST',{'path':result['path']})
                    except SafeError:
                        result['warning'] = '文件已经保存，创作记录未更新。无需再次生成或上传。'
            except drive.DriveError as exc:
                raise SafeError(str(exc)) from None
        elif args.cmd == 'whoami':
            result = c.cloud('/me')
        elif args.cmd == 'models':
            result = c.models(args.module)
        elif args.cmd in ('assets','tasks'):
            result = c.cloud('/records/'+args.cmd)
        elif args.cmd == 'voices':
            result = c.voices()
        elif args.cmd == 'upload':
            result = c.upload(args.module,args.kind,args.file)
        elif args.cmd == 'upload-voice':
            result = c.upload_voice(args.module,args.name,args.text,args.file)
        elif args.cmd == 'reserve':
            result = c.reserve(json.load(sys.stdin))
        elif args.cmd == 'submit':
            result = c.submit(args.task)
        elif args.cmd == 'inspect':
            result = c.task(args.task)
        elif args.cmd == 'download-asset':
            result = c.save_asset(args.asset,args.out)
        else:
            result = c.status(args.task, args.out if args.cmd == 'download' else None)
        print(json.dumps(result, ensure_ascii=False, default=str))
    except SafeError as exc:
        print(json.dumps({'error':str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception:
        print('{"error":"输入、文件或响应异常，请检查原任务，勿重复生成"}', file=sys.stderr)
        return 1
    return 0

if __name__ == '__main__':
    sys.exit(main())
