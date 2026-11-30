# 按声音 ID 获取原声

## 开工

只查询用户指定的声音 ID。单条用下列命令启动分析，取得原声和文稿。可用 `--album-id 专辑ID` 校验专辑归属，也可用 `--catalog /路径/master-catalog.json` 提供文稿、专辑名和专辑封面。

```sh
python scripts/flow.py start --track-id 声音ID
```

只下载原声或一次处理多个已指定的声音时，使用下列命令。把占位符换成实际值，已知专辑时可加 `--album-id 专辑ID`。

```sh
python scripts/download_audio.py --track-ids 声音ID1 声音ID2 --output-dir /可写目录/audio
```

从 `source_preflight.json` 或下载结果取实际本地路径，填入 `selection.segments[].source_audio`，按[入口预检](entry-and-delivery.md)测时长、核对完整性和切点。已有工程优先使用已绑定且通过校验的源文件。手头已有这条声音的本地原声时，直接绑定实际文件。

## 服务与诊断

原声经 MOSN 的 `queryBaseTrackInfo` 按 `trackId` 查询。返回用于核对声音和专辑 ID，并从 `playPathDto` 读取完整音频的下载或播放地址。RPC 报告时长可作校验线索，音频真实时长以 `ffprobe` 为准。AI 文稿沿用同一声音的 `queryAiDocByTrackId`。已有仅按专辑分析的旧任务可通过 `queryAlbumTrackIds` 查声音 ID。

不同部署可在任务配置设 `mosn_base_url`，或用环境变量 `MOSN_BASE_URL`。请求失败时查看服务可达性、声音和专辑 ID，以及是否返回完整音频。缺少完整源文件时可提供该声音的本地原声。已获取的音频仍按实际文件和哈希复用。旧总表的音频地址和历史 XQL 清单仅用于识别旧记录。
