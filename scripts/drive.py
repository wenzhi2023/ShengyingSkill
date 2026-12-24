"""Shared Skill / Tauri Volume and Dict adapter. JSON messages with optional binary preview frames."""
import io
import json
import sys
from pathlib import Path

MARKER = '.shengying-folder'
POSTERS = '.shengying-thumbnails-v1'
IMAGE_EXT = {'.png','.jpg','.jpeg','.webp','.gif','.bmp','.avif','.heic','.tiff'}
VIDEO_EXT = {'.mp4':'mov','.mov':'mov','.m4v':'mov','.webm':'matroska','.mkv':'matroska','.avi':'avi'}
MAX_POSTER = 256 * 1024
LIMIT = 2 * 1024 * 1024


class DriveError(Exception):
    pass


def path(value):
    parts = value.strip('/').split('/') if value.strip('/') else []
    if any(p in ('', '.', '..', MARKER, POSTERS) or any(c in p for c in '\\\x00*?[]\r\n') for p in parts):
        raise DriveError('路径包含保留字符或无效目录')
    return '/' + '/'.join(parts)


def poster_path(name):
    import hashlib
    # One private namespace, distinct keys for equal basenames in different folders.
    return '/' + POSTERS + '/' + hashlib.sha256(name.encode('utf8')).hexdigest() + '.jpg'


def make_poster(name, source):
    """Use the already available local file/bytes. Never fetch a URL or write a local cache."""
    from PIL import Image, ImageOps
    suffix = Path(name).suffix.lower()
    bounds = (480, 320)
    if suffix in VIDEO_EXT:
        import av
        with av.open(source, format=VIDEO_EXT[suffix], options={'protocol_whitelist':'pipe'}) as movie:
            stream = movie.streams.video[0]
            stream.thread_count = 1
            if not 0 < stream.width * stream.height <= 40_000_000:
                raise ValueError('invalid dimensions')
            frame = next(movie.decode(stream))
            ratio = min(1, bounds[0]/frame.width, bounds[1]/frame.height)
            image = frame.reformat(width=max(1, int(frame.width*ratio)),
                                   height=max(1, int(frame.height*ratio)), format='rgb24').to_image()
            rotation = getattr(frame, 'rotation', 0)
            if rotation in (90, -90, 180, -180):
                image = image.rotate(rotation, expand=True)
    else:
        with Image.open(source) as original:
            if original.width * original.height > 50_000_000:
                raise ValueError('invalid dimensions')
            original.thumbnail(bounds)
            image = ImageOps.exif_transpose(original)
    image.thumbnail(bounds)
    if 'A' in image.getbands() or 'transparency' in image.info:
        rgba = image.convert('RGBA')
        image = Image.new('RGB', rgba.size, 'white')
        image.paste(rgba, mask=rgba.getchannel('A'))
    out = io.BytesIO()
    image.convert('RGB').save(out, format='JPEG', quality=80)
    if out.tell() > MAX_POSTER:
        raise ValueError('thumbnail too large')
    return out.getvalue()


def read_poster(v, name):
    import base64
    try:
        data = bytearray()
        for chunk in v.read_file(poster_path(name)):
            if len(data) + len(chunk) > MAX_POSTER:
                return None
            data.extend(chunk)
        if data.startswith(b'\xff\xd8') and data.endswith(b'\xff\xd9'):
            return base64.b64encode(data).decode('ascii')
    except Exception:
        pass  # Legacy, missing or inaccessible posters retain the file icon.
    return None


def remove_file(v, name):
    v.remove_file(name, recursive=False)
    if Path(name).suffix.lower() in IMAGE_EXT | VIDEO_EXT.keys():
        try:
            v.remove_file(poster_path(name), recursive=False)
        except FileNotFoundError:
            pass


