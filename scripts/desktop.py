"""Verify the two installer archives before any release mutation."""
import base64
import hashlib
import json
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

import yaml

BUILD = '694410194/mino-build'
DESTINATION = '694410194/mino-releases'
TARGETS = ('win-x64', 'mac-arm64')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def github(*args):
    return subprocess.check_output(['gh', *args], text=True)


def read_api(url):
    return json.loads(github('api', url))


def digest(path, algorithm='sha256'):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, algorithm)


def check_run(run, run_id):
    require(run['id'] == int(run_id) and run['head_repository']['full_name'] == BUILD
            and run['path'] == '.github/workflows/agent-build.yml'
            and run['head_branch'] == 'master' and run['event'] == 'workflow_dispatch'
            and run['conclusion'] == 'success', 'Untrusted or incomplete build')
    match = re.fullmatch(r'agent ([0-9a-f]{40}) plugins=([0-9a-f]{40}) packages=true', run['display_title'])
    require(match and re.fullmatch('[0-9a-f]{40}', run['head_sha']), 'Expected a packaged build')
    return dict(source=match[1], plugins=match[2], build=run['head_sha'])


def stage(archive, target, version, revisions, output):
    win = target == 'win-x64'
    stem = f'mino-{version}-{target}-unsigned'
    payload = stem + ('.exe' if win else '.zip')
    feed = 'stable.yml' if win else 'stable-mac.yml'
    names = {payload, payload + '.blockmap', feed}
    if not win:
        names.add(stem + '.dmg')
    installer = f'Mino-Setup-{version}'
    with ZipFile(archive) as bundle:
        require(sorted(bundle.namelist()) == sorted(names | {'receipt.json'}), 'Unexpected bundle entries')
        receipt = json.loads(bundle.read('receipt.json'))
        for key, value in dict(revisions, version=version, target=target).items():
            require(receipt[key] == value, 'Receipt mismatch for ' + key)
        files = receipt['artifacts']
        require(sorted(item['name'] for item in files) == sorted(names), 'Incomplete receipt')
        for item in files:
            name = item['name']
            dest = output / name.replace(stem, installer) if win or name.endswith('.dmg') else output / name
            with bundle.open(name) as src, dest.open('xb') as dst:
                shutil.copyfileobj(src, dst)
            require(dest.stat().st_size == item['size'] > 0 and
                    base64.b64encode(digest(dest, 'sha512').digest()).decode() == item['sha512'],
                    'Payload mismatch ' + name)
    path = output / feed
    manifest = yaml.safe_load(path.read_bytes())
    item = next(f for f in files if f['name'] == payload)
    require(manifest['version'] == version and len(manifest['files']) == 1
            and manifest['files'][0]['url'] == payload and manifest.get('path', payload) == payload
            and manifest['files'][0]['size'] == item['size']
            and manifest['files'][0]['sha512'] == manifest.get('sha512', item['sha512']) == item['sha512'],
            'Invalid updater feed')
    if win:
        manifest['files'][0]['url'] = installer + '.exe'
        if 'path' in manifest:
            manifest['path'] = installer + '.exe'
        path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding='utf8')
    shutil.copyfile(path, output / feed.replace('stable', 'nightly'))


