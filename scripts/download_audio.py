#!/usr/bin/env python3
"""Download Ximalaya audio by track ID through MOSN."""
from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urljoin

import requests

import album_cover
import config
import entry_preflight
import mosn_album_track as mosn
import timing
from artifacts import atomic_copy, atomic_json, digest, file_hash, file_lock, read_json, verified_file

TIMEOUT = (15.0, 180.0)
CHUNK_SIZE = 256 * 1024


def build_url(play_path: str) -> str:
    return urljoin(config.AUDIO_CDN_BASE, play_path.strip().lstrip('/'))


def safe_name(track_name: str, track_id: str, suffix: str) -> str:
    name = (track_name or track_id).strip()
    for ch in '\\/:*?"<>|':
        name = name.replace(ch, '_')
    name = name.encode('utf-8')[:180].decode('utf-8', errors='ignore').strip(' ._') or track_id
    return f'{track_id}_{name}{suffix}'


def _fetch_media(row: dict, entry: Path) -> tuple[Path, float]:
    if not row['track_play_path']:
        raise ValueError('RPC 未返回可用的原声音频地址')
    suffix = '.' + row['audio_format']
    fd, pending = tempfile.mkstemp(prefix='.audio-', suffix=suffix, dir=entry)
    temporary = Path(pending)
    try:
        with os.fdopen(fd, 'wb') as output, timing.span('download', media='audio', track_id=row['track_id']):
            try:
                with requests.get(build_url(row['track_play_path']), timeout=TIMEOUT, stream=True) as response:
                    response.raise_for_status()
                    for chunk in response.iter_content(CHUNK_SIZE):
                        if chunk:
                            output.write(chunk)
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else '未知'
                raise RuntimeError(f'音频地址返回 HTTP {status}') from None
            except requests.RequestException as exc:
                raise RuntimeError(f'音频下载请求失败（{type(exc).__name__}）') from None
        try:
            seconds = entry_preflight.probe(temporary)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise ValueError('下载内容不是可核验的音频') from None
        expected = row['duration']
        if abs(seconds - expected) > max(2, min(5, expected * 0.01)):
            raise ValueError(f'实测音频 {seconds:.3f} 秒，与 RPC 整集 {expected} 秒不符')
        path = entry / (file_hash(temporary) + suffix)
        temporary.replace(path)
        return path, seconds
    finally:
        temporary.unlink(missing_ok=True)


def _cache_key(track_id: str, settings: dict) -> tuple[str, dict]:
    endpoint = {'mosn_base_url': settings.get('mosn_base_url') or config.MOSN_BASE_URL}
    return digest({'endpoint': endpoint, 'track_id': track_id}), endpoint


def _cache_entry(key: str, settings: dict, cache_dir: Path | None = None) -> Path:
    shared = Path(settings.get('shared_root') or config.SHARED_ROOT).expanduser()
    return (cache_dir or shared / 'track-audio') / key


def _cached_audio(entry: Path, track_id: str, expected_album: str) -> tuple[dict, Path] | None:
    saved = read_json(entry / 'audio.json', {})
    path = entry / saved.get('filename', 'missing')
    if (saved.get('track_id') == track_id and (not expected_album or saved.get('album_id') == expected_album)
            and verified_file(path, saved.get('sha256'))):
        return saved, path
    return None


def cached_track_info(track_id: str, cfg: dict) -> dict:
    track_id = str(mosn.normalize_track_id(track_id))
    key, _ = _cache_key(track_id, cfg)
    cached = _cached_audio(_cache_entry(key, cfg), track_id, str(cfg.get('album_id') or ''))
    return cached[0] if cached else {}


def _track_info(track_id: str, endpoint: dict, expected_album: str,
                receipt: Path, saved: dict | None = None) -> dict:
    if saved and 'album_name' in saved:
        return saved
    try:
        info = mosn.query_base_track_info(track_id, endpoint)
    except (RuntimeError, ValueError):
        if saved:
            return saved
        raise
    album_id = expected_album or (saved['album_id'] if saved else '')
    if album_id and info['album_id'] != album_id:
        raise ValueError(f'声音 {track_id} 的 RPC 专辑为 {info["album_id"]}，与指定专辑 {album_id} 不符')
    if saved:
        saved['album_name'] = info.get('album_name')
        atomic_json(receipt, saved)
    return info


def resolve_track_info(track_id: str, cfg: dict) -> dict:
    """Resolve track identity and album title, upgrading old verified audio receipts."""
    track_id = str(mosn.normalize_track_id(track_id))
    key, endpoint = _cache_key(track_id, cfg)
    entry = _cache_entry(key, cfg)
    expected_album = str(cfg.get('album_id') or '')
    with file_lock(entry / 'download.lock'):
        cached = _cached_audio(entry, track_id, expected_album)
        saved = cached[0] if cached else None
        return _track_info(track_id, endpoint, expected_album, entry / 'audio.json', saved)