def execute(v, op, remote, local=None, data=None, overwrite=False, names=None):
    name = path(remote)
    if op == 'remove_files':
        if not isinstance(names, list) or not names or any(
                not isinstance(n, str) or not n or '/' in n for n in names):
            raise DriveError('请选择当前目录中的文件')
        # Validate the entire selection before the first mutation.
        targets = {n: path(name.rstrip('/') + '/' + n) for n in names}
        failed = []
        for leaf, target in targets.items():
            try:
                remove_file(v, target)
            except Exception:
                failed.append(leaf)
        return {'failed': failed}
    if op == 'ls':
        items = []
        for entry in v.listdir(name):
            leaf = entry.path.rstrip('/').split('/')[-1]
            if leaf and leaf not in (MARKER, POSTERS):
                items.append(dict(name=leaf, size=entry.size, mtime=entry.mtime, directory=entry.type.name == 'DIRECTORY'))
        return {'path': name, 'items': sorted(items, key=lambda f: (not f['directory'], f['name']))}
    if name == '/':
        raise DriveError('请选择文件或子目录')
    if op == 'download':
        target = Path(local)
        f = target.open('xb')
        try:
            with f:
                v.read_file_into_fileobj(name, f)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
    elif op in ('read','preview','preview_bytes'):
        limit = LIMIT if op == 'read' else 24 * 1024 * 1024
        content = bytearray()
        for chunk in v.read_file(name):
            content.extend(chunk)
            if len(content) > limit:
                raise DriveError('文件超过预览限制，请下载')
        if op == 'preview_bytes':
            return content
        if op == 'preview':
            import base64
            return {'content': base64.b64encode(content).decode('ascii')}
        return {'text': content.decode('utf-8')}
    elif op == 'rm':
        remove_file(v, name)
    elif op == 'mkdir':
        with v.batch_upload(force=overwrite) as batch:
            batch.put_file(io.BytesIO(b'folder'), name + '/' + MARKER)
    elif op in ('upload', 'write'):
        source = Path(local) if op == 'upload' else io.BytesIO(data)
        if op == 'upload' and (source.is_symlink() or not source.is_file()):
            raise DriveError('请选择单个普通文件')
        result = {'ok': True, 'path': name}
        poster = None
        if Path(name).suffix.lower() in IMAGE_EXT | VIDEO_EXT.keys():
            try:
                with (source.open('rb') if op == 'upload' else io.BytesIO(data)) as stream:
                    poster = make_poster(name, stream)
            except Exception:
                result['warning'] = '原文件已保存，缩略图生成失败，请检查媒体格式及 Pillow、av 依赖'
                if overwrite:
                    poster = b'no-preview'  # Never display the previous version's poster.
        with v.batch_upload(force=overwrite) as batch:
            batch.put_file(source, name)
            if poster is not None:
                batch.put_file(io.BytesIO(poster), poster_path(name))
        return result
    else:
        raise DriveError('不支持的文件操作')
    return {'ok': True, 'path': name}


class Connection:
    """One desktop session. Never share SDK clients between bindings."""

    def __init__(self):
        self.binding = self.client = self.volume = self.records = None

    def close(self):
        client = self.client
        self.binding = self.client = self.volume = self.records = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass  # Never turn a successful write into a retryable error.

    def authenticated_client(self, credentials):
        import modal
        from modal.config import config
        if config['server_url'] != 'https://api.modal.com,https://api.modal2.com':
            raise DriveError('请使用官方 Modal SDK 1.6.4 默认服务地址')
        binding = (credentials['workspace'], credentials['token_id'], credentials['token_secret'])
        if self.binding != binding or self.client is None or self.client.is_closed():
            self.close()
            self.client = modal.Client.from_credentials(*binding[1:])
            self.binding = binding
        return self.client

    def connect(self, credentials, warmup=False):
        import modal
        self.authenticated_client(credentials)
        if self.volume is None:
            volume = modal.Volume.from_name('shengying-drive', client=self.client,
                                            environment_name='main', create_if_missing=not warmup)
            if warmup:
                # Resolve only the existing volume ID. Do not list files or create storage.
                try:
                    volume.hydrate(client=self.client)
                except modal.exception.NotFoundError:
                    return None
            self.volume = volume
        return self.volume


