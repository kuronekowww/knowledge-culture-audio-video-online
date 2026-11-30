"""Draft short subtitle cues inside the original AI-document time windows."""
import math
import re

from artifacts import atomic_json, digest, file_hash, read_json

SOURCE = 'inferred_document'
SPLIT_PLAN = 'caption_split_plan.json'
MAX_LINE_UNITS = 22
MAX_CUE_SECONDS = 4.0
BOUNDARY = re.compile(r'[，、；。！？：,.!?;:]')
TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._%+-]*|.', re.DOTALL)


def recipe(job, cfg, document):
    return digest({
        'document': document['blocks_hash'], 'cut': read_json(job / 'cut_result.json'),
        'splits': read_json(job / SPLIT_PLAN), 'unreliable': cfg.get('caption_document_unreliable'),
        'code': file_hash(__import__('pathlib').Path(__file__)),
    })


def _weight(line):
    return sum(1 if ord(char) > 127 else .55 for char in line if char.isalnum()) or 1


def _automatic_split(text, seconds):
    tokens = TOKEN.findall(text)
    count = max(math.ceil(_weight(text) / MAX_LINE_UNITS), math.ceil(seconds / MAX_CUE_SECONDS))
    if count <= 1:
        return [text]
    result = []
    for left in range(count, 1, -1):
        target = _weight(''.join(tokens)) / left
        cuts = []
        weight = 0
        for index, token in enumerate(tokens[:-1], 1):
            if token.strip():
                weight += _weight(token) if any(c.isalnum() for c in token) else 0
            if not any(c.isalnum() for c in token) and not BOUNDARY.search(token):
                continue
            if weight >= target * .55 and weight <= target * 1.5:
                cuts.append((abs(weight - target) - (target * .20 if BOUNDARY.search(token) else 0), index))
        if not cuts:
            break
        _, cut = min(cuts)
        result.append(''.join(tokens[:cut]))
        tokens = tokens[cut:]
    return [*result, ''.join(tokens)]


def _lines(block, splits, seconds):
    text = block['text']
    lines = splits.get(block['id'])
    if lines is None:
        return _automatic_split(text, seconds)
    if not isinstance(lines, list) or not lines or any(not isinstance(x, str) or not x.strip() for x in lines):
        raise ValueError(f'文稿细分 {block["id"]} 需要非空短句')
    if ''.join(''.join(lines).split()) != ''.join(text.split()):
        raise ValueError(f'文稿细分 {block["id"]} 必须完整保留原文字及次序')
    return lines


def _mapped_blocks(blocks, cuts, duration):
    for clip in cuts['segments'][0]['clips']:
        start, end = float(clip['start']), float(clip['end'])
        base = float(clip.get('output_start', 0))
        out_end = float(clip.get('output_end', duration))
        factor = (out_end - base) / (end - start)
        for block in blocks:
            lo, hi = block['start_ms'] / 1000, block['end_ms'] / 1000
            if hi <= start or lo >= end:
                continue
            # A semantic block spanning a hard cut cannot be timed from text alone.
            if lo < start - .12 or hi > end + .12:
                raise ValueError('AI 文稿有跨切点的段落，需实际识别该音轨')
            yield block, max(0, base + (max(lo, start) - start) * factor), min(duration, base + (min(hi, end) - start) * factor)


def draft(job, cfg, document, duration):
    reason = cfg.get('caption_document_unreliable')
    if reason:
        raise ValueError('已标记 AI 文稿不准：' + str(reason))
    if not document or not document.get('blocks') or document.get('invalid_blocks'):
        raise ValueError('缺少有效的带时码 AI 文稿')
    split_plan = read_json(job / SPLIT_PLAN, {})
    if split_plan and split_plan.get('document_sha256') != document['blocks_hash']:
        raise ValueError('细分方案对应的 AI 文稿版本已变化')
    splits = split_plan.get('blocks', {})
    if not isinstance(splits, dict):
        raise ValueError('细分方案 blocks 须为按原文稿段 ID 索引的短句')
    cuts = read_json(job / 'cut_result.json')
    rows, covered, previous = [], 0., 0.
    for block, start, end in _mapped_blocks(document['blocks'], cuts, duration):
        if previous - start > .24 or start - previous > (8.0 if not rows else 6.0):
            raise ValueError('AI 文稿有明显重叠或时码缺口，需识别实际音轨')
        start = max(start, previous)
        if end <= start:
            raise ValueError('AI 文稿时码无效')
        length = end - start
        lines = _lines(block, splits, length)
        # Avoid one-character flashes from heuristic breaks in short windows.
        if length < .5 * len(lines):
            lines = [block['text']]
        weights = [_weight(line) for line in lines]
        cursor, used = start, 0.
        for index, (line, weight) in enumerate(zip(lines, weights)):
            used += weight
            right = end if index == len(lines) - 1 else start + length * used / sum(weights)
            rows.append({'start': cursor, 'end': right, 'text': line, 'block_ids': [block['id']],
                         'timing_source': SOURCE if len(lines) > 1 else 'document_segment'})
            cursor = right
        covered += length
        previous = end
    if not rows or duration - previous > 8.0 or covered / duration < .74:
        raise ValueError('AI 文稿时码覆盖不足，需识别实际音轨')
    return rows


def apply(job, cfg, document, report_name):
    import subtitle_review

    audio = subtitle_review.audio_path(job)
    duration = subtitle_review.duration_us(audio)
    rows = draft(job, cfg, document, duration / 1e6)
    data = {'backend': SOURCE, 'segments': rows}
    subtitle_review.units_from_asr(data, duration)
    transcript = job / 'final_transcript.json'
    report = {'route': SOURCE, 'recipe': recipe(job, cfg, document),
              'document_sha256': document['blocks_hash'],
              'reference_groups': [list(dict.fromkeys(r['block_ids'][0] for r in rows))],
              'estimated_cues': sum(row['timing_source'] == SOURCE for row in rows),
              'note': '父段时码来自 AI 文稿。拆分后的内部时码是估计，须核对原声；不是声学字词时码。'}
    atomic_json(transcript, data)
    atomic_json(job / report_name, report)
    atomic_json(job / 'final_transcript.meta.json', {'schema': 2, 'source_kind': SOURCE,
                'audio_sha256': file_hash(audio), 'transcript_sha256': file_hash(transcript),
                'route_report_hash': digest(report)})
