# 可选的声音总表

总表可按声音 ID 补充专辑名、专辑封面和文稿。原声使用[声音 RPC](rpc-audio-source.md)获取。用户已给总表时，将索引保存在持久共享目录并记录路径。声音同名时按 ID 精确匹配。支持 CSV、TSV 和简单值 XLSX，首行为列名，XLSX 可指定工作表。ID 建议存为文本数字。遇到公式、科学计数或已丢失精度的 ID 时，请核对原始 ID。

## 表头与地址

模板在 [assets/master-catalog-template.csv](../assets/master-catalog-template.csv)。必需字段为专辑 ID（`album_id`）、专辑名称（`album_name`）和声音 ID（`track_id`）。同专辑的后续空白专辑字段可沿用上一条信息，声音 ID 每条单独提供。可选字段包括声音名称（`track_name`）、专辑封面地址（`album_cover_url`）和文稿（`transcript`）。旧表的声音地址列可留空。

相对封面地址用 `--media-base` 指定实际共同前缀。已填写完整 HTTP(S) 封面地址时直接使用。

## 一次导入、按需点选

```bash
python scripts/master_catalog.py import --input /data/总表.xlsx --output /data/master-catalog.json --media-base https://实际共同前缀/
python scripts/flow.py start --catalog /data/master-catalog.json --track-id 真实声音ID --config /data/platform.json
```

省略 `--output` 时，索引写入 `KNOWLEDGE_SHARED_DIR/master-catalog.json`。用 `--catalog` 显式选择索引。可直接用 `flow.py start --track-id ID` 按 ID 开工。`platform.json` 的顶层省略 `album_id`。导入只建立索引，已有任务继续使用原选中行的快照。重复声音 ID 或同专辑名称、封面冲突时报告对应字段。

选中声音后按同一 ID 获取原声。文稿优先使用已提供的内容，缺少时用现有文稿 RPC。使用总表里的专辑封面可为同专辑画风提供参考。

已有job也可用`master_catalog.py select --catalog ... --track-id ... --job-dir ...`绑定；不能把已有不同专辑或不同声音的选段job强行换ID。分段selection需保留analysis配置的master_catalog和album_visuals等字段，删除顶层重复album_id后放到selection.config；每条track_id必须与本次点选一致。

## 专辑复用

封面下载到同用户同专辑共享缓存，解码及哈希校验，通过后作为真实参考图，不伪造占位封面。同专辑多声音复用已确认画风和参考；每集的正文纯色包框由本地脚本按画面选色。首次按总表封面调性提炼画风并依既有确认机制保存，同专辑后续不重复问。地址失效、非图片或重定向时报告具体下载问题，不偷偷换图或清空生图缓存。

## 数量与草稿名称

按最终选段/正文时长安排约7秒一张，600秒正文80～100张，建议86张；独立声音封面1张另计，纯色包框在本机生成。其他时长按比例缩放。语义切换仍基于原声信息节点，数量/单镜时长在生图收费前检查。

草稿显示名为`专辑名_声音ID_视频标题`；专辑名优先来自总表，ID来自选中声音，视频标题来自copy.episode_title。交付目录做文件系统字符适配，draft_meta_info.json保留完整显示名，不用服务随机draft_id代替业务名称。

本地草稿的交付目录和元数据都使用业务名称，服务内部draft_id仍作唯一标识。创建接口是否支持名称参数以本机服务真实OpenAPI为准；目前已核对的基础实现只有height/width。内置组装每次探测真实OpenAPI；若支持draft_name/name字符串字段，则在创建请求同步传入，否则不发无效字段，下载后在交付草稿/目录写正确名称，并记录server_name_capability及server_name_matches，明确区分服务端命名与交付命名。要让这个旧服务端本身也保存业务名，需要该服务额外提供命名能力，本技能不伪称已改造远端。
