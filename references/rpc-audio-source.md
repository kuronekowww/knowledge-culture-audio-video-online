# 按声音 ID 获取原声与专辑资料

## 开工

只查询用户指定的声音 ID。下列命令启动单条分析，自动获取专辑 ID、专辑名称、原声、可用的专辑封面和文稿。可加 `--album-id 专辑ID` 校验归属，或显式指定 `--catalog /路径/master-catalog.json` 提供已有文稿。

```sh
python scripts/flow.py start --track-id 声音ID
```

只取素材或一次处理多个已指定的声音时，使用下列命令。把占位符换成实际值，已知专辑时可加 `--album-id 专辑ID`。

```sh
python scripts/download_audio.py --track-ids 声音ID1 声音ID2 --output-dir /可写目录/audio
```

从 `source_preflight.json` 或下载结果取音频本地路径，填入 `selection.segments[].source_audio`，按[入口预检](entry-and-delivery.md)测时长、核对完整性和切点。已有工程优先使用已绑定且通过校验的源文件。手头已有这条声音的本地原声时，直接绑定实际文件。

下载结果有 `album_name` 时，字段值来自 RPC 的 `albumTitle`。下载结果的 `album_cover_status` 为 `available` 时，`album_cover_path` 是已下载的本地绝对路径，`album_cover_sha256` 是文件哈希。封面按专辑缓存，同一专辑的声音可复用。制作时默认使用这张专辑封面作为视觉参考。任务已指定参考图、纯文字画风或单集封面母版时，沿用对应配置。

## 服务与诊断

按 `trackId` 调用 MOSN 的 `queryBaseTrackInfo`，用返回的声音和专辑 ID 核对归属，取 `albumTitle` 作为任务和成片的专辑名称。完整原声取自 `playPathDto`，专辑封面只取 `albumCoverPath`。相对封面路径以 `https://imagev2.xmcdn.com/` 为基址。音频实际时长以 `ffprobe` 为准，封面通过图片解码和哈希校验。AI 文稿沿用同一声音的 `queryAiDocByTrackId`。已有仅按专辑分析的旧任务可通过 `queryAlbumTrackIds` 查声音 ID。

若 `albumTitle` 为空，已有任务可沿用已记录的名称，或采用明确提供的真实专辑名；其余情况记录名称缺失。

封面字段为空时记为 `missing`，下载或校验失败时记为 `failed`，原声仍可使用。已有本地封面可通过 `album_visuals.reference_image` 指定，也可沿用已确认的纯文字画风。声音自身的封面字段和旧总表封面列只用于各自的原始记录。

不同部署可在任务配置设 `mosn_base_url`，或用环境变量 `MOSN_BASE_URL`。请求失败时查看服务可达性、声音和专辑 ID，以及是否返回完整音频。缺少完整源文件时可提供该声音的本地原声。旧总表的音频地址和历史 XQL 清单仅用于识别旧记录。
