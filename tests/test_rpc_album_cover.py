from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import album_cover
import download_audio
import mosn_album_track as mosn
import shared_album
from artifacts import atomic_json, digest, file_hash, read_json


TRACK_ID = '123'
ALBUM_ID = '456'
ALBUM_PATH = '/storages/example/album.png'
COVER_URL = 'https://imagev2.xmcdn.com/storages/example/album.png'
AUDIO_URL = 'https://audio.example.test/source.m4a'
OLD_COVER_URL = 'https://old.example.test/table-cover.png'


def stream_response(content):
    response = MagicMock()
    response.__enter__.return_value.iter_content.return_value = [content[:24], content[24:]]
    return response


class RpcAlbumCoverTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = {'album_id': ALBUM_ID, 'shared_root': str(self.root / 'shared')}
        fixture = BytesIO()
        Image.new('RGB', (9, 7), (240, 20, 10)).save(fixture, 'PNG')
        self.picture = fixture.getvalue()

    def test_parser_uses_album_cover_path_and_never_track_cover(self):
        dto = {'trackId': int(TRACK_ID), 'albumId': int(ALBUM_ID), 'duration': 705,
               'coverPath': '/single-track.png', 'coverLarge': 'https://image.example.test/single-track.png'}
        response = Mock()
        response.json.side_effect = [
            {'body': {**dto, 'albumCoverPath': ALBUM_PATH}},
            {'body': {'success': True, 'baseTrackDto': dto}},
        ]
        with patch.object(mosn.requests, 'post', return_value=response):
            self.assertEqual(mosn.query_base_track_info(TRACK_ID)['album_cover_path'], ALBUM_PATH)
            self.assertFalse(mosn.query_base_track_info(TRACK_ID).get('album_cover_path'))

    def test_cover_is_verified_and_shared_by_tracks_in_the_album(self):
        info = {'album_id': ALBUM_ID, 'track_id': TRACK_ID, 'album_cover_path': ALBUM_PATH}
        with (
            patch.object(mosn, 'query_base_track_info') as query,
            patch.object(album_cover.requests, 'get', return_value=stream_response(self.picture)) as get,
        ):
            first = album_cover.fetch(TRACK_ID, self.cfg, info=info)
            second = album_cover.fetch('124', self.cfg)
        query.assert_not_called()
        get.assert_called_once()
        self.assertEqual(get.call_args.args, (COVER_URL,))
        self.assertTrue(get.call_args.kwargs['stream'])
        self.assertEqual(first['album_cover_status'], 'available')
        self.assertEqual(second['album_cover_status'], 'available')
        path = Path(first['album_cover_path'])
        self.assertTrue(path.is_absolute())
        self.assertEqual(path.read_bytes(), self.picture)
        self.assertEqual(file_hash(path), first['album_cover_sha256'])
        self.assertEqual(second['album_cover_path'], str(path))

    def test_corrupt_cover_does_not_discard_verified_audio(self):
        info = {'track_id': TRACK_ID, 'album_id': ALBUM_ID, 'track_name': '示例',
                'duration': 705, 'track_play_path': AUDIO_URL, 'audio_format': 'm4a',
                'audio_path_field': 'playPath64', 'album_cover_path': ALBUM_PATH}
        audio = b'isolated audio fixture'
        responses = {AUDIO_URL: stream_response(audio), COVER_URL: stream_response(b'not an image')}
        with (
            patch.object(mosn, 'query_base_track_info', return_value=info) as query,
            patch.object(download_audio.requests, 'get', side_effect=lambda url, **_: responses[url]),
            patch.object(download_audio.entry_preflight, 'probe', return_value=705),
        ):
            result = download_audio.download_track(TRACK_ID, self.root / 'audio', cfg=self.cfg)
        query.assert_called_once()
        self.assertEqual(result['status'], 'downloaded')
        self.assertEqual(result['album_cover_status'], 'failed')
        self.assertFalse(result.get('album_cover_path'))
        self.assertEqual(Path(result['path']).read_bytes(), audio)

    def test_workflow_does_not_fetch_legacy_catalog_cover(self):
        row = {'track_id': TRACK_ID, 'album_id': ALBUM_ID, 'album_name': '示例专辑',
               'track_name': '示例声音', 'album_cover_url': OLD_COVER_URL, 'transcript': '正文。'}
        for i, path in enumerate((ALBUM_PATH, '')):
            job = self.root / f'job-{i}'
            cfg = {**self.cfg, 'shared_root': str(self.root / f'shared-{i}'),
                   'requested_track_id': TRACK_ID, 'master_catalog': {
                       'track_id': TRACK_ID, 'selected_row': row, 'row_sha256': digest(row),
                   }}
            atomic_json(job / 'config.json', cfg)
            with (
                self.subTest(album_cover_path=path),
                patch.object(mosn, 'query_base_track_info', return_value={
                    'album_id': ALBUM_ID, 'track_id': TRACK_ID, 'album_cover_path': path,
                }) as query,
                patch.object(album_cover.requests, 'get', return_value=stream_response(self.picture)) as get,
            ):
                self.assertEqual(shared_album.fetch(job, cfg), '')
            query.assert_called_once()
            report = read_json(job / 'album_cover.json')
            if path:
                get.assert_called_once()
                self.assertEqual(get.call_args.args, (COVER_URL,))
                bound = read_json(job / 'config.json')['album_visuals']
                self.assertEqual(bound['reference_image'], report['album_cover_path'])
                self.assertEqual(Path(bound['reference_image']).read_bytes(), self.picture)
            else:
                get.assert_not_called()
                self.assertEqual(report['album_cover_status'], 'missing')

    def test_preserves_existing_manual_or_style_only_reference(self):
        for i, visuals in enumerate((
            {'reference_mode': 'user_image', 'reference_image': 'manual.png'},
            {'reference_mode': 'style_only'},
        )):
            with self.subTest(visuals=visuals):
                job = self.root / f'job-{i}'
                cfg = {**self.cfg, 'album_visuals': visuals}
                atomic_json(job / 'config.json', cfg)
                with patch.object(album_cover, 'fetch') as fetch:
                    album_cover.bind(job, cfg, TRACK_ID)
                fetch.assert_not_called()
                self.assertEqual(read_json(job / 'config.json')['album_visuals'], visuals)


if __name__ == '__main__':
    unittest.main()
