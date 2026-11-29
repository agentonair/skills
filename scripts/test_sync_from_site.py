import contextlib
import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

import sync_from_site as mirror


def doc(name):
    return f'---\nname: {name}\n---\nExample'.encode()


def kit(omit=None, extra=False):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as archive:
        for name, mode in mirror.KIT.items():
            if name == omit:
                continue
            body = doc('agentonair') if name == 'SKILL.md' else b'example'
            info = tarfile.TarInfo(name)
            info.mode, info.size = mode, len(body)
            archive.addfile(info, io.BytesIO(body))
        if extra:
            archive.addfile(tarfile.TarInfo('notes.txt'))
    return buf.getvalue()


def fixture(archive=None):
    entries, bodies = [], {}
    for name, (kind, path) in mirror.PACKAGES.items():
        body = (kit() if archive is None else archive) if kind == 'archive' else doc(name)
        entries.append(dict(name=name, type=kind, url=path, digest='sha256:' + hashlib.sha256(body).hexdigest()))
        bodies[mirror.BASE + path] = body
    bodies[mirror.INDEX] = json.dumps({'skills': entries}).encode()
    return bodies


class SyncTests(unittest.TestCase):
    def test_sync_bytes_and_mode(self):
        tree = mirror.live_tree(fixture().__getitem__)
        self.assertEqual(len(tree), len(mirror.KIT) + 2)
        self.assertIn(b'MIT License', tree['agentonair/LICENSE'][0])
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            root = Path(folder)
            self.assertEqual(mirror.sync(root, tree, True), 1)
            self.assertEqual(list(root.iterdir()), [])
            self.assertEqual(mirror.sync(root, tree, False), 0)
            self.assertEqual(mirror.sync(root, tree, True), 0)
            script = root / 'agentonair/scripts/aoa.py'
            script.chmod(0o644)
            self.assertEqual(mirror.sync(root, tree, True), 1)
            self.assertEqual(mirror.sync(root, tree, False), 0)
            self.assertTrue(script.stat().st_mode & 0o100)
            script.write_bytes(b'drift')
            self.assertEqual(mirror.sync(root, tree, True), 1)
            self.assertEqual(script.read_bytes(), b'drift')

    def test_unexpected_local_file_preserved(self):
        tree = mirror.live_tree(fixture().__getitem__)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'operator-notes').write_text('keep')
            with self.assertRaisesRegex(ValueError, 'unexpected local'):
                mirror.sync(root, tree, False)
            self.assertEqual(list(root.iterdir()), [root / 'operator-notes'])

    def test_digests_required_for_both_formats(self):
        for _, path in mirror.PACKAGES.values():
            with self.subTest(path=path):
                bodies = fixture()
                bodies[mirror.BASE + path] += b'changed'
                with self.assertRaisesRegex(ValueError, 'digest mismatch'):
                    mirror.live_tree(bodies.__getitem__)

    def test_missing_expected_member(self):
        with self.assertRaisesRegex(ValueError, 'incomplete creator kit'):
            mirror.live_tree(fixture(kit(omit='scripts/aoa.py')).__getitem__)

    def test_unreviewed_member(self):
        with self.assertRaisesRegex(ValueError, 'unreviewed'):
            mirror.live_tree(fixture(kit(extra=True)).__getitem__)

    def test_size_limit(self):
        with self.assertRaisesRegex(ValueError, 'size limit'):
            mirror.bounded(io.BytesIO(b'x' * (mirror.LIMIT + 1)))

    def test_notice_must_match_reviewed_text(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'notice'
            path.write_text('other license')
            with self.assertRaisesRegex(ValueError, 'differs from reviewed'):
                mirror.kit_notice(path)
            link = Path(folder) / 'notice-link'
            link.symlink_to(path)
            with self.assertRaises(OSError):
                mirror.kit_notice(link)

    def test_bad_inventory(self):
        bodies = fixture()
        bodies[mirror.INDEX] = b'{"skills": []}'
        with self.assertRaisesRegex(ValueError, 'inventory'):
            mirror.live_tree(bodies.__getitem__)
