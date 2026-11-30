import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import download_audio
import mosn_album_track as mosn
import run


TRACK_ID = '123'
ALBUM_ID = '456'
ENDPOINT = 'https://mosn.example.test/rpc'
SIGNED_URL = 'https://audio.example.test/source.m4a?signature=fixture-only'
OLD_URL = 'https://old.example.test/from-table.mp3'


class TrackInfoTests(unittest.TestCase):
    def test_mosn_request_and_response_shapes(self):
        dto = {
            'success': True, 'trackId': int(TRACK_ID), 'albumId': int(ALBUM_ID),
            'title': '示例原声', 'duration': 705, 'isTrailer': 0,
            'playPathDto': {'playPath64': SIGNED_URL, 'originPlayPath': '/source.mp3'},
        }
        for payload in (
            {'body': dto, 'methodName': 'queryBaseTrackInfo'},
            {'body': {'success': True, 'baseTrackDto': dto}},
            {'success': True, 'baseTrackDto': dto},
        ):
            with self.subTest(payload=payload):
                response = Mock()
                response.json.return_value = payload
                with patch.object(mosn.requests, 'post', return_value=response) as post:
                    info = mosn.query_base_track_info('0' + TRACK_ID, {'mosn_base_url': ENDPOINT})
                self.assertEqual(post.call_args.args, (ENDPOINT,))
                self.assertEqual(post.call_args.kwargs['json'], {'trackId': int(TRACK_ID)})
                self.assertEqual(post.call_args.kwargs['headers'], {
                    'x-client-app': 'mainstay-mcp-proxy',
                    'x-request-group': 'track-cell-proxy',
                    'x-request-method': 'queryBaseTrackInfo',
                    'x-request-scope': 'default',
                    'x-request-service': 'com.ximalaya.track.cell.api.thrift.TrackCellProxyService$Iface',
                    'x-request-timeout': '3000',
                    'Content-Type': 'application/json',
                })
                self.assertEqual(info, {
                    'track_id': TRACK_ID, 'album_id': ALBUM_ID, 'track_name': '示例原声',
                    'duration': 705, 'is_trailer': False, 'track_play_path': SIGNED_URL,
                    'audio_format': 'm4a', 'audio_path_field': 'playPath64',
                })


class DownloadTrackTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.shared = self.root / 'shared'
        self.cfg = {'album_id': ALBUM_ID, 'mosn_base_url': ENDPOINT,
                    'shared_root': str(self.shared)}
        self.rpc_info = {
            'track_id': TRACK_ID, 'album_id': ALBUM_ID, 'track_name': '示例原声',
            'duration': 705, 'audio_path_field': 'playPath64', 'audio_format': 'm4a',
            'track_play_path': SIGNED_URL,
        }
        self.media = b'synthetic media fixture'
        self.response = MagicMock()
        self.response.__enter__.return_value.iter_content.return_value = [self.media]

    def test_shared_cache_reuses_verified_audio_without_an_rpc_call(self):
        with (
            patch.object(mosn, 'query_base_track_info', return_value=self.rpc_info) as query,
            patch.object(download_audio.requests, 'get', return_value=self.response) as get,
            patch.object(download_audio.entry_preflight, 'probe', return_value=704.8),
        ):
            first = download_audio.download_track(TRACK_ID, self.root / 'first', cfg=self.cfg)
            second = download_audio.download_track(TRACK_ID, self.root / 'second', cfg=self.cfg)
        query.assert_called_once_with(TRACK_ID, {'mosn_base_url': ENDPOINT})
        self.assertEqual(get.call_args.args, (SIGNED_URL,))
        get.assert_called_once()
        self.assertEqual((first['status'], second['status']), ('downloaded', 'skipped'))
        self.assertEqual(first['sha256'], second['sha256'])
        self.assertEqual(Path(second['path']).read_bytes(), self.media)
        receipts = list(self.shared.rglob('audio.json'))
        self.assertEqual(len(receipts), 1)
        for serialized in (receipts[0].read_text(), json.dumps(first), json.dumps(second)):
            self.assertNotIn('signature=fixture-only', serialized)
            self.assertNotIn('track_play_path', serialized)

    def test_wrong_album_rejected_before_downloading_media(self):
        info = {**self.rpc_info, 'album_id': '789'}
        with (
            patch.object(mosn, 'query_base_track_info', return_value=info),
            patch.object(download_audio.requests, 'get') as get,
        ):
            with self.assertRaisesRegex(ValueError, '789.*456.*不符'):
                download_audio.download_track(TRACK_ID, self.root / 'output', cfg=self.cfg)
        get.assert_not_called()

    def test_short_media_does_not_create_a_verified_receipt(self):
        with (
            patch.object(mosn, 'query_base_track_info', return_value=self.rpc_info),
            patch.object(download_audio.requests, 'get', return_value=self.response),
            patch.object(download_audio.entry_preflight, 'probe', return_value=180.0),
        ):
            with self.assertRaisesRegex(ValueError, '180.000.*705.*不符'):
                download_audio.download_track(TRACK_ID, self.root / 'output', cfg=self.cfg)
        self.assertEqual(list(self.shared.rglob('audio.json')), [])
        self.assertEqual(list(self.shared.rglob('*.m4a')), [])

    def test_download_stage_does_not_fall_back_to_a_csv_url(self):
        job = self.root / 'job'
        job.mkdir()
        table = job / 'source.csv'
        table.write_text(f'track_id,track_play_path\n{TRACK_ID},{OLD_URL}\n', encoding='utf-8')
        (job / 'cut_plan.json').write_text(json.dumps({'track_id': TRACK_ID}), encoding='utf-8')
        cfg = {**self.cfg, 'csv': str(table)}
        info = {**self.rpc_info, 'track_play_path': ''}
        with (
            patch.object(mosn, 'query_base_track_info', return_value=info) as query,
            patch.object(download_audio.requests, 'get') as get,
        ):
            message = run.stage_download_audio(job, cfg)
        self.assertIn('RPC 未返回可用的原声音频地址', message)
        query.assert_called_once_with(TRACK_ID, {'mosn_base_url': ENDPOINT})
        get.assert_not_called()
        self.assertFalse((job / 'download_result.json').exists())


if __name__ == '__main__':
    unittest.main()
