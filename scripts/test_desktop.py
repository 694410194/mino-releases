import base64
import hashlib
import json
import plistlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import yaml

from desktop import BUILD, check_run, publish, stage, verify, verify_embedded, verify_jobs


class Delivery(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.run = dict(id=12, head_repository=dict(full_name=BUILD), head_branch='master',
                        path='.github/workflows/agent-build.yml', event='workflow_dispatch',
                        head_sha='c'*40, conclusion='success',
                        display_title=f"agent {'a'*40} plugins={'b'*40} packages=true")
        self.revisions = check_run(self.run, '12')

    def test_build_gates(self):
        jobs = [dict(name=name, conclusion='success') for name in
                ['revisions', 'Agent / checks', 'Agent / win-x64', 'Agent / mac-arm64']]
        verify_jobs(jobs)
        for job in jobs:
            with self.assertRaises(ValueError):
                verify_jobs([other for other in jobs if other is not job])
            with self.assertRaises(ValueError):
                verify_jobs([{**other, 'conclusion': 'skipped'} if other is job else other for other in jobs])

    def test_reject_other_source(self):
        for change in [dict(id=13), dict(head_branch='test'), dict(conclusion='failure'),
                       dict(event='push'), dict(path='other.yml'), dict(display_title='other')]:
            with self.assertRaises(ValueError):
                check_run({**self.run, **change}, '12')

    def package(self, target, bad=False):
        win = target == 'win-x64'
        name = f'mino-1.0.0-{target}-unsigned'
        payload = name + ('.exe' if win else '.zip')
        blob = b'payload'
        def sha(data):
            return base64.b64encode(hashlib.sha512(data).digest()).decode()
        info = dict(url=payload, size=len(blob), sha512=sha(blob))
        manifest = dict(version='1.0.0', files=[info], path=payload)
        files = {payload: blob, payload + '.blockmap': b'map',
                 'stable.yml' if win else 'stable-mac.yml': yaml.safe_dump(manifest).encode()}
        if not win:
            files[name + '.dmg'] = b'installer'
        receipt = dict(self.revisions, target=target, version='1.0.0', artifacts=[
            dict(name=k, size=len(v), sha512=sha(v)) for k, v in files.items()])
        if bad:
            files[payload] = b'damaged'
        archive = self.root / 'bundle.zip'
        with ZipFile(archive, 'w') as bundle:
            bundle.writestr('receipt.json', json.dumps(receipt))
            for key, data in files.items():
                bundle.writestr(key, data)
        return archive

    def test_feed_names_and_both_platforms(self):
        for target in ('win-x64', 'mac-arm64'):
            stage(self.package(target), target, '1.0.0', self.revisions, self.root)
        self.assertEqual(yaml.safe_load((self.root / 'stable.yml').read_bytes())['path'], 'Mino-Setup-1.0.0.exe')
        self.assertTrue((self.root / 'Mino-Setup-1.0.0.dmg').is_file())
        self.assertEqual((self.root / 'nightly-mac.yml').read_bytes(), (self.root / 'stable-mac.yml').read_bytes())

    def test_corruption_and_mixed_receipts(self):
        target = 'win-x64'
        with self.assertRaisesRegex(ValueError, 'Receipt mismatch'):
            stage(self.package(target), target, '1.0.0', dict(self.revisions, build='d'*40), self.root)
        with self.assertRaisesRegex(ValueError, 'Payload mismatch'):
            stage(self.package(target, bad=True), target, '1.0.0', self.revisions, self.root)

    def test_embedded_updater_and_missing_tool(self):
        prefix = 'Mino.app/Contents/'
        for platform in ('mac-arm64', 'win-x64'):
            with ZipFile(self.root / 'mino-1.0.0-mac-arm64-unsigned.zip', 'w') as bundle:
                bundle.writestr(prefix + 'Info.plist', plistlib.dumps(dict(CFBundleShortVersionString='1.0.0')))
                bundle.writestr(prefix + 'Resources/app-update.yml', yaml.safe_dump(dict(
                    provider='generic', channel='stable', url=f'https://download.mino.baby/dsh-desk/feeds/{platform}/')))
            if platform == 'mac-arm64':
                verify_embedded(self.root, 'mac-arm64', '1.0.0')
            else:
                with self.assertRaisesRegex(ValueError, 'updater'):
                    verify_embedded(self.root, 'mac-arm64', '1.0.0')
        with self.assertRaises(FileNotFoundError):
            verify_embedded(self.root, 'win-x64', '1.0.0', str(self.root / 'missing-tool'))

    def test_no_writes_on_failed_api_or_repeated_version(self):
        with patch('desktop.github', side_effect=subprocess.CalledProcessError(1, 'gh')) as gh:
            with self.assertRaises(subprocess.CalledProcessError):
                verify('12', '1.0.0', self.root)
            self.assertEqual(gh.call_count, 1)
        with patch('desktop.github', return_value='v1.0.0\n') as gh:
            with self.assertRaises(ValueError):
                publish('1.0.0', self.root)
            self.assertEqual(gh.call_count, 1)

    def test_wrong_server_digest_stays_draft(self):
        (self.root / 'file').write_bytes(b'payload')
        with patch('desktop.github', side_effect=['', '[]', '', '', '{"isDraft":true,"assets":[]}']) as gh:
            with self.assertRaisesRegex(ValueError, 'Uploaded assets'):
                publish('1.0.0', self.root)
            self.assertEqual(gh.call_count, 5)
