"""Exercise bounded verified admission at the real contribution size boundary."""
import base64
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts import compiler, world_control
from scripts.build_knowledge import build, json_bytes
from scripts.model import MAX_FILE_BYTES, Invalid, digest, load_state
from scripts.query_knowledge import Knowledge
from test_model import ROOT
from test_verified_admission import bundle, receipt


def json_payload(value):
    return json.dumps(value, separators=(',', ':'), ensure_ascii=False).encode('utf-8')


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def write_multipart(path, raw, chunk_size=6 * 1024 * 1024):
    chunks = [raw[offset:offset + chunk_size] for offset in range(0, len(raw), chunk_size)]
    parts = [path.with_suffix(f'.part-{i:02d}') for i in range(1, len(chunks) + 1)]
    for part, chunk in zip(parts, chunks):
        part.write_bytes(base64.b64encode(chunk))
    path.write_bytes(json_payload({'multipart_version': 1, 'sha256': sha256(raw),
                                   'parts': [sha256(chunk) for chunk in chunks]}))
    return parts


def invoke(main, *args):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch('sys.argv', ['command', *map(str, args)]), redirect_stdout(out), redirect_stderr(err):
        code = main()
    return code, out.getvalue(), err.getvalue()


class MultipartAdmissionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.base = self.directory / 'base'
        shutil.copytree(ROOT / 'docs', self.base / 'docs')
        self.setting(self.base, True)
        self.case = self.make_case('candidate')
        self.source = bundle()
        self.source['method_metadata']['synthetic_padding'] = ''
        self.source['method_metadata']['synthetic_padding'] = 'x' * (MAX_FILE_BYTES - len(json_payload(self.source)))
        self.control = json_payload(self.source)
        self.source['method_metadata']['synthetic_padding'] += 'x'
        self.oversized = json_payload(self.source)
        self.relative = f"input-artefacts/{self.source['id']}.json"
        self.path = self.case / self.relative

    def setting(self, root, value):
        (root / 'resolvent.yaml').write_text(f'verified_contributions: {str(value).lower()}\n', encoding='utf-8')

    def make_case(self, name):
        root = self.directory / name
        shutil.copytree(self.base, root)
        (root / 'input-artefacts').mkdir()
        return root

    def writer(self, root, *args):
        return invoke(world_control.main, self.relative, '--root', root, *args)

    def compiler(self, root, base=None):
        args = ['--base', base] if base else []
        return invoke(compiler.main, '--root', root, '--policy-root', ROOT, '--require-closure', *args)

    def assert_succeeded(self, result):
        code, _, error = result
        self.assertEqual(code, 0, error)

    def assert_rejected(self, result, reason):
        code, _, error = result
        self.assertEqual(code, 1, result)
        self.assertIn(reason, error)

    def test_ten_mib_plus_one_admits_as_one_exact_delta(self):
        self.assertEqual(len(self.control), MAX_FILE_BYTES)
        self.assertEqual(len(self.oversized), MAX_FILE_BYTES + 1)
        single = self.make_case('control')
        (single / self.relative).write_bytes(self.control)
        self.path.write_bytes(self.oversized)
        self.assert_rejected(self.writer(self.case, '--verified', '--apply'), '10 MiB contribution limit')
        self.assertFalse((self.case / 'briefs').exists())

        parts = write_multipart(self.path, self.oversized, chunk_size=4 * 1024 * 1024)
        self.assertEqual(len(parts), 3)
        originals = {path: path.read_bytes() for path in [self.path, *parts]}
        self.assertTrue(all(len(contents) <= MAX_FILE_BYTES for contents in originals.values()))
        code, out, error = self.writer(self.case, '--verified')
        self.assertEqual((code, json.loads(out)['mode']), (0, 'dry_run'), error)
        self.assertFalse((self.case / 'briefs').exists())
        with mock.patch('scripts.world_control.now', return_value='2026-01-01T00:00:00Z'):
            for root in (single, self.case):
                self.assert_succeeded(self.writer(root, '--verified', '--apply'))
                self.assert_succeeded(self.compiler(root, self.base))
        self.assertEqual({path: path.read_bytes() for path in originals}, originals)
        self.assertEqual(b''.join(base64.b64decode(path.read_bytes()) for path in parts), self.oversized)

        multipart, one_file = load_state(self.case), load_state(single)
        self.assertEqual(multipart.pop(self.relative), self.source)
        self.assertEqual(one_file.pop(self.relative), json.loads(self.control))
        closure = receipt(multipart, self.source)
        self.assertEqual(closure['submission_sha256'], digest(self.source))
        # The extra padding byte changes the closure's input digest only.
        closure['submission_sha256'] = receipt(one_file, self.source)['submission_sha256']
        self.assertEqual(multipart, one_file)
        self.assertEqual(len(list((self.case / 'briefs/closed').iterdir())), 1)
        code, out, error = self.writer(self.case, '--verified', '--apply')
        self.assertEqual(code, 0, error)
        self.assertTrue(json.loads(out)['already_processed'])

        def git(*args):
            subprocess.run(['git', '-C', str(self.case), *args], check=True, capture_output=True)

        git('init', '-q')
        git('-c', 'core.autocrlf=true', 'add', '.')
        git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'Fixture')
        package = self.directory / 'package'
        build(self.case, 'HEAD', package)
        manifest_path = package / 'manifest.json'
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes)
        knowledge = Knowledge(package, sha256(manifest_bytes))
        self.assertEqual((manifest['artifact_format_version'], manifest['schema_version']), ('1.2', '1.2'))
        self.assertEqual(knowledge.knowledge['format_version'], '1.2')
        embedded = {path.relative_to(self.case).as_posix(): data.decode('utf-8')
                    for path, data in originals.items()}
        self.assertEqual(knowledge.knowledge['multipart_files'], embedded)
        self.assertEqual(knowledge.state[self.relative], self.source)
        for path, contents in originals.items():
            self.assertEqual(knowledge.input_hashes[path.relative_to(self.case).as_posix()], sha256(contents))
        options = dict(reference_pointer='/id', repository='autonomio/resolvent', source_repo=self.case, complete=True)
        exported = knowledge.research_state(self.source['id'], **options)
        self.assertEqual(exported['selection']['matched_submission_ids'], [self.source['id']])
        knowledge.input_hashes[parts[0].relative_to(self.case).as_posix()] = '0' * 64
        with self.assertRaisesRegex(Invalid, 'differs from the pinned input-file hash'):
            knowledge.research_state(self.source['id'], **options)

        def write_package(files, input_files, version='1.2'):
            changed = json_bytes({**knowledge.knowledge, 'multipart_files': files})
            (package / 'knowledge.json').write_bytes(changed)
            manifest_path.write_bytes(json_bytes({
                **manifest,
                'artifact_format_version': version,
                'schema_version': version,
                'input_files': input_files,
                'input_tree_sha256': digest(input_files),
                'artifacts': {'knowledge.json': {'sha256': sha256(changed), 'bytes': len(changed)}},
            }))

        input_files = manifest['input_files']
        write_package(embedded, input_files, version='1.0')
        with self.assertRaisesRegex(Invalid, 'format disagrees with its projection'):
            Knowledge(package)

        write_package(embedded, input_files, version='1.1')
        with self.assertRaisesRegex(Invalid, 'Rebuild format 1.1 packages'):
            Knowledge(package)

        last = parts[-1].relative_to(self.case).as_posix()
        shortened_files, shortened_hashes = dict(embedded), dict(input_files)
        del shortened_files[last], shortened_hashes[last]
        write_package(embedded, shortened_hashes)
        with self.assertRaisesRegex(Invalid, 'Multipart files disagree with the input-tree manifest'):
            Knowledge(package)

        run_manifest = json.loads(embedded[self.relative])
        run_manifest['parts'].pop()
        run_manifest['sha256'] = sha256(b''.join(
            base64.b64decode(embedded[part.relative_to(self.case).as_posix()]) for part in parts[:-1]
        ))
        shortened_files[self.relative] = json_payload(run_manifest).decode('utf-8')
        write_package(shortened_files, shortened_hashes)
        with self.assertRaisesRegex(Invalid, 'multipart file differs from the recorded input-file hash'):
            Knowledge(package)

        shortened_hashes[self.relative] = sha256(shortened_files[self.relative].encode('utf-8'))
        write_package(shortened_files, shortened_hashes)
        with self.assertRaisesRegex(Invalid, 'multipart payload must exceed 10 MiB'):
            Knowledge(package)

        # A self-consistent two-part payload still must match the admitted projection.
        other_raw = self.oversized.replace(b'x' * 32, b'y' * 32, 1)
        other_parts = write_multipart(self.path, other_raw)
        self.assertEqual(len(other_parts), 2)
        other_files = {path.relative_to(self.case).as_posix(): path.read_bytes().decode('utf-8')
                       for path in [self.path, *other_parts]}
        other_hashes = {**shortened_hashes, **{path: sha256(value.encode('utf-8'))
                                              for path, value in other_files.items()}}
        write_package(other_files, other_hashes)
        with self.assertRaisesRegex(Invalid, 'multipart payload differs from the projected submission'):
            Knowledge(package)

    def test_ninety_nine_parts_admit_as_one_exact_delta_and_a_hundredth_is_rejected(self):
        self.source['method_metadata']['synthetic_padding'] += 'x' * (2 * MAX_FILE_BYTES)
        raw = json_payload(self.source)
        self.assertEqual(len(raw), 3 * MAX_FILE_BYTES + 1)
        parts = write_multipart(self.path, raw, chunk_size=(len(raw) + 98) // 99)
        self.assertEqual(len(parts), 99)
        self.assertEqual(parts[-1], self.path.with_suffix('.part-99'))

        valid_manifest = self.path.read_bytes()
        manifest = json.loads(valid_manifest)
        manifest['parts'].append(sha256(b' '))
        manifest['sha256'] = sha256(raw + b' ')
        self.path.write_bytes(json_payload(manifest))
        self.assert_rejected(self.writer(self.case, '--verified', '--apply'), 'needs 2 to 99 parts')
        self.assert_rejected(self.compiler(self.case, self.base), 'needs 2 to 99 parts')

        extra = self.path.with_suffix('.part-100')
        extra.write_bytes(base64.b64encode(b' '))
        self.assert_rejected(self.writer(self.case, '--verified', '--apply'), 'Unsupported data file')
        self.assert_rejected(self.compiler(self.case, self.base), 'Unsupported data file')
        self.assertFalse((self.case / 'briefs').exists())
        extra.unlink()
        self.path.write_bytes(valid_manifest)

        self.assert_succeeded(self.writer(self.case, '--verified', '--apply'))
        self.assert_succeeded(self.compiler(self.case, self.base))
        state = load_state(self.case)
        closure = receipt(state, self.source)
        self.assertEqual(closure['submission_sha256'], digest(self.source))
        self.assertEqual([(d['candidate_id'], d['disposition']) for d in closure['claim_dispositions']],
                         [('c1', 'created'), ('c2', 'created')])
        self.assertEqual(len(list((self.case / 'briefs/closed').iterdir())), 1)

    def test_parts_and_manifest_must_match_before_admission(self):
        parts = write_multipart(self.path, self.oversized)
        manifest = self.path.read_bytes()
        first = parts[0].read_bytes()
        for failure, reason in (
            ('missing', 'missing or unexpected multipart files'),
            ('orphaned', 'parts without a run manifest'),
            ('extra', 'missing or unexpected multipart files'),
            ('reordered', 'multipart checksum mismatch'),
            ('altered', 'multipart checksum mismatch'),
            ('oversized', '10 MiB contribution limit'),
            ('whole_digest', 'multipart payload checksum mismatch'),
        ):
            with self.subTest(failure=failure):
                extra = self.path.with_suffix('.part-03')
                try:
                    if failure == 'missing':
                        parts[0].unlink()
                    elif failure == 'orphaned':
                        self.path.unlink()
                    elif failure == 'extra':
                        extra.write_bytes(b'YQ==')
                    elif failure == 'altered':
                        parts[0].write_bytes(b'A' + first[1:])
                    elif failure == 'oversized':
                        with parts[0].open('r+b') as handle:
                            handle.truncate(MAX_FILE_BYTES + 1)
                    else:
                        changed = json.loads(manifest)
                        if failure == 'reordered':
                            changed['parts'].reverse()
                        else:
                            changed['sha256'] = '0' * 64
                        self.path.write_bytes(json_payload(changed))
                    self.assert_rejected(self.writer(self.case, '--verified', '--apply'), reason)
                    self.assert_rejected(self.compiler(self.case, self.base), reason)
                    self.assertFalse((self.case / 'briefs').exists())
                finally:
                    self.path.write_bytes(manifest)
                    parts[0].write_bytes(first)
                    extra.unlink(missing_ok=True)

    def test_base_opt_in_exact_delta_and_immutable_provenance(self):
        write_multipart(self.path, self.oversized)
        decisions = self.directory / 'decisions.json'
        decisions.write_bytes(b'{}')
        self.assert_rejected(self.writer(self.case, '--decisions', decisions, '--apply'), 'require mechanical admission')
        self.assert_succeeded(self.writer(self.case, '--verified', '--apply'))
        accepted = self.directory / 'accepted'
        shutil.copytree(self.case, accepted)

        for root in (self.base, self.case):
            self.setting(root, False)
        self.assert_rejected(self.compiler(self.case, self.base), 'requires verified_contributions: true on the base')
        self.assert_rejected(self.writer(self.case, '--verified'), 'Mechanical admission is off')
        for root in (self.base, self.case):
            self.setting(root, True)

        changed = load_state(self.case)
        closure_path, = (self.case / 'briefs/closed').iterdir()
        closure = receipt(changed, self.source)
        closure['claim_dispositions'][0]['reason'] = 'Different decision'
        world_control.apply_changes(self.case, {closure_path.relative_to(self.case).as_posix(): closure})
        self.assert_rejected(self.compiler(self.case, self.base), 'exactly its mechanical admission')
        closure_path.write_bytes((accepted / closure_path.relative_to(self.case)).read_bytes())

        self.source['method_metadata']['claim_metadata']['c2']['final_verdict'] = 'unresolved'
        write_multipart(self.path, json_payload(self.source))
        self.assert_rejected(self.compiler(self.case), 'lacks a current supported verdict')
        changed_raw = self.oversized.replace(b'"synthetic_padding":"x', b'"synthetic_padding":"y', 1)
        write_multipart(self.path, changed_raw)
        self.assert_rejected(self.compiler(self.case), 'closure is stale')
        write_multipart(self.path, self.oversized, chunk_size=6 * 1024 * 1024 + 1)
        self.assert_succeeded(self.compiler(self.case))
        self.assert_rejected(self.compiler(self.case, accepted), 'Merged multipart provenance is immutable')
        write_multipart(self.path, self.oversized)
        self.assert_succeeded(self.compiler(self.case, accepted))
