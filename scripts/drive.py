"""Shared Skill / Tauri Volume adapter. Only JSON on stdout."""
import io
import json
import sys
from pathlib import Path

MARKER = '.shengying-folder'
LIMIT = 2 * 1024 * 1024


class DriveError(Exception):
    pass


def path(value):
    parts = value.strip('/').split('/') if value.strip('/') else []
    if any(p in ('', '.', '..', MARKER) or any(c in p for c in '\\\x00*?[]\r\n') for p in parts):
        raise DriveError('路径包含保留字符或无效目录')
    return '/' + '/'.join(parts)


def execute(v, op, remote, local=None, data=None, overwrite=False):
    name = path(remote)
    if op == 'ls':
        items = []
        for entry in v.listdir(name):
            leaf = entry.path.rstrip('/').split('/')[-1]
            if leaf and leaf != MARKER:
                items.append(dict(name=leaf, size=entry.size, directory=entry.type.name == 'DIRECTORY'))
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
    elif op in ('read','preview'):
        limit = LIMIT if op == 'read' else 24 * 1024 * 1024
        content = bytearray()
        for chunk in v.read_file(name):
            content.extend(chunk)
            if len(content) > limit:
                raise DriveError('文件超过预览限制，请下载')
        if op == 'preview':
            import base64
            return {'content': base64.b64encode(content).decode('ascii')}
        return {'text': content.decode('utf-8')}
    elif op == 'rm':
        v.remove_file(name, recursive=False)
    elif op in ('upload', 'write', 'mkdir'):
        with v.batch_upload(force=overwrite) as batch:
            if op == 'mkdir':
                batch.put_file(io.BytesIO(b'folder'), name + '/' + MARKER)
            elif op == 'write':
                batch.put_file(io.BytesIO(data), name)
            else:
                source = Path(local)
                if source.is_symlink() or not source.is_file():
                    raise DriveError('请选择单个普通文件')
                batch.put_file(source, name)
    else:
        raise DriveError('不支持的文件操作')
    return {'ok': True, 'path': name}


def run(credentials, **options):
    try:
        import modal
        from modal.config import config
        if config['server_url'] != 'https://api.modal.com,https://api.modal2.com':
            raise DriveError('请使用官方 Modal SDK 1.6.4 默认服务地址')
        client = modal.Client.from_credentials(credentials['token_id'], credentials['token_secret'])
        volume = modal.Volume.from_name('shengying-drive', client=client, environment_name='main',
                                        create_if_missing=True)
        return execute(volume, **options)
    except DriveError:
        raise
    except ImportError:
        raise DriveError('云盘需要 modal==1.6.4') from None
    except FileExistsError:
        raise DriveError('文件已存在，请更换名称') from None
    except Exception:
        raise DriveError('文件操作失败，请检查工作区授权、路径、文件类型和网络') from None


def fetch(opener, url):
    with opener.open(url, timeout=180) as response:
        limit = 256 * 1024 * 1024
        data = response.read(limit + 1)
        if len(data) > limit:
            raise DriveError('超过 256 MB，请先下载再上传')
        return data


if __name__ == '__main__':
    try:
        args = json.loads(sys.stdin.buffer.read())
        if 'url' in args:
            # Only Rust may supply a validated, signed Modal download URL.
            import urllib.request
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *args):
                    return None
            args['data'] = fetch(urllib.request.build_opener(NoRedirect()), args.pop('url'))
        result = run(**args)
    except DriveError as exc:
        result = {'error': str(exc)}
    except Exception:
        result = {'error': '无法读取源文件或云盘请求'}
    sys.stdout.buffer.write(json.dumps(result).encode())