FORMATS = {
    'voice': {'audio': 'wav mp3'},
    'image': {'image': 'png jpg jpeg webp'},
    'video': {'audio': 'wav mp3 m4a flac ogg', 'image': 'png jpg jpeg webp', 'video': 'mp4 mov'},
    'shuziren': {'audio': 'wav mp3', 'video': 'mp4 mov'},
}


def sign_file(client, remote, module=None, kind=None):
    import modal
    import time
    from urllib.parse import urlsplit
    name = path(remote)
    if name == '/' or len(name.encode()) > 1500:
        raise DriveError('文件路径无效')
    if module and Path(name).suffix.lower()[1:] not in FORMATS.get(module, {}).get(kind, '').split():
        raise DriveError('文件类型不符合模型要求')
    try:
        fn = modal.Function.from_name('shengying-drive-api', 'sign', client=client, environment_name='main')
        result = fn.remote(name)
    except Exception:
        raise DriveError('签名失败，请检查云盘服务部署和网络') from None
    url = urlsplit(result.get('url', ''))
    if (url.scheme != 'https' or not url.hostname or not url.hostname.endswith('.modal.run')
            or url.username or url.password or result.get('expires', 0) <= time.time()
            or result.get('name') != Path(name).name or not 0 < result.get('size', 0) <= 500_000_000):
        raise DriveError('签名无效，文件已变更、不存在或超限')
    return result


RECORD_DICT = 'shengying-records'
WEEK = 7 * 86400000
STAGES = {'submitting':0, 'queued':1, 'preparing':2, 'downloading':2, 'waiting_gpu':3,
          'loading':4, 'processing':5, 'generating':5, 'uploading':6, 'saving':7}
FINAL = {'completed', 'expired', 'failed'}
MEDIA_FIELDS = set('format mime_type duration_seconds sample_rate channels size_bytes width height fps frame_count video_codec has_audio audio_sample_rate audio_channels audio_codec'.split())


def metadata(data):
    return {k:v for k,v in data.items() if k in MEDIA_FIELDS and isinstance(v,(str,int,float))}


