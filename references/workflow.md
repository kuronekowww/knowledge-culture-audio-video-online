# 工作文件、时码与精简调度

团队版开工先按[同事上手](team-quickstart.md)确认标题；自动图片清单按[分镜编译](team-visuals.md)执行。下文手写图片清单示例保留给旧任务。本页图片镜头与数量规则适用于纯图片路线；新任务先完成[制作方式选择](presentation-modes.md)，网页动画分镜/插图按[网页路线](web-animation.md)执行。

## 整批选段

selection顶层使用segments；内部为兼容固定身份仍使用highlight_id。下面仅为结构示意：专辑、声音、文稿、用户选择、域名和文件路径均需替换为真实内容，不得当作已经发生的确认或证据。

```json
{
  "album_id": "123456",
  "config": {
    "shared_root": "/data/knowledge-shared",
    "asset_allowed_hosts": [
      "your-real-media-host.example"
    ],
    "creative_options": {
      "branding_enabled": true,
      "album_tone": "根据真实专辑填写",
      "style_candidates": [
        {
          "id": "USER",
          "name": "用户指定画风",
          "reason": "实际用户要求",
          "prompt": "二维编辑插画，低饱和蓝灰与暖橙点色，柔和散射光，线条清楚，平滑设色"
        }
      ],
      "style_id": "USER",
      "style_confirmation": {
        "confirmed_by": "user",
        "evidence": "实际用户选择记录，不得照抄示例"
      }
    },
    "album_visuals": {
      "reference_image": "/data/input/album-cover.png",
      "reference_summary": "填写实际用户封面的视觉分析"
    }
  },
  "segments": [
    {
      "highlight_id": "K01",
      "track_id": "10001",
      "selection_mode": "excerpt",
      "source_audio": "/data/input/实际原声音频.mp3",
      "summary": "一个可独立理解的完整价值单元",
      "clips": [
        {
          "start": 120,
          "end": 480
        }
      ],
      "content": {
        "is_complete": true,
        "is_intro_only": false,
        "problem": "本条解决的具体问题",
        "demand_reason": "目标人群在何种处境需要这个答案",
        "delivered_value": "观众听完能理解或做到什么",
        "conclusion": "原声在本段实际给出的阶段结论",
        "complete_reason": "说明背景、论述、案例和结论为何足以独立成立",
        "opening_hook": "原声开头的问题或有意义的现象",
        "evidence": [
          {
            "start": 200,
            "end": 260,
            "text": "替换为所选范围内真实文稿及结论证据"
          }
        ],
        "return_hook": {
          "question": "本条之外真实存在的进阶问题",
          "track_id": "10001",
      "selection_mode": "excerpt",
      "source_audio": "/data/input/实际原声音频.mp3",
          "start": 500,
          "end": 580,
          "evidence": "替换为已核对的后续文稿，先检查声音目录和时长"
        }
      }
    }
  ]
}
```

clips和content.evidence/return_hook用源音频秒，可用HH:MM:SS小数格式；每条一份track_id，clips按源顺序且不重叠。跨声音分成独立任务。按所选倍速后的正文实测至少300秒；超过600秒需content.extended_reason，多段需content.splice_reason。selection.config.speed 设批次默认，segments[].speed 可覆盖；可选 1、1.2、1.4，省略为1。比如同一批用1.2倍，其中一集写 speed:1.4。每条统一一档。420秒原声三档正文预计为420、350、300秒，355秒只列1倍。入口展示每档时长与可选项，选中不合格档位须改选，脚本不默降。结构验证不能确认语义正确或来源真实，执行者必须核对。

完整单集使用`selection_mode: "full_track"`，可省略clips；由脚本实测整条音频并保留原字节。没有真实回站钩子时省略return_hook，写content.return_hook_omission_reason。完整性、非前言、300秒及真实价值证据仍必需。选段的跨声音钩子还须提供同专辑身份、已核对的source_audio与来源文稿（source_document或已缓存文本）；程序能核区间和原句，执行者仍须复听该位置。详见[入口](entry-and-delivery.md)。

将声音 RPC 或下载结果中的 `album_id` 写在 selection 顶层。 新视频选段默认 `subtitle_source=realtime`，需要直接做整轨原声识别时可设 `config.subtitle_source` 为 `asr`。`config.shared_root` 使用稳定的持久目录，每条 `source_audio` 填实际下载或已核验的本地原声路径。纯图片首次提供creative_options真实确认；网页不以纯图片画风问答为入口门槛。同专辑后续可省略，让脚本从专辑级档案恢复。密钥只用环境变量。

需要人工语义细分长段时，将 `caption_split_plan.json` 保存到任务目录。用当前带时码文稿的 `blocks_hash` 填 `document_sha256`，在 `blocks` 按父段 ID 写连续短句，如 `{"D0001":["原句前半","原句后半"]}`。拼回后须与该父段文字及次序一致，内部时码仍标为推断。

```bash
python scripts/flow.py select --input /batch/selection.json --manifest /batch/batch.json
```

