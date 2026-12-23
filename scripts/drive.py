"""Shared Skill / Tauri Volume adapter. JSON messages with optional binary preview frames."""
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
        self.binding = self.client = self.volume = None

    def close(self):
        client = self.client
        self.binding = self.client = self.volume = None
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


APPS = {'voice': 'cosyvoice3-clone', 'image': 'z-image-turbo',
        'video': 'minimaxh3-video-api', 'shuziren': 'shuziren-duix'}
FORMATS = {
    'voice': {'audio': 'wav mp3'},
    'image': {'image': 'png jpg jpeg webp'},
    'video': {'audio': 'wav mp3 m4a flac ogg', 'image': 'png jpg jpeg webp', 'video': 'mp4 mov'},
    'shuziren': {'audio': 'wav mp3', 'video': 'mp4 mov'},
}


def use_file(client, remote, module, kind):
    import modal
    import re
    name = path(remote)
    suffix = Path(name).suffix.lower()
    if suffix[1:] not in FORMATS.get(module, {}).get(kind, '').split():
        raise DriveError('文件格式与模型或素材类型不匹配')
    try:
        fn = modal.Function.from_name(APPS[module], 'import_drive', client=client, environment_name='main')
        meta = fn.remote(name, kind)
    except modal.exception.NotFoundError:
        raise DriveError('模型未支持我的文件，请更新对应模型部署') from None
    except Exception:
        raise DriveError('引用失败，请检查模型部署、云盘授权和网络') from None
    if meta.get('error'):
        raise DriveError({'missing': '原文件不存在，请刷新我的文件', 'size': '文件为空或超过模型限制',
                          'invalid': '文件路径、格式、尺寸或时长不符合模型要求'}.get(meta['error'], '模型读取我的文件失败'))
    expected = r'[a-f0-9]{32}' + ('' if module == 'shuziren' else re.escape(suffix))
    if (not re.fullmatch(expected, meta['file_id']) or not meta['content_type'].startswith(kind + '/')
            or not 0 < meta['size_bytes'] <= 500_000_000):
        raise DriveError('模型返回的文件信息不匹配')
    return dict(file_id=meta['file_id'], name=Path(name).name, size=meta['size_bytes'],
                content_type=meta['content_type'])


def run(credentials, connection=None, **options):
    session = connection or Connection()
    try:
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
        if options.get('op') == 'use':
            session.connect(credentials)
            return use_file(session.client, options['remote'], options['module'], options['kind'])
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
        raise DriveError('云盘需要 modal==1.6.4') from None
    except FileExistsError:
        raise DriveError('文件已存在，请更换名称') from None
    except Exception:
        session.close()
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
