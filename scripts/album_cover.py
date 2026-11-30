"""Download and bind the album cover returned for a selected MOSN track."""
from pathlib import Path
import tempfile
import time
from urllib.parse import urljoin, urlsplit

from PIL import Image
import requests

import config
import mosn_album_track as mosn
from artifacts import atomic_json, digest, file_hash, file_lock, read_json, verified_file

CDN_BASE = 'https://imagev2.xmcdn.com/'
SUFFIXES = {'PNG': '.png', 'JPEG': '.jpg', 'WEBP': '.webp', 'GIF': '.gif'}
MISSING_TTL = 86400


def _media_url(value: str) -> str:
    parsed = urlsplit(value)
    if ('\\' in value or value.startswith('//') or parsed.fragment or not parsed.path
            or parsed.username is not None or parsed.password is not None):
        raise ValueError('RPC 专辑封面地址格式异常')
    if not parsed.scheme:
        return urljoin(CDN_BASE, value.lstrip('/'))
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('RPC 专辑封面地址格式异常')
    return value


def _download(value: str, folder: Path) -> tuple[Path, str]:
    from generate_images import verify_image

    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as output:
        pending = Path(output.name)
    try:
        with pending.open('wb') as output, requests.get(_media_url(value), timeout=(5, 20), stream=True) as response:
            response.raise_for_status()
            for chunk in response.iter_content(256 * 1024):
                if chunk:
                    output.write(chunk)
        verify_image(pending)
        with Image.open(pending) as image:
            suffix = SUFFIXES.get(image.format)
        if suffix is None:
            raise ValueError('专辑封面需要 PNG、JPEG、WebP 或 GIF')
        sha = file_hash(pending)
        path = folder / (sha + suffix)
        pending.replace(path)
        return path, sha
    finally:
        pending.unlink(missing_ok=True)


def _available(path: Path, sha: str, track_id: str) -> dict:
    return {'album_cover_status': 'available', 'album_cover_path': str(path.resolve()),
            'album_cover_sha256': sha, 'album_cover_track_id': track_id}


def fetch(track_id: str, cfg: dict, *, info: dict | None = None, refresh: bool = False) -> dict:
    from shared_album import album_root

    track_id = str(mosn.normalize_track_id(track_id))
    album_id = str(cfg['album_id'])
    endpoint = {'mosn_base_url': cfg.get('mosn_base_url') or config.MOSN_BASE_URL}
    folder = album_root(cfg) / 'catalog_media' / 'rpc-cover' / digest(endpoint)
    receipt_path = folder / 'cover.json'
    missing_path = folder / 'missing' / f'{track_id}.json'
    try:
        with file_lock(folder / 'cover.lock'):
            saved = read_json(receipt_path, {})
            cached = folder / saved.get('filename', 'missing')
            if not refresh and saved.get('album_id') == album_id and verified_file(cached, saved.get('sha256')):
                return _available(cached, saved['sha256'], saved['track_id'])
            if info is None:
                missing = read_json(missing_path, {})
                if not refresh and time.time() - missing.get('checked_at', 0) < MISSING_TTL:
                    return {'album_cover_status': 'missing'}
                info = mosn.query_base_track_info(track_id, endpoint)
            if info['album_id'] != album_id or info['track_id'] != track_id:
                raise ValueError('RPC 封面所属声音或专辑不符')
            value = info.get('album_cover_path')
            if not value:
                atomic_json(missing_path, {'checked_at': time.time()})
                return {'album_cover_status': 'missing'}
            path, sha = _download(value, folder)
            atomic_json(receipt_path, {'track_id': track_id, 'album_id': album_id,
                                      'filename': path.name, 'sha256': sha})
            return _available(path, sha, track_id)
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else '未知'
        error = f'专辑封面 HTTP {status}'
    except (requests.RequestException, OSError, Image.DecompressionBombError) as exc:
        error = f'专辑封面读取失败（{type(exc).__name__}）'
    except (ValueError, RuntimeError) as exc:
        error = str(exc)
    return {'album_cover_status': 'failed', 'album_cover_error': error}


def bind(job: Path, cfg: dict, track_id: str, *, info: dict | None = None) -> None:
    visuals = cfg.get('album_visuals', {})
    if visuals.get('reference_image') or visuals.get('reference_mode') == 'style_only':
        return
    result = fetch(track_id, cfg, info=info)
    atomic_json(job / 'album_cover.json', {'track_id': str(track_id), 'album_id': str(cfg['album_id']), **result})
    if result['album_cover_status'] == 'available':
        cfg['album_visuals'] = {**visuals, 'reference_mode': 'user_image',
                                'reference_image': result['album_cover_path']}
        atomic_json(job / 'config.json', cfg)
