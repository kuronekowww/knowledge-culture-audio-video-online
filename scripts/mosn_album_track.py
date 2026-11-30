"""
喜马拉雅 MOSN 入口：专辑声音 ID、声音基础信息及单条 AI 文稿。
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath
import random
import time
from typing import Any
from urllib.parse import urlsplit

import requests

DEFAULT_MOSN_BASE = "http://ops.ximalaya.com/mosn"

REQUEST_INTERVAL = 0.5
REQUEST_TIMEOUT = 5
MAX_RETRIES = 3

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/98.0.4758.102 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:97.0) Gecko/20100101 Firefox/97.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/15.2 Safari/605.1.15",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 15_3 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/15.0 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (Linux; Android 12; SM-G991B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/97.0.4692.99 Mobile Safari/537.36",
]


def _mosn_url(config: dict[str, Any] | None) -> str:
    if not config:
        return DEFAULT_MOSN_BASE
    return str(config.get("mosn_base_url") or DEFAULT_MOSN_BASE).rstrip("/")


def _mosn_numeric_id(val: str | int) -> int:
    #序列化输入的专辑id或者trackid为 数字类型（供后续调用rpc直接作为入参）：
    # 若输入的是字符串，则转换为数字,并返回数字类型，若输入的是数字，则直接返回数字
    if isinstance(val, int):
        return val
    s = str(val).strip()
    if s.isdigit():
        return int(s)
    return val


def _positive_rpc_integer(value: Any, field: str, maximum: int) -> int:
    if isinstance(value, str):
        digits = value.strip()
        if digits.isascii() and digits.isdecimal():
            digits = digits.lstrip("0") or "0"
            if len(digits) <= len(str(maximum)):
                value = int(digits)
    if type(value) is not int or not 0 < value <= maximum:
        raise ValueError(f"queryBaseTrackInfo 的 {field} 必须是有效正整数")
    return value


def normalize_track_id(value: str | int) -> int:
    return _positive_rpc_integer(value, "请求 trackId", 2**63 - 1)


def query_base_track_info(
    track_id: str | int, config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch one track by ID and select an audio URL from its playPathDto."""
    long_max = 2**63 - 1
    track = normalize_track_id(track_id)
    headers = {
        "x-client-app": "mainstay-mcp-proxy",
        "x-request-group": "track-cell-proxy",
        "x-request-method": "queryBaseTrackInfo",
        "x-request-scope": "default",
        "x-request-service": "com.ximalaya.track.cell.api.thrift.TrackCellProxyService$Iface",
        "x-request-timeout": "3000",
        "Content-Type": "application/json",
    }
    try:
        response = requests.post(
            _mosn_url(config), headers=headers, json={"trackId": track},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else "未知"
        raise RuntimeError(f"queryBaseTrackInfo 声音 {track} 返回 HTTP {status}") from None
    except requests.RequestException as exc:
        raise RuntimeError(
            f"queryBaseTrackInfo 声音 {track} 请求失败（{type(exc).__name__}）"
        ) from None
    try:
        payload = response.json()
    except ValueError:
        raise ValueError(f"queryBaseTrackInfo 声音 {track} 未返回有效 JSON") from None
    body = payload.get("body", payload) if isinstance(payload, dict) else None
    dto = body.get("baseTrackDto", body) if isinstance(body, dict) else None
    if any(isinstance(part, dict) and part.get("success") is False
           for part in (payload, body, dto)):
        raise ValueError(f"queryBaseTrackInfo 声音 {track} 查询未成功")
    if not isinstance(dto, dict):
        raise ValueError(f"queryBaseTrackInfo 声音 {track} 缺少声音信息")

    returned_track = _positive_rpc_integer(dto.get("trackId"), "返回 trackId", long_max)
    if returned_track != track:
        raise ValueError(f"queryBaseTrackInfo 声音 {track} 与返回 trackId 不符")
    album = _positive_rpc_integer(dto.get("albumId"), "返回 albumId", long_max)
    duration = _positive_rpc_integer(dto.get("duration"), "返回 duration（秒）", 2**31 - 1)
    title = dto.get("title")
    result = {
        "track_id": str(track),
        "album_id": str(album),
        "track_name": title.strip() if isinstance(title, str) and title.strip() else str(track),
        "duration": duration,
        "track_play_path": "",
        "audio_format": "",
        "audio_path_field": "",
    }
    trailer = dto.get("isTrailer")
    if type(trailer) in (bool, int) and trailer in (0, 1):
        result["is_trailer"] = bool(trailer)

    album_title = dto.get("albumTitle")
    if isinstance(album_title, str) and album_title.strip():
        result["album_name"] = album_title.strip()

    cover = dto.get("albumCoverPath")
    if isinstance(cover, str) and cover.strip():
        result["album_cover_path"] = cover.strip()

    paths = dto.get("playPathDto")
    if not isinstance(paths, dict):
        return result
    for field, audio_format in (
        ("downloadPath", "mp3"),
        ("downloadAacPath", "m4a"),
        ("playPathHq", "m4a"),
        ("playPath64", "mp3"),
        ("playPathAacV164", "m4a"),
        ("playPath32", "mp3"),
        ("playPathAacV224", "m4a"),
    ):
        value = paths.get(field)
        if not isinstance(value, str) or not value.strip():
            continue
        path = value.strip()
        try:
            parsed = urlsplit(path)
        except ValueError:
            continue
        if parsed.fragment or "\\" in path or path.startswith("//"):
            continue
        if parsed.scheme and (
            parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
        ):
            continue
        if not parsed.path.strip("/") and not parsed.netloc:
            continue
        suffix = PurePosixPath(parsed.path).suffix.lower().lstrip(".")
        if suffix in ("mp3", "m4a", "aac", "wav", "flac", "ogg", "opus", "amr"):
            audio_format = suffix
        result.update(track_play_path=path, audio_format=audio_format, audio_path_field=field)
        break
    return result


def query_album_track_ids(album_id: str | int,max_tracks: int,config: dict[str, Any] | None = None,) -> list[Any] | None:
    # 调用rpc接口：queryAlbumTrackIds请求专辑对应的音频列表，获取n个音频trackid列表，返回trackid列表，如果请求失败，则返回None
    url = _mosn_url(config)
    headers = {
        "Connection": "keep-alive",
        "Accept": "application/json, text/plain, */*",
        "User-Agent": random.choice(USER_AGENTS),
        "x-client-app": "album-facade",
        "x-request-group": "album",
        "x-request-scope": "default",
        "x-request-service": "com.ximalaya.service.album.api.thrift.IAlbumFacadeHandler$Iface",
        "x-request-method": "queryAlbumTrackIds",
        "x-request-timeout": "5000",
        "Content-Type": "application/json;charset=UTF-8",
    }
    data = {
        "asc": True,
        "pageSize": 10000,
        "albumId": _mosn_numeric_id(album_id),
        "page": 1,
    }
    try:
        r = requests.post(
            url,
            headers=headers,
            data=json.dumps(data),
            timeout=REQUEST_TIMEOUT,
        )
        r.raise_for_status()
        try:
            ids = r.json()["body"]["ids"]
        except (KeyError, TypeError):
            return None
        if not ids:
            return None
        return ids[: max(1, int(max_tracks))]
    except Exception:
        return None

def get_track_document(track_id: str | int,config: dict[str, Any] | None = None,) -> dict | None:
    # 调用rpc接口：queryAiDocByTrackId请求音频对应的ai文稿，获取音频对应的ai文稿，返回ai文稿，如果请求失败，则返回None

    url = _mosn_url(config)
    headers = {
        "Connection": "keep-alive",
        "Accept": "application/json, text/plain, */*",
        "User-Agent": random.choice(USER_AGENTS),
        "x-client-app": "track-backend",
        "x-request-group": "track-backend",
        "x-request-scope": "default",
        "x-request-service": "com.ximalaya.track.backend.api.thrift.TRemoteTrackBackendService$Iface",
        "x-request-method": "queryAiDocByTrackId",
        "x-request-timeout": "5000",
        "Content-Type": "application/json;charset=UTF-8",
    }
    data = {"trackId": _mosn_numeric_id(track_id)} 
    r = requests.post(
        url,
        headers=headers,
        data=json.dumps(data),
        timeout=REQUEST_TIMEOUT,
    )
    r.raise_for_status()
    try:
        payload = r.json()
        return payload
    except (KeyError, TypeError):
        return None

# 重试获取音频对应的ai文稿，如果获取失败，则重试，最多重试3次，每次重试间隔1-3秒
def get_track_content_with_retry(track_id: str | int,config: dict[str, Any] | None = None,) -> str | None:
    for attempt in range(MAX_RETRIES + 1):
        try:
            content = get_track_content(track_id, config)
            return content or ""
        except Exception:
            if attempt < MAX_RETRIES:
                sleep_time = min(60, (2**attempt) + random.uniform(0, 3.0))
                time.sleep(sleep_time)
            else:
                return None
    return None


def get_track_document_result(track_id, config=None):
    """Keep transport errors separate from successfully returned empty documents."""
    last = None
    for attempt in range(MAX_RETRIES + 1):
        try:
            payload = get_track_document(track_id, config)
            if not isinstance(payload,dict):
                return {'status': 'invalid_response', 'payload': payload, 'attempts': attempt+1}
            rows = payload.get('body')
            if not isinstance(rows, list):
                return {'status': 'invalid_response', 'payload': payload, 'attempts': attempt+1}
            present = any(isinstance(r, dict) and str(r.get('text', '')).strip() for r in rows)
            return {'status': 'ok' if present else 'empty_document', 'payload': payload, 'attempts': attempt+1}
        except requests.exceptions.JSONDecodeError:
            return {'status':'invalid_response','payload':None,'attempts':attempt+1}
        except requests.RequestException as exc:
            last = {'status': 'access_failed', 'payload': None, 'error_type': type(exc).__name__,
                    'http_status': getattr(getattr(exc, 'response', None), 'status_code', None), 'attempts': attempt+1}
            if attempt < MAX_RETRIES: time.sleep(min(60, (2**attempt) + random.uniform(0, 3.0)))
        except (ValueError, TypeError, KeyError):
            return {'status': 'invalid_response', 'payload': None, 'attempts': attempt+1}
    return last


def get_track_document_with_retry(track_id, config=None):
    return get_track_document_result(track_id, config).get('payload')


def get_track_content(track_id, config=None):
    """Compatibility string accessor; new callers retain the coarse timeline."""
    payload = get_track_document(track_id, config)
    return ''.join(row['text'] for row in payload.get('body', [])) if payload else None
