# 基于原声的知识文化字幕核对

默认按声音 ID 获取并缓存带毫秒时码的 AI 文稿。若已有原始接口 JSON，可在选段清单的每条声音上指定 `segments[].ai_doc_path`。保留 `startTime`、`endTime` 和 `text`；已合并的 TXT 或 Markdown 可作核对文字。全篇语义核对仍用 full 模式。

## 默认的视频字幕来源

新建视频选段默认使用 `subtitle_source=realtime`。字幕按最终原声音轨的剪点和倍速映射时间轴，优先复用同一声音已有的带时码 AI 文稿。

1. AI 文稿时间轴可靠时保留原有父段落的起止时间。太长的段落按原文语义拆成更短的字幕；拆分后的行保持在对应父段落内，顺序一致且相邻行不重叠。推断出的子行时间边界标为 `inferred_document`。此类行时间用于普通字幕，要求逐词动画的范围仍需实际词级时间戳。
2. 文稿缺失、覆盖不足或父段落时码无法可靠对应最终音轨时，按 `paraformer-v2`、`paraformer-8k-v2`、`paraformer-realtime-v2`、`paraformer-realtime-8k-v2` 的顺序识别最终原声音轨并检查时码。
3. 云端顺序无法取得可用时码时，使用当前配置的本地 ASR。可在 `local_asr.backend` 选择 `whisper` 或 `funasr`，或者使用已配置的 `WHISPER_MODEL` 或 `FUNASR_PYTHON` 和 `FUNASR_MODEL`。

同一最终音轨已有与当前来源和输入相符的已核验结果时直接复用。用 `caption_source_report.json` 核对本次来源、推断边界和实际回退。平台提交已发出但结果未知时先查看当前回执，再决定是否切换。

## 已有任务与常规识别

已有任务设 `subtitle_source=auto` 时，继续使用原有文稿声学校准流程。该流程用实际语音核查短句文稿、已证实的偏移、剪点及倍速，必要时补对齐；长段或大范围缺口可能需要整轨识别。已绑定的任务可继续恢复。

只用原声识别可显式设 `subtitle_source=asr`，按[百炼常规模型顺序](bailian-asr.md)取得整轨识别结果。网页动画默认给前 15 秒准备词级时码。其他逐词区间可设 `subtitle_word_ranges`，例如 `[[32,38]]` 表示最终正文音轨的第 32 至 38 秒。

## 流程

flow在subtitles待办时已生成subtitle_review_request.json；也可用`python scripts/run.py subtitles --job-dir /job`。读取当前request的完整units、context、suggested_cues、document_differences、词典与matched_terms。核对人名、术语、数字/单位、年代、否定、引文、因果和观点归属；只有真实完成检查才写checks=true。历史词表按quality-rules的contextual/strict解释，不为了消除命中而伪造字幕。

文稿未覆盖、识别也没有词的短暂停顿由脚本处理。若 timing_source.wordless_observations 列出达到一条字幕时长（4 秒）的无词区间，集中抽听这些范围。确认没有漏话时，在响应 gap_checks 逐项填写 start_us、end_us、no_missing_speech=true 和具体 observation；听到漏话须先补齐对应时码。

一次通读后，用 `"accept":"remaining"` 接受其余已确认字幕，只在 patches 填写修改项。已有适配器也可继续提供逐条 accept 编号。确有听辨分歧时，将时间点、原话候选和影响集中在一次询问中，收到答复只改相应字幕。大型请求可在独立工作文件中按语义段落分批阅读/编写，但最终响应必须带**同一request_hash**，按原序完整覆盖全部候选，由脚本统一校验；不能把整条长视频只检查首段。

审核响应只引用当前请求已绑定的 `unit_ids`，时间从单元记录读取。发布文字单行，保留句中必要标点，去除末尾标点。1～3 秒为常见目标，最多 4 秒、22 字、14 字/秒为可读性检查阈值。术语、人名和数量单位保持完整。需要实际边界时用有真实时间戳的对齐或识别结果。

## 差异响应

```json
{
 "request_hash":"复制当前真实请求哈希",
 "reviewer":"实际执行者",
 "checks":{"proper_names":true,"semantics":true,"content_risk":true,"timing_boundaries":true,"simplified_chinese":true,"segmentation":true},
 "protected_phrases":["本段实际术语"],
 "accept":"remaining",
 "patches":[{
  "candidate_ids":["本次实际需修正的候选ID"],
  "cues":[{
   "unit_ids":["当前请求中实际连续unit ID"],
   "corrected_text":"忠实于原声且有依据校正后的文字",
   "text":"相同内容的发布字幕","action":"keep",
   "reason":"具体修改理由","evidence":"具体原文位置或实际听音依据",
   "rule_ids":[],"needs_listen":false,"boundary_reason":"完整语义在此结束",
   "alignment_review":{"mode":"same_span","evidence":"实际等长同音纠正依据，首尾锚点保持不变"}
  }]
 }]
}
```

示例不是已完成的审核，ID、内容、理由必须换为真实结果。不得同时提交cues和accept/patches。patch可合并或拆分连续候选，但其units必须全部覆盖、保持顺序、无重复；也支持用完整cues响应，字段相同。

仅允许action=keep，text与corrected_text保持同样内容。ASR纠错与改写事实不同：corrected_text改变识别时需reason/evidence，等长局部同音可用alignment_review.mode=same_span；实际核对过局部音频/可靠对齐才能用audio_checked并记录具体区间；证据不足标uncertain/needs_listen，进入队列。不能声称做过未执行的复听。原声自身明显错误时换选段或报告，禁止rewrite/omit掩盖。

每条patch字幕填写boundary_reason。不足0.5秒、孤立单字、跨明显停顿需给具体short_utterance_reason/pause_reason或调整到真实unit边界，规则由subtitle_segmentation校验。

写完 subtitle_review_response.json 后直接执行一次 `python scripts/flow.py resume --job-dir /job`；批量任务用 `flow.py batch --manifest batch.json --only K01 K03`。同一次运行会套用响应、核对单位覆盖、输出字幕并推进下一阶段。仅单独诊断字幕时才使用 run.py subtitles --apply。needs_review 时先处理 subtitle_repair_queue.json；确实无法判断的听音疑点再交用户。

## 来源、缓存与自动适配器

final_transcript.json 与来源记录绑定最终音频；文稿路线同时绑定文稿、剪点、倍速、识别设置与逐词范围。输入变动时重新选择对应的时间轴。subtitle_history保留识别快照、精简响应、展开响应和变更证据；asr_corrected保留忠实校正版。字幕通过核对后写入同目录的 subtitles.csv 与 subtitles.srt；失败保留旧文件但不凭存在放行。相同上下文的已核对候选可复用，仍需确认本次语境，缓存不等于本条全部审核。

可配置subtitle_review_command为argv数组，接受`--request PATH --output PATH`；长视频合理提高subtitle_review_timeout（如900秒），不得以shell字符串执行。未配置时由当前Agent完成语义核对，不要求额外购买服务。ASR轮询超时保留既有任务，resume继续查询，不因等待超时重发。