def download_track(track_id: str, output_dir: Path, overwrite: bool = False,
                   *, cfg: dict | None = None, cache_dir: Path | None = None) -> dict:
    settings = cfg or {}
    track_id = str(mosn.normalize_track_id(track_id))
    key, endpoint = _cache_key(track_id, settings)
    entry = _cache_entry(key, settings, cache_dir)
    expected_album = str(settings.get('album_id') or '')
    info = None
    with file_lock(entry / 'download.lock'):
        cached = None if overwrite else _cached_audio(entry, track_id, expected_album)
        receipt = entry / 'audio.json'
        if cached:
            saved, source = cached
            if 'album_name' not in saved:
                info = _track_info(track_id, endpoint, expected_album, receipt, saved)
        else:
            info = _track_info(track_id, endpoint, expected_album, receipt)
            source, actual_seconds = _fetch_media(info, entry)
            saved = {k: info[k] for k in ('track_id', 'album_id', 'track_name', 'duration', 'audio_path_field')}
            if 'is_trailer' in info:
                saved['is_trailer'] = info['is_trailer']
            saved.update(album_name=info.get('album_name'), source='mosn',
                         filename=source.name, sha256=file_hash(source),
                         actual_seconds=actual_seconds, source_key=key)
            atomic_json(receipt, saved)
        target = output_dir / safe_name(saved['track_name'], track_id, source.suffix)
        atomic_copy(source, target)
    cover_cfg = {**settings, 'album_id': saved['album_id']}
    cover_info = info if info and 'track_play_path' in info else None
    cover = album_cover.fetch(track_id, cover_cfg, info=cover_info, refresh=overwrite)
    return {**saved, **cover, 'path': str(target.resolve()), 'status': 'skipped' if cached else 'downloaded'}


def verified_job_audio(job: Path, track_id: str) -> dict | None:
    saved = read_json(job / 'download_result.json', {})
    if str(saved.get('track_id')) != track_id or not saved.get('path'):
        return None
    source = Path(saved['path']).expanduser()
    if not source.is_absolute():
        source = job / source
    return saved if verified_file(source, saved.get('sha256')) else None


def _csv_ids(path: Path) -> list[str]:
    with path.open(encoding='utf-8-sig', newline='') as handle:
        reader = csv.DictReader(handle)
        if 'track_id' not in (reader.fieldnames or []):
            raise ValueError('CSV 缺少 track_id 列')
        return [str(mosn.normalize_track_id(row['track_id'])) for row in reader]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--track-ids', nargs='+', help='下载指定声音 ID')
    parser.add_argument('--album-id', help='核对声音所属专辑；配合 --all 时从专辑 MOSN 接口列出声音')
    parser.add_argument('--csv', type=Path, help='兼容旧清单的声音 ID 列')
    parser.add_argument('--all', action='store_true', help='下载指定 CSV 或专辑清单中的全部声音')
    parser.add_argument('--output-dir', type=Path, default=Path('audio'))
    parser.add_argument('--shared-dir', type=Path, help='共享缓存根目录')
    parser.add_argument('--cache-dir', type=Path, help='覆盖音频缓存目录')
    parser.add_argument('--overwrite', action='store_true', help='重新查询并下载音频')
    parser.add_argument('--interval', type=float, default=0.5, help='请求间隔秒数')
    args = parser.parse_args()
    cfg = {'album_id': args.album_id, 'shared_root': args.shared_dir, 'mosn_base_url': config.MOSN_BASE_URL}

    if not args.track_ids and (not args.all or not (args.csv or args.album_id)):
        parser.error('请指定 --track-ids，或同时指定 --all 与 --csv/--album-id')
    try:
        listed = _csv_ids(args.csv) if args.csv else []
        if args.track_ids:
            tracks = [str(mosn.normalize_track_id(track)) for track in args.track_ids]
            missing = set(tracks) - set(listed) if args.csv else set()
            if missing:
                raise ValueError('CSV 缺少声音 ID：' + ', '.join(sorted(missing)))
        elif args.csv:
            tracks = listed
        else:
            tracks = mosn.query_album_track_ids(args.album_id, 10000, cfg) or []
        tracks = list(dict.fromkeys(tracks))
        if not tracks:
            raise ValueError('没有匹配的声音 ID')
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))

    results = []
    for i, track in enumerate(tracks, 1):
        try:
            result = download_track(str(track), args.output_dir, args.overwrite,
                                    cfg=cfg, cache_dir=args.cache_dir)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            result = {'track_id': str(track), 'status': 'failed', 'error': str(exc)}
        results.append(result)
        print(f'[{i}/{len(tracks)}] {track} {result["status"]}', file=sys.stderr)
        if i < len(tracks) and args.interval > 0:
            time.sleep(args.interval)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return int(any(result['status'] == 'failed' for result in results))


if __name__ == '__main__':
    raise SystemExit(main())