def record_index(client, owner, deployments, route, query=None, method='GET', source='desktop', session=None):
    """One immutable reservation and one atomic submission right per request.
    Separate keys keep late status writes from undoing completion, save or delete.
    """
    import modal
    import re
    import time
    import uuid
    from datetime import datetime, timezone, timedelta
    from concurrent.futures import ThreadPoolExecutor

    if not isinstance(owner, str) or not owner or ':' in owner:
        raise DriveError('缺少记录归属')
    index = session.records if session is not None else None
    if index is None:
        index = modal.Dict.from_name(RECORD_DICT, client=client, environment_name='main', create_if_missing=True)
        if session is not None:
            session.records = index
    prefix = 'v1:' + owner + ':'
    now = int(time.time()*1000)
    p = query or {}
    parts = route.strip('/').split('/')
    resource = 'tasks' if parts[0]=='voices' else parts[0]
    page = route=='/assets/page'
    rid = parts[1] if len(parts)>1 and not page else ''
    action = parts[2] if len(parts)>2 else ''
    if resource not in ('tasks','assets','library') or (rid and not re.fullmatch('[a-f0-9-]{36}',rid)):
        raise DriveError('记录路径无效')

    def key(kind, identity):
        return prefix+kind+':'+identity

    def visible(row):
        return row and row.get('module') and deployments.get(row.get('deployment_id')) == row['module']

    def assemble(kind, identity, data):
        row = data.get(key(kind, identity))
        if not visible(row):
            return None
        row = dict(row)
        if kind=='tasks':
            if data.get(key('claim',identity)):
                row.update(status='submitting',modal_id=identity.replace('-',''))
                row.update(data.get(key('progress',identity)) or {})
                row.update(data.get(key('final',identity)) or {})
            row['drive_path'] = data.get(key('saved',identity))
            if row['expires_at']<=now and row['status']!='failed':
                row['status']='expired'
        elif row['expires_at']<=now:
            return None
        return row

    def lookup(kind, identity):
        kinds = [kind]
        if kind=='tasks':
            kinds += ['claim','progress','final','saved']
        keys = [key(k,identity) for k in kinds]
        with ThreadPoolExecutor(max_workers=len(keys)) as pool:
            row = assemble(kind,identity,dict(zip(keys,pool.map(index.get,keys))))
        if not row:
            raise DriveError('记录不存在、已删除或部署不可用')
        return row

    if not rid and method=='POST' and not page:
        module = p['module']
        dep = p['deployment_id']
        if not visible(p):
            raise DriveError('部署配置已变化，请刷新')
        row = dict(module=module,deployment_id=dep,created_at=now,expires_at=now+WEEK)
        if route=='/assets':
            if module not in ('voice','video','image','shuziren') or p['kind'] not in ('audio','image','video'):
                raise DriveError('素材类型无效')
            if not re.fullmatch(r'[a-f0-9]{32}(?:\.(?:wav|mp3|mp4|mov|png|jpg|jpeg|webp|m4a|flac|ogg))?',p['file_id']):
                raise DriveError('文件编号无效')
            token = 'asset:'+dep+':'+p['file_id']
            row.update({k:p[k] for k in ('name','kind','file_id','size','content_type')})
        else:
            upload = route=='/voices'
            if upload:
                if module not in ('vox','qwen') or not re.fullmatch('[a-f0-9]{32}',p['task_id']):
                    raise DriveError('音色信息无效')
                token = 'voice:'+dep+':'+p['task_id']
                payload = dict(uploaded_voice=True,name=p['name'],text=p['text'])
            else:
                try:
                    token = 'request:'+str(uuid.UUID(p['request_id']))
                except (ValueError, KeyError, TypeError, AttributeError):
                    raise DriveError('提交标识无效') from None
                payload = p
            title = str(p.get('name') or p.get('text') or p.get('prompt') or '数字人口播').strip()[:70]
            if module=='shuziren':
                ref = p.get('audio_id') or p.get('audio_url')
                name = ''
                if isinstance(ref,dict):
                    name = ref.get('path','')
                    if ref.get('task_id'):
                        name = lookup('tasks',ref['task_id'])['title']
                    ref = ref.get('asset_id')
                if ref and re.fullmatch('[a-f0-9-]{36}',ref):
                    name = lookup('assets',ref)['name']
                stamp = datetime.fromtimestamp(now/1000,timezone(timedelta(hours=8))).strftime('%Y%m%d_%H%M%S')
                base = re.sub(r'\.(wav|mp3)$','',name.replace(chr(92),'/').split('/')[-1],flags=re.I)
                base = re.sub(r'[\x00-\x1f\x7f<>:"|?*]','_',base).rstrip('. ').strip()
                title = (base[:54] or '数字人口播')+'_'+stamp
            row.update(status='reserved',payload=payload,title=title,error=None,modal_id=None,
                       metadata=None,completed_at=None,result_url=None,client_source=source,drive_path=None)
            if module in ('vox','qwen'):
                row.update(sample_text=p['text'],recoverable=False)
            if upload:
                row.update(uploaded_voice=True,status='completed',completed_at=now,
                           modal_id=p['task_id'],metadata=metadata(p['audio']))
        identity = str(uuid.uuid5(uuid.NAMESPACE_URL,prefix+token))
        row['id'] = identity
        if index.put(key(resource,identity),row,skip_if_exists=True):
            return row
        old = lookup(resource,identity)
        if old['deployment_id']!=dep or (route=='/tasks' and old['payload']!=payload):
            raise DriveError('提交标识已用于其他请求')
        return old

    if rid:
        row = lookup(resource,rid)
        status = row.get('status')
        if method=='GET':
            return row
        if method=='DELETE':
            if resource=='tasks' and status not in FINAL|{'uncertain'}:
                raise DriveError('进行中的任务不能删除')
            # Keep the reservation occupied without retaining the original payload.
            index.put(key(resource,rid),{'deleted':True})
            return {'ok':True}
        if action=='saved':
            if status!='completed' or not p['path'].startswith('/') or '..' in p['path'].split('/'):
                raise DriveError('无效的转存记录')
            index.put(key('saved',rid),p['path'])
            return {'ok':True}
        if action=='claim':
            granted = status=='reserved' and index.put(key('claim',rid),True,skip_if_exists=True)
            if granted:
                row.update(status='submitting',modal_id=rid.replace('-',''))
            elif status=='reserved':
                row = lookup(resource,rid)
            return dict(task=row,should_submit=granted)
        if action!='state' or not row['modal_id'] or p.get('task_id')!=row['modal_id']:
            raise DriveError('执行编号不匹配')
        new = p['status']
        if status in FINAL or STAGES.get(new,99)<STAGES.get(status,-1):
            return row
        if new not in FINAL and new not in STAGES and new!='uncertain':
            raise DriveError('任务状态无效')
        error = p.get('error')
        if isinstance(error,dict):
            error = error.get('message')
        if error:
            error = re.sub(r'https?://\S+', '[链接]', str(error))[:800]
        change = dict(status=new,error=error or None)
        if new=='completed':
            value = p.get('completed_at')
            done = now
            if isinstance(value,(float,int)):
                done = int(value*1000)
            elif value:
                done = int(datetime.fromisoformat(value.replace('Z','+00:00')).timestamp()*1000)
            if not row['created_at']-60000 <= done <= now+300000:
                raise DriveError('完成时间无效')
            change.update(completed_at=done,expires_at=done+WEEK,error=None,
                          metadata=metadata(p.get('audio') or p.get('video') or p.get('image') or {}))
        if new in FINAL:
            if not index.put(key('final',rid),change,skip_if_exists=True):
                return lookup(resource,rid)
        else:
            index.put(key('progress',rid),change)
        return {**row,**change}

    data = {k:v for k,v in index.items() if isinstance(k,str) and k.startswith(prefix)}
    groups = {'tasks':[], 'assets':[]}
    ids = set(p.get('ids') or [])
    cursor = p.get('cursor')
    for k in data:
        kind,_,identity = k[len(prefix):].partition(':')
        if kind not in groups or resource not in ('library',kind):
            continue
        row = assemble(kind,identity,data)
        if not row:
            continue
        if kind=='assets':
            if ids and identity not in ids:
                continue
            if any(p.get(f) and p[f]!=row[f] for f in ('module','kind')):
                continue
            if cursor and (row['created_at'],identity)>=(cursor['created_at'],cursor['id']):
                continue
        groups[kind].append(row)
    for rows in groups.values():
        rows.sort(key=lambda row: (row['created_at'], row['id']), reverse=True)
    reply = groups if resource == 'library' else {resource: groups[resource]}
    if page or resource == 'library':
        more = len(groups['assets']) > 50
        reply['assets'] = groups['assets'][:50]
        reply['next_cursor'] = ({k: reply['assets'][-1][k] for k in ('created_at', 'id')}
                                if more else None)
    return reply


