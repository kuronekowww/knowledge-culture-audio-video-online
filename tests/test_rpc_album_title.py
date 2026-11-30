"""Regression checks for opening a production job with only a sound ID."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from artifacts import atomic_json, read_json
import config
import download_audio
import draft_naming
import flow
import master_catalog
import mosn_album_track as mosn


TRACK_ID = '123'
ALBUM_ID = '456'
ALBUM_NAME = 'RPC 示例专辑'
TRACK_NAME = '单集声音标题'


class AlbumTitleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.jobs = self.root / 'jobs'
        self.shared = self.root / 'shared'
        self.job = self.jobs / f'{ALBUM_ID}-{TRACK_ID}-analysis'
        self.info = {'track_id': TRACK_ID, 'album_id': ALBUM_ID, 'album_name': ALBUM_NAME,
                     'track_name': TRACK_NAME, 'duration': 705, 'track_play_path': 'https://audio.example.test/source.m4a',
                     'audio_format': 'm4a', 'audio_path_field': 'playPath64'}

    def test_distinguishes_album_title_from_track_title(self):
        dto = {'trackId': int(TRACK_ID), 'albumId': int(ALBUM_ID), 'duration': 705,
               'title': TRACK_NAME, 'albumTitle': f'  {ALBUM_NAME}  '}
        for payload in ({'body': dto}, {'body': {'baseTrackDto': dto}}):
            response = Mock()
            response.json.return_value = payload
            with self.subTest(payload=payload), patch.object(mosn.requests, 'post', return_value=response):
                info = mosn.query_base_track_info(TRACK_ID)
                self.assertEqual(info['album_name'], ALBUM_NAME)
                self.assertEqual(info['track_name'], TRACK_NAME)

    def test_blank_album_title_does_not_become_track_title(self):
        response = Mock()
        response.json.return_value = {'body': {'trackId': int(TRACK_ID), 'albumId': int(ALBUM_ID),
                                                'duration': 705, 'title': TRACK_NAME, 'albumTitle': ' \t '}}
        with patch.object(mosn.requests, 'post', return_value=response):
            info = mosn.query_base_track_info(TRACK_ID)
        self.assertFalse(info.get('album_name'))
        self.assertEqual(info['track_name'], TRACK_NAME)

    def _start(self, *args, info=None):
        output = io.StringIO()
        with (patch.object(config, 'JOBS_DIR', self.jobs), patch.object(config, 'SHARED_ROOT', self.shared),
              patch.object(sys, 'argv', ['flow.py', 'start', '--track-id', TRACK_ID, *args]),
              patch.object(download_audio, 'resolve_track_info', return_value=info or self.info) as resolve,
              patch.object(flow, 'execute', return_value={'status': 'awaiting_agent'}) as execute,
              redirect_stdout(output)):
            code = flow.main()
        self.assertEqual(code, 0, output.getvalue())
        resolve.assert_called_once()
        self.assertEqual(resolve.call_args.args[0], TRACK_ID)
        self.assertEqual(execute.call_args.args[0], [self.job])

    def test_track_only_start_does_not_query_default_catalog_and_uses_official_name(self):
        self.shared.mkdir()
        (self.shared / 'master-catalog.json').write_text('invalid old index', encoding='utf-8')
        atomic_json(self.job / 'copy.json', {'episode_title': '已有标题'})
        with patch.object(master_catalog, 'lookup', side_effect=AssertionError('catalog should not be read')):
            self._start()
        cfg = read_json(self.job / 'config.json')
        self.assertEqual(cfg['album_id'], ALBUM_ID)
        self.assertEqual(cfg['requested_track_id'], TRACK_ID)
        self.assertEqual(cfg['album_name'], ALBUM_NAME)
        self.assertNotIn('master_catalog', cfg)
        copy = read_json(self.job / 'copy.json')
        self.assertEqual(copy['album_name'], ALBUM_NAME)
        self.assertEqual(copy['episode_title'], '已有标题')
        atomic_json(self.job / 'cut_plan.json', {'track_id': TRACK_ID})
        self.assertEqual(draft_naming.requested(self.job, cfg), f'{ALBUM_NAME}_{TRACK_ID}_已有标题')

    def test_missing_rpc_title_preserves_existing_name(self):
        settings = {'requested_track_id': TRACK_ID, 'album_id': ALBUM_ID, 'album_name': ALBUM_NAME,
                    'album_name_source': 'mosn'}
        atomic_json(self.job / 'config.json', settings)
        atomic_json(self.job / 'copy.json', {'album_name': ALBUM_NAME, 'episode_title': '已有标题'})
        self._start(info={**self.info, 'album_name': None})
        self.assertEqual(read_json(self.job / 'config.json')['album_name'], ALBUM_NAME)
        self.assertEqual(read_json(self.job / 'copy.json')['album_name'], ALBUM_NAME)

    def test_explicit_catalog_provides_transcript_but_does_not_override_album_name(self):
        catalog = self.root / 'catalog.json'
        atomic_json(catalog, {'schema': 'knowledge-master-catalog/v1', 'rows': [
            {'track_id': TRACK_ID, 'album_id': ALBUM_ID, 'album_name': '旧表名称', 'transcript': '已有文稿'}
        ]})
        self._start('--catalog', str(catalog))
        cfg = read_json(self.job / 'config.json')
        self.assertEqual(cfg['album_name'], ALBUM_NAME)
        self.assertEqual(master_catalog.selected_row(self.job, cfg)['transcript'], '已有文稿')
        self.assertEqual(read_json(self.job / 'copy.json')['album_name'], ALBUM_NAME)

    def test_legacy_audio_receipt_gets_album_title_without_downloading_audio_again(self):
        settings = {'shared_root': self.shared}
        def fetch_fixture(_info, entry):
            audio = entry / 'verified.m4a'
            audio.write_bytes(b'synthetic audio bytes')
            return audio, 705.0

        with (patch.object(mosn, 'query_base_track_info', return_value=self.info),
              patch.object(download_audio, '_fetch_media', side_effect=fetch_fixture),
              patch.object(download_audio.album_cover, 'fetch', return_value={'album_cover_status': 'missing'})):
            first = download_audio.download_track(TRACK_ID, self.root / 'first', cfg=settings)
        receipt, = self.shared.rglob('audio.json')
        saved = read_json(receipt)
        self.assertEqual(saved['album_name'], ALBUM_NAME)
        del saved['album_name']
        atomic_json(receipt, saved)
        with (patch.object(mosn, 'query_base_track_info', return_value=self.info) as lookup,
              patch.object(download_audio, '_fetch_media', side_effect=AssertionError('audio download repeated')),
              patch.object(download_audio.album_cover, 'fetch', return_value={'album_cover_status': 'missing'})):
            second = download_audio.download_track(TRACK_ID, self.root / 'second', cfg=settings)
        lookup.assert_called_once()
        self.assertEqual(second['status'], 'skipped')
        self.assertEqual(second['sha256'], first['sha256'])
        self.assertEqual(second['album_name'], ALBUM_NAME)
        self.assertEqual(read_json(receipt)['album_name'], ALBUM_NAME)
        self.assertEqual(Path(second['path']).read_bytes(), b'synthetic audio bytes')


if __name__ == '__main__':
    unittest.main()