select 已执行第一轮。脚本创建 jobs/<album>-<highlight_id>，固定ID与声音/摘要，不按排序换号。改成不同内容须新ID；修改切点保留该条身份并重跑受影响阶段。仅查看进度用 `flow.py status --manifest /batch/batch.json`。处理待办后才续跑，例如 `flow.py batch --manifest /batch/batch.json --only K01 K03`。详见[批处理与耗时](performance.md)。

## 待办

| stage | Agent/平台做什么 | 脚本继续执行 |
|---|---|---|
| analyze_highlights | 按完整价值写cut_plan与content | 注册稳定身份 |
| cut_speed | 根据cut_review_request核对句首尾和语义边界，写真实证据 | 按所选速度保音高裁切/拼接，写出源区间与最终时间轴映射 |
| subtitles | 通读真实unit与上下文，核对术语、人名、数字、引文、分句 | 校验全部unit覆盖、依据和真实时码，输出字幕 |
| storyboard | 补 visual_bible、storyboard、copy 与专辑视觉设定；团队版自动编译 image_manifest | 绑定时码与专辑画风，每集竖封面/横正文low生图和本地纯色包框、下载、技术校验与标题检查 |
| publish_handoff | 按清单上传并回填；已配置上传适配器则自动 | 字节核验、仅竖版交接与完整请求序列 |

awaiting_agent不是向用户提问；awaiting_user用于缺失画风等真实选择；awaiting_platform用于上传。用户要求的额外审核按其要求执行，不伪造审批。具体失败只读对应日志/文件，不重复全量检查。

## 分镜与文案

storyboard.shots的start/end使用**最终音频秒**，从0连续覆盖全音频，镜头ID唯一并与image_manifest对应。每镜补充source_unit_ids、beat、画面描述、人物/器物/场景和依据。按内容节点调整数量，无7～9张硬上限。

```json
{"shots":[{"id":"SH001","start":0,"end":24,"source_unit_ids":["真实unit ID"],"beat":"解释本镜的一个信息点"}]}
```

上例只是单镜结构，不是完整360秒分镜。必须补齐所有真实镜头到最终音频末尾。

`copy.json` 包含 `episode_title`、`cover_title_lines`、`title_line1`、`title_line2` 和可选的 `album_core_label`。专辑名沿用本任务的 `album_name`，来源为声音 RPC 的 `albumTitle`。先读本job的cover_design_reference.json（若有），沿用同专辑标题语气与封面构图逻辑；首次封面另写cover_design.json以便核对后入共享档案。完整标题episode_title与cover_title_lines拼接必须逐字相同；封面可一行或两行，不因上方核心人物字样而省略完整标题。正文标题按layout-profile.json指定字体实测宽度，允许自然问号，过长精简文案而不减字号；详见branding-layout.md。旧任务已有cta/notice字段允许保留但完全忽略，不要求补写、不审核这些未显示字段，也不生成末尾钩子或AI提示文字。

0～1秒仅封面及品牌PNG，没有独立文字。所有正文文字、小专辑封面及贴纸从1秒开始；音频从0播放。字幕保留发布 CSV 中经核对的句级或词级边界，只在交接展示层隐藏首秒：首秒内结束的cue不显示，跨1秒的cue从1秒显示到原end，后续cue原样，不加全局1秒偏移。

image_manifest含quality=low、独立cover_portrait（原生1024×1536，全宽铺放并上下延展至1080×1920）及所有SH镜头（横向1536×1024等）。封面9:16，示例正文图3:2。上下包框按实际正文在本机生成并缓存，不能列进逐集image_manifest；正式素材以固定专辑背景适配1080×1920，不裁掉知识要点。

```json
{"output_dir":"images/generated","quality":"low","images":[
 {"id":"cover_portrait","filename":"cover_portrait.png","size":"1024x1536","cover_fit":"full_width_9x16","prompt":"脚本编译已确认的标题、主体及原生图安全区位置"},
 {"id":"SH001","filename":"SH001.png","size":"1536x1024","prompt":"已定稿的本镜完整描述"}
]}
```

所有真实镜头都要列入；独立封面占正文首1秒，SH001对应画面从1秒继续，其余时码不偏移。不为封面另外插入1秒静音。恢复由脚本绑定当前版本；音频改变时重新核对受影响分镜，不仅改哈希冒充语义复核。

纯色包框、每集标题检查与示例字段详见[专辑视觉资产](album-visuals.md)。cover_title_lines示例：["武则天的父亲请袁天罡看相，","他为啥不敢去？"]，episode_title为同一内容的完整单行；这是布局示例，不是当前专辑默认标题。

原声、专辑名称和封面按每条声音 ID [获取](rpc-audio-source.md)。如显式用总表补充已有文稿，保留 `master_catalog` 行快照。已有专辑视觉参考用 `album_visuals` 保留。[总表字段与用法](master-catalog.md)

纯图片路线的 10 分钟正文按 80～100 张图、约 7 秒一镜规划，其他时长同比例。草稿名为“专辑名_声音ID_视频标题”。