def run(credentials, connection=None, **options):
    session = connection or Connection()
    try:
        if options.get('op') == 'records':
            return record_index(session.authenticated_client(credentials), session=session, **options['request'])
        if options.get('op') == 'credits':
            import modal
            client = session.authenticated_client(credentials)
            summary = modal.Workspace.from_context(client=client).billing.summary()
            used = abs(summary.adjustments['Credits'])
            return {'used': format(used, '.2f')}
        if options.get('op') == 'list_many':
            from concurrent.futures import ThreadPoolExecutor
            names = options['names']
            if not isinstance(names, list) or not 1 <= len(names) <= 16:
                raise DriveError('一次可读取 1–16 个目录')
            paths = [path(n) for n in names]
            volume = session.connect(credentials)
            # Resolve the lazy SDK handle once before sharing it with readers.
            volume.hydrate(client=session.client)
            unique = list(dict.fromkeys(paths))
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = dict(zip(unique, pool.map(lambda n: execute(volume, 'ls', n), unique)))
            return {'directories': [results[n] for n in paths]}
        if options.get('op') == 'thumbnails':
            from concurrent.futures import ThreadPoolExecutor
            names = options['names']
            if not isinstance(names, list) or not 1 <= len(names) <= 8:
                raise DriveError('缩略图批次无效')
            paths = [path(n) for n in names]
            volume = session.connect(credentials)
            with ThreadPoolExecutor(max_workers=4) as pool:
                return {'images': list(pool.map(lambda n: read_poster(volume, n), paths))}
        if options.get('op') == 'url':
            session.connect(credentials)
            return sign_file(session.client, options['remote'], options.get('module'), options.get('kind'))
        if options.get('op') == 'preload':
            # Login must never create an unused volume.
            volume = session.connect(credentials, warmup=True)
            return execute(volume, op='ls', remote='/') if volume is not None else {'missing': True}
        if options.get('op') == 'warmup':
            session.connect(credentials, warmup=True)
            return {'ok': True}
        return execute(session.connect(credentials), **options)
    except DriveError:
        raise
    except ImportError:
        raise DriveError('读取记录和云盘需要 modal==1.6.4') from None
    except FileExistsError:
        raise DriveError('文件已存在，请更换名称') from None
    except Exception:
        session.close()
        if options.get('op') == 'records':
            raise DriveError('Modal 记录操作未确认，请先查询原任务，避免重复提交') from None
        raise DriveError('文件操作失败，请检查工作区授权、路径、文件类型和网络') from None
    finally:
        if connection is None:
            session.close()


