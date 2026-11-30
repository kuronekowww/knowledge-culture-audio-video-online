"""Regression checks for manuscript-first captions and ordered recognition recovery."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from artifacts import atomic_json, file_hash, read_json
import bailian_asr
import caption_routing
import document_context
import realtime_subtitles
import recognition_order
import timed_audio_alignment
import transcription_cache


CLOUD_ORDER = [
    'paraformer-v2',
    'paraformer-8k-v2',
    'paraformer-realtime-v2',
    'paraformer-realtime-8k-v2',
]


class RealtimeSubtitleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.job = Path(temp.name)
        self.audio = self.job / 'voice.wav'
        with wave.open(str(self.audio), 'wb') as output:
            output.setparams((1, 1, 8000, 0, 'NONE', ''))
            output.writeframes(bytes([128]) * 120000)
        self.config = {'album_id': '47', 'shared_root': str(self.job / 'cache'),
                       'subtitle_source': 'realtime', 'ai_doc_path': 'document.json',
                       'speed': 1.2,
                       'local_asr': {'backend': 'whisper', 'model': 'fixture-model.bin'}}
        self.clip = {'start': 20.0, 'end': 38.0, 'output_start': 0.0, 'output_end': 15.0}
        atomic_json(self.job / 'cut_plan.json', {'track_id': '119', 'clips': [self.clip], 'speed': 1.2})
        atomic_json(self.job / 'cut_result.json', {
            'speed': 1.2, 'body_sha256': file_hash(self.audio),
            'segments': [{'path': str(self.audio), 'clips': [self.clip]}],
        })
        self.blocks = [
            {'startTime': 20600, 'endTime': 23000, 'text': '从这里开始。'},
            {'startTime': 23000, 'endTime': 30200, 'text': '兄弟俩收来旧电视，修好以后拿到市场。'},
            {'startTime': 30800, 'endTime': 37400, 'text': '他们攒下了路费，随后坐上北去的火车。'},
        ]

    def write_document(self, blocks, track=119):
        atomic_json(self.job / 'document.json', {'trackId': track, 'body': blocks})

    def test_reliable_same_track_manuscript_skips_acoustic_probes_and_recognition(self):
        self.write_document(self.blocks)
        doc = document_context.caption_document(self.job, self.config)
        atomic_json(self.job / realtime_subtitles.SPLIT_PLAN, {
            'document_sha256': doc['blocks_hash'],
            'blocks': {doc['blocks'][1]['id']: ['兄弟俩收来旧电视，', '修好以后拿到市场。']},
        })
        with (
            patch.object(timed_audio_alignment, 'acquire', side_effect=AssertionError('无需声学探测')),
            patch.object(bailian_asr, 'transcribe_attempt', side_effect=AssertionError('无需云端识别')),
            patch.object(transcription_cache, 'transcribe', side_effect=AssertionError('无需本地识别')),
        ):
            self.assertEqual(caption_routing.select_transcript(self.job, self.config), '')
        transcript = read_json(self.job / 'final_transcript.json')
        report = read_json(self.job / caption_routing.REPORT)
        self.assertEqual(transcript['backend'], realtime_subtitles.SOURCE)
        self.assertEqual(report['route'], realtime_subtitles.SOURCE)
        self.assertFalse((self.job / recognition_order.RECORD).exists())
        self.assertGreater(report['estimated_cues'], 0)

        expected = [(0.5, 2.5), (2.5, 8.5), (9.0, 14.5)]
        for parent, (start, end) in zip(doc['blocks'], expected):
            with self.subTest(block=parent['id']):
                cues = [cue for cue in transcript['segments'] if cue['block_ids'] == [parent['id']]]
                self.assertTrue(cues)
                self.assertAlmostEqual(cues[0]['start'], start)
                self.assertAlmostEqual(cues[-1]['end'], end)
                self.assertEqual(''.join(cue['text'] for cue in cues), parent['text'])
                self.assertTrue(all(cue['start'] < cue['end'] for cue in cues))
                for left, right in zip(cues, cues[1:]):
                    self.assertAlmostEqual(left['end'], right['start'])
                origin = realtime_subtitles.SOURCE if len(cues) > 1 else 'document_segment'
                self.assertEqual({cue['timing_source'] for cue in cues}, {origin})

    def test_invalid_or_insufficient_manuscript_tries_cloud_not_document(self):
        sparse = [
            {'startTime': 20600, 'endTime': 21800, 'text': '开始。'},
            {'startTime': 27800, 'endTime': 29000, 'text': '后续。'},
            {'startTime': 35000, 'endTime': 36200, 'text': '结束。'},
        ]
        fixtures = [
            ('wrong_track', self.blocks, 999),
            ('insufficient_coverage', sparse, 119),
            ('invalid_json', None, 119),
        ]
        for name, blocks, track in fixtures:
            with self.subTest(case=name):
                if blocks is None:
                    (self.job / 'document.json').write_text('{broken', encoding='utf-8')
                else:
                    self.write_document(blocks, track)
                with (
                    patch.object(bailian_asr, 'transcribe_attempt', return_value={'status': 'succeeded'}) as cloud,
                    patch.object(transcription_cache, 'transcribe', side_effect=AssertionError('云端成功，无需本地')),
                ):
                    self.assertEqual(caption_routing.select_transcript(self.job, self.config), '')
                cloud.assert_called_once()
                self.assertEqual(cloud.call_args.args[1]['asr']['model'], CLOUD_ORDER[0])
                report = read_json(self.job / caption_routing.REPORT)
                self.assertEqual(report['route'], 'realtime_recognition')
                self.assertTrue(report['reason'])
                self.assertFalse((self.job / 'final_transcript.json').exists())

    def test_all_four_cloud_models_precede_local_after_terminal_rejections(self):
        tried = []

        def reject(job, cfg):
            tried.append(cfg['asr']['model'])
            return {'status': 'failed', 'error': '模型不可用'}

        def local(job, cfg):
            tried.append(cfg['asr']['backend'])
            self.assertEqual(cfg['asr'], self.config['local_asr'])
            return ''

        # The missing local manuscript represents the case where recognition is required.
        with (
            patch.object(bailian_asr, 'transcribe_attempt', side_effect=reject),
            patch.object(transcription_cache, 'transcribe', side_effect=local),
        ):
            self.assertEqual(caption_routing.select_transcript(self.job, self.config), '')

        self.assertEqual(tried, [*CLOUD_ORDER, 'whisper'])
        record = read_json(self.job / recognition_order.RECORD)
        self.assertEqual(record['selected'], 'whisper')
        self.assertEqual([attempt['status'] for attempt in record['attempts']],
                         ['failed', 'failed', 'failed', 'failed', 'succeeded'])
        self.assertEqual(recognition_order.effective(self.job, self.config, 'realtime')['asr'],
                         self.config['local_asr'])

    def test_pending_cloud_task_stops_order_and_resumes_the_same_model(self):
        outcomes = [
            {'status': 'failed', 'error': '模型不可用'},
            {'status': 'unresolved', 'error': '保留任务回执'},
        ]
        with (
            patch.object(bailian_asr, 'transcribe_attempt', side_effect=outcomes) as cloud,
            patch.object(transcription_cache, 'transcribe', side_effect=AssertionError('等待时不能转本地')),
        ):
            self.assertEqual(caption_routing.select_transcript(self.job, self.config), '保留任务回执')
        self.assertEqual([invocation.args[1]['asr']['model'] for invocation in cloud.call_args_list], CLOUD_ORDER[:2])
        pending = read_json(self.job / recognition_order.RECORD)
        self.assertEqual(pending['status'], 'unresolved')
        self.assertIsNone(pending['selected'])

        with (
            patch.object(bailian_asr, 'transcribe_attempt', return_value={'status': 'succeeded'}) as resume,
            patch.object(transcription_cache, 'transcribe', side_effect=AssertionError('云端已恢复')),
        ):
            self.assertEqual(caption_routing.select_transcript(self.job, self.config), '')
        resume.assert_called_once()
        self.assertEqual(resume.call_args.args[1]['asr']['model'], CLOUD_ORDER[1])
        record = read_json(self.job / recognition_order.RECORD)
        self.assertEqual([(attempt['model'], attempt['status']) for attempt in record['attempts']],
                         [(CLOUD_ORDER[0], 'failed'), (CLOUD_ORDER[1], 'succeeded')])


if __name__ == '__main__':
    unittest.main()