def verify_embedded(output, target, version, seven='7z'):
    if target == 'mac-arm64':
        with ZipFile(output / f'mino-{version}-mac-arm64-unsigned.zip') as mac:
            prefix = 'Mino.app/Contents/'
            info = plistlib.loads(mac.read(prefix + 'Info.plist'))
            require(info['CFBundleShortVersionString'] == version, 'Invalid macOS application version')
            config = mac.read(prefix + 'Resources/app-update.yml')
    else:
        require(target == 'win-x64', 'Unknown platform')
        with tempfile.TemporaryDirectory() as tmp:
            def extract(archive, *entries):
                subprocess.run([seven, 'e', str(archive), '-o' + tmp, '-y', *entries],
                               stdout=subprocess.DEVNULL, check=True)
            extract(output / f'Mino-Setup-{version}.exe', '$PLUGINSDIR/app-64.7z')
            extract(Path(tmp) / 'app-64.7z', 'resources/app-update.yml', 'Mino.exe')
            details = subprocess.check_output([seven, 'l', '-slt', str(Path(tmp) / 'Mino.exe')])
            lines = details.decode('utf-8', 'replace').splitlines()
            require('ProductName: Mino' in lines and 'FileVersion: ' + version in lines,
                    'Unexpected Windows application name or version')
            config = (Path(tmp) / 'app-update.yml').read_bytes()
    updater = yaml.safe_load(config)
    require(updater.get('provider') == 'generic' and updater.get('channel') == 'stable'
            and updater.get('url') == f'https://download.mino.baby/dsh-desk/feeds/{target}/',
            'Invalid embedded updater configuration')


def verify_jobs(jobs):
    required = {'revisions', 'Agent / checks', *('Agent / ' + target for target in TARGETS)}
    require(required.issubset({job['name'] for job in jobs}) and
            all(job['conclusion'] == 'success' for job in jobs), 'Missing or failed build check')


def verify(run_id, version, output):
    require(re.fullmatch('[1-9][0-9]*', run_id) and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version), 'Invalid inputs')
    base = f'repos/{BUILD}/actions'
    run = f'{base}/runs/{run_id}'
    revisions = check_run(read_api(run), run_id)
    verify_jobs(read_api(run + '/jobs')['jobs'])
    artifacts = read_api(run + '/artifacts')['artifacts']
    output.mkdir()
    with tempfile.TemporaryDirectory() as tmp:
        for target in TARGETS:
            artifact, = [a for a in artifacts if a['name'] == f'mino-{target}-unsigned-{run_id}']
            require(not artifact['expired'] and artifact['workflow_run']['id'] == int(run_id), 'Expired or wrong run')
            archive = Path(tmp) / (target + '.zip')
            with archive.open('xb') as handle:
                subprocess.run(['gh', 'api', f"{base}/artifacts/{artifact['id']}/zip"], stdout=handle, check=True)
            require('sha256:' + digest(archive).hexdigest() == artifact['digest'], 'Bad archive digest')
            stage(archive, target, version, revisions, output)
            verify_embedded(output, target, version)
            print('Verified', target, artifact['digest'], revisions, flush=True)


def publish(version, output):
    tag = 'v' + version
    repo = ['--repo', DESTINATION]
    # A collision must stop the run before any upload, including an unfinished draft.
    tags = github('api', '--paginate', f'repos/{DESTINATION}/releases?per_page=100',
                  '--jq', '.[].tag_name').splitlines()
    require(tag not in tags, 'Release or draft already exists')
    refs = read_api(f'repos/{DESTINATION}/git/matching-refs/tags/{tag}')
    require(isinstance(refs, list) and all(ref['ref'] != 'refs/tags/' + tag for ref in refs), 'Tag already exists')
    github('release', 'create', tag, *repo, '--draft', '--title', 'Mino ' + version,
           '--notes', 'Mino ' + version + ' 桌面安装包')
    expected = {f.name: 'sha256:' + digest(f).hexdigest() for f in output.iterdir()}
    github('release', 'upload', tag, *repo, *map(str, output.iterdir()))
    assets = json.loads(github('release', 'view', tag, *repo, '--json', 'assets,isDraft'))
    require(assets['isDraft'] and {a['name']: a['digest'] for a in assets['assets']} == expected,
            'Uploaded assets differ, keep draft for investigation')
    github('release', 'edit', tag, *repo, '--draft=false')


if __name__ == '__main__':
    _, run_id, version, mode = sys.argv
    require(mode in ('true', 'false'), 'Invalid publish flag')
    output = Path('rel')
    verify(run_id, version, output)
    if mode == 'true':
        publish(version, output)