def fetch(opener, url):
    with opener.open(url, timeout=180) as response:
        limit = 256 * 1024 * 1024
        expected = response.headers.get('Content-Length')
        data = response.read(limit + 1)
        if len(data) > limit:
            raise DriveError('超过 256 MB，请先下载再上传')
        if not data or (expected is not None and len(data) != int(expected)):
            raise DriveError('转存数据不完整')
        return data


def handle(raw, connection):
    try:
        args = json.loads(raw)
        if 'url' in args:
            # Only Rust may supply a validated, signed Modal download URL.
            import urllib.request
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *args):
                    return None
            args['data'] = fetch(urllib.request.build_opener(NoRedirect()), args.pop('url'))
        from contextlib import redirect_stdout
        with redirect_stdout(sys.stderr):
            result = run(connection=connection, **args)
    except DriveError as exc:
        result = {'error': str(exc)}
    except Exception:
        result = {'error': '无法读取源文件或云盘请求'}
    if isinstance(result, bytearray):
        return result
    return json.dumps(result, ensure_ascii=False).encode('utf-8')


def serve(source, output):
    connection = Connection()
    try:
        for raw in source:
            reply = handle(raw, connection)
            if isinstance(reply, bytearray):
                output.write(json.dumps({'binary': len(reply)}).encode() + b'\n')
                output.write(reply)
            else:
                output.write(reply + b'\n')
            output.flush()
    finally:
        connection.close()


if __name__ == '__main__':
    if sys.argv[1:] == ['--check-thumbnails']:
        # Offline smoke test for native codecs after PyInstaller relocation.
        import av
        from PIL import Image
        sample = Image.new('RGB', (64, 64), 'green')
        png, mp4 = io.BytesIO(), io.BytesIO()
        sample.save(png, format='PNG')
        with av.open(mp4, mode='w', format='mp4') as output:
            stream = output.add_stream('mpeg4', rate=24)
            stream.width = stream.height = 64
            for frame in (av.VideoFrame.from_image(sample), None):
                for packet in stream.encode(frame):
                    output.mux(packet)
        for filename, content in [('test.png', png), ('test.mp4', mp4)]:
            content.seek(0)
            Image.open(io.BytesIO(make_poster(filename, content))).verify()
    elif sys.argv[1:] == ['--serve']:
        serve(sys.stdin.buffer, sys.stdout.buffer)
    else:
        sys.stdout.buffer.write(handle(sys.stdin.buffer.read(), None))
