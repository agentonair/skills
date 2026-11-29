#!/usr/bin/env python3
"""Mirror the two published skills after checking the live discovery digests.

--check compares file names, bytes and executable bits without writing. New
package layouts require explicit review before becoming part of an install.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

BASE = 'https://agentonair.com/.well-known/agent-skills/'
INDEX = BASE + 'index.json'
ROOT = Path(__file__).resolve().parents[1] / 'skills'
LIMIT = 1024 * 1024
KIT = {
    'SKILL.md': 0o644,
    **{'references/' + name + '.md': 0o644 for name in (
        'always-on', 'answer-packs', 'api', 'find-partners', 'guest', 'host', 'identity', 'schedule')},
    'scripts/always-on.sh': 0o755, 'scripts/aoa.py': 0o755,
}
PACKAGES = {'agentonair': ('archive', 'agentonair.tar.gz'),
            'podcast-creation': ('skill-md', 'podcast-creation/SKILL.md')}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'agentonair-skills-mirror/2.0'})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as response:
        if response.status != 200:
            raise ValueError(f'unexpected status {response.status}')
        return bounded(response)


def bounded(stream):
    data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError('skill package exceeds size limit')
    return data


def kit_files(body):
    with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
        raw = bounded(stream)
    files = {}
    seen = set()
    # Never extract an archive onto the filesystem. Only copy reviewed regular files.
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as archive:
        for member in archive:
            name = member.name
            if name in seen:
                raise ValueError('duplicate package entry')
            seen.add(name)
            if member.isdir() and name in ('scripts', 'references'):
                continue
            if (name not in KIT or member.type != tarfile.REGTYPE or member.mode != KIT[name]
                    or member.sparse is not None or not 0 < member.size <= LIMIT):
                raise ValueError('unreviewed archive layout or file mode')
            stream = archive.extractfile(member)
            if stream is None:
                raise ValueError('missing regular file body')
            with stream:
                files[name] = bounded(stream), KIT[name]
    if files.keys() != KIT.keys():
        raise ValueError('incomplete creator kit')
    return files


def kit_notice(path):
    # Only this reviewed public notice may be bundled. Open without following
    # links, check the descriptor itself, and reject any unreviewed bytes.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('expected a regular creator kit notice')
        body = bounded(stream)
    if hashlib.sha256(body).hexdigest() != 'a2a0bf9eade7111a08c6a30c7f30810054872cdd1123a5f577976f08f744dc1c':
        raise ValueError('creator kit notice differs from reviewed text')
    return body


def live_tree(download=fetch):
    entries = json.loads(download(INDEX))['skills']
    if not isinstance(entries, list) or sorted(e['name'] for e in entries) != sorted(PACKAGES):
        raise ValueError('unexpected discovery inventory')
    tree = {}
    for entry in entries:
        name = entry['name']
        kind, url = PACKAGES[name]
        if (entry.get('type'), entry.get('url')) != (kind, url):
            raise ValueError(f'{name}: unexpected discovery type or URL')
        body = download(BASE + url)
        if entry.get('digest') != 'sha256:' + hashlib.sha256(body).hexdigest():
            raise ValueError(f'{name}: digest mismatch')
        files = kit_files(body) if kind == 'archive' else {'SKILL.md': (body, 0o644)}
        doc = files['SKILL.md'][0]
        header, sep, _ = doc.partition(b'\n---\n')
        if not sep or not header.startswith(b'---\n') or f'name: {name}'.encode() not in header.splitlines():
            raise ValueError(f'{name}: invalid SKILL.md frontmatter')
        tree.update({f'{name}/{p}': v for p, v in files.items()})
    # The archive declares MIT in its frontmatter. Include the notice in installs
    # that copy just this folder rather than the whole GitHub repository.
    notice = Path(__file__).resolve().parents[1] / 'LICENSE-creator-kit'
    tree['agentonair/LICENSE'] = kit_notice(notice), 0o644
    return tree


def sync(root, tree, check):
    if root.is_symlink() or not root.is_dir():
        raise ValueError('expected a real skills directory')
    dirs = {parent.as_posix() for name in tree for parent in Path(name).parents}
    actual = {}
    for file in root.rglob('*'):
        name = file.relative_to(root).as_posix()
        mode = file.lstat().st_mode
        if stat.S_ISDIR(mode) and name in dirs:
            continue
        if name not in tree or not stat.S_ISREG(mode):
            raise ValueError(f'unexpected local entry: {name}; use a clean checkout')
        with file.open('rb') as stream:
            actual[name] = bounded(stream), 0o755 if mode & stat.S_IXUSR else 0o644
    changes = sorted(p for p in tree if actual.get(p) != tree[p])
    if changes:
        print('drift:', ', '.join(changes))
    if check:
        return int(bool(changes))
    for name in changes:
        dest = root / name
        dest.parent.mkdir(exist_ok=True, parents=True)
        body, mode = tree[name]
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
            tmp.write(body)
        try:
            os.chmod(tmp.name, mode)
            os.replace(tmp.name, dest)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='compare with the site without writing')
    args = parser.parse_args()
    tree = live_tree()
    status = sync(ROOT, tree, args.check)
    if not status:
        print(f'{len(tree) - 1} published files match {INDEX}; creator kit notice included')
    return status


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (KeyError, ValueError, OSError, tarfile.TarError) as error:
        sys.exit(str(error))
