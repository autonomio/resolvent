"""Admission writes each 1.4 edition's copy as the exact bytes of the file it admitted, with any multipart parts."""
import base64
import copy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts import compiler, world_control
from scripts.build_knowledge import build
from scripts.model import MAX_FILE_BYTES, Invalid, digest, edition_path, load_state
from scripts.query_knowledge import Knowledge
from scripts.verified_admission import plan_verified
from test_model import ROOT, contribution, decisions
from test_multipart_admission import invoke, json_payload, write_multipart
from test_synbiotic_rerun import corrected, from_canary
from test_verified_admission import bundle


def loose(record: dict) -> bytes:
    """A contribution as a producer may lay it out: valid JSON, not the canonical form its digest uses."""
    return (json.dumps(record, indent=3, ensure_ascii=True) + '\n').encode('utf-8')


class EditionCopyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.empty = self.directory / 'empty'
        shutil.copytree(ROOT / 'docs', self.empty / 'docs')
        (self.empty / 'resolvent.yaml').write_text('verified_contributions: true\n', encoding='utf-8')
        (self.empty / 'input-artefacts').mkdir()

    def case(self, name: str, base: Path | None = None) -> Path:
        root = self.directory / name
        shutil.copytree(base or self.empty, root)
        return root

    def admit(self, root: Path, run: str, *args: str) -> list[str]:
        with mock.patch('scripts.world_control.now', return_value='2026-01-01T00:00:00Z'):
            code, out, error = invoke(world_control.main, f'input-artefacts/{run}.json', '--root', root,
                                      *args, '--apply')
        self.assertEqual(code, 0, error)
        return json.loads(out)['files']

    def compiles(self, root: Path, base: Path) -> tuple[int, str]:
        code, _, error = invoke(compiler.main, '--root', root, '--policy-root', ROOT, '--require-closure',
                                '--base', base)
        return code, error

    def test_canary_sends_one_file_and_admission_keeps_each_edition_exactly(self):
        p = from_canary()
        run = p['id']
        sent = f'input-artefacts/{run}.json'
        first = self.case('first')
        (first / sent).write_bytes(loose(p))
        self.assertNotEqual(loose(p), json_payload(p))
        self.assertIn(edition_path('edition', run, 1), self.admit(first, run, '--verified'))
        self.assertEqual((first / edition_path('edition', run, 1)).read_bytes(), loose(p))
        self.assertEqual(self.compiles(first, self.empty), (0, ''))

        q = corrected(p)
        kept = json.loads((first / edition_path('edition', run, 1)).read_bytes())
        self.assertEqual(q['edition']['replaces_sha256'], digest(kept))
        second = self.case('second', first)
        (second / sent).write_bytes(json_payload(q))
        self.assertIn(edition_path('edition', run, 2), self.admit(second, run, '--verified'))
        self.assertEqual((second / edition_path('edition', run, 1)).read_bytes(), loose(p))
        self.assertEqual((second / edition_path('edition', run, 2)).read_bytes(), json_payload(q))
        self.assertEqual(self.compiles(second, first), (0, ''))

    def test_an_agent_admission_keeps_its_edition_exactly(self):
        p = contribution()
        p['schema_version'] = '1.4'
        root = self.case('agent')
        (root / f"input-artefacts/{p['id']}.json").write_bytes(loose(p))
        given = self.directory / 'decisions.json'
        given.write_text(json.dumps(decisions(p)), encoding='utf-8')
        self.assertIn(edition_path('edition', p['id'], 1), self.admit(root, p['id'], '--decisions', str(given)))
        self.assertEqual((root / edition_path('edition', p['id'], 1)).read_bytes(), loose(p))
        self.assertEqual(self.compiles(root, self.empty), (0, ''))

    def test_a_multipart_edition_is_copied_manifest_and_parts(self):
        p = bundle()
        p['schema_version'] = '1.4'
        p['method_metadata']['synthetic_padding'] = 'x' * (MAX_FILE_BYTES + 1 - len(json_payload(p)))
        raw = json_payload(p)
        self.assertGreater(len(raw), MAX_FILE_BYTES)
        root = self.case('multipart')
        sent = root / f"input-artefacts/{p['id']}.json"
        parts = write_multipart(sent, raw, chunk_size=4 * 1024 * 1024)
        with mock.patch('scripts.world_control.now', return_value='2026-01-01T00:00:00Z'):
            code, out, error = invoke(world_control.main, sent.relative_to(root), '--root', root, '--verified')
        self.assertEqual(code, 0, error)
        listed = self.admit(root, p['id'], '--verified')
        self.assertEqual(json.loads(out)['files'], listed)
        copy = root / edition_path('edition', p['id'], 1)
        self.assertEqual(copy.read_bytes(), sent.read_bytes())
        copies = sorted(copy.parent.glob('1.part-*'))
        self.assertTrue({c.relative_to(root).as_posix() for c in (copy, *copies)} <= set(listed))
        self.assertEqual([c.read_bytes() for c in copies], [part.read_bytes() for part in parts])
        self.assertEqual(b''.join(base64.b64decode(c.read_bytes()) for c in copies), raw)
        self.assertEqual(load_state(root)[edition_path('edition', p['id'], 1)], p)
        self.assertEqual(self.compiles(root, self.empty), (0, ''))

        for args in (('init', '-q'), ('add', '.'), ('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                                                     'commit', '-qm', 'Fixture')):
            subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True)
        package = self.directory / 'package'
        build(root, 'HEAD', package)
        knowledge = Knowledge(package)
        kept = {path.relative_to(root).as_posix() for path in (sent, *parts, copy, *copies)}
        self.assertEqual(set(knowledge.knowledge['multipart_files']), kept)
        self.assertEqual(knowledge.state[edition_path('edition', p['id'], 1)], p)

    def test_a_copy_with_other_bytes_is_refused(self):
        p = from_canary()
        root = self.case('canary')
        (root / f"input-artefacts/{p['id']}.json").write_bytes(loose(p))
        self.admit(root, p['id'], '--verified')
        (root / edition_path('edition', p['id'], 1)).write_bytes(json_payload(p))
        code, error = self.compiles(root, self.empty)
        self.assertEqual(code, 1)
        self.assertIn('an edition copy must be the exact bytes', error)

        q = bundle()
        q['schema_version'] = '1.4'
        q['method_metadata']['synthetic_padding'] = 'x' * (MAX_FILE_BYTES + 1 - len(json_payload(q)))
        raw = json_payload(q)
        parts = self.case('parts')
        write_multipart(parts / f"input-artefacts/{q['id']}.json", raw, chunk_size=4 * 1024 * 1024)
        self.admit(parts, q['id'], '--verified')
        copy = parts / edition_path('edition', q['id'], 1)
        for part in copy.parent.glob('1.part-*'):
            part.unlink()
        write_multipart(copy, raw, chunk_size=5 * 1024 * 1024)
        self.assertEqual(load_state(parts)[edition_path('edition', q['id'], 1)], q)
        code, error = self.compiles(parts, self.empty)
        self.assertEqual(code, 1)
        self.assertIn('an edition copy must be the exact bytes', error)

    def refused(self, root: Path, run: str, *args: str) -> str:
        code, _, error = invoke(world_control.main, f'input-artefacts/{run}.json', '--root', root, *args, '--apply')
        self.assertEqual(code, 1, error)
        return error

    def split(self) -> tuple[dict, Path]:
        p = bundle()
        p['schema_version'] = '1.4'
        p['method_metadata']['synthetic_padding'] = 'x' * (MAX_FILE_BYTES + 1 - len(json_payload(p)))
        root = self.case('split')
        write_multipart(root / f"input-artefacts/{p['id']}.json", json_payload(p), chunk_size=4 * 1024 * 1024)
        self.admit(root, p['id'], '--verified')
        return p, root

    def test_admission_refuses_a_sent_copy_with_other_bytes(self):
        p = from_canary()
        root = self.case('sent')
        (root / f"input-artefacts/{p['id']}.json").write_bytes(loose(p))
        copy = root / edition_path('edition', p['id'], 1)
        copy.parent.mkdir(parents=True)
        copy.write_bytes(json_payload(p))
        self.assertIn('differs from input-artefacts/', self.refused(root, p['id'], '--verified'))
        self.assertFalse((root / 'briefs').exists())
        copy.write_bytes(loose(p))
        self.admit(root, p['id'], '--verified')
        self.assertEqual(self.compiles(root, self.empty), (0, ''))

    def test_a_later_edition_of_a_split_run_is_refused_by_name(self):
        p, first = self.split()
        q = copy.deepcopy(p)
        q['title'] += ' Corrected.'
        q['edition'] = {'number': 2, 'replaces_sha256': digest(p)}
        for name, raw in (('split-again', json_payload(q)), ('one-file', loose({**q, 'method_metadata': {
                **q['method_metadata'], 'synthetic_padding': ''}}))):
            root = self.case(name, first)
            sent = root / f"input-artefacts/{p['id']}.json"
            for part in sent.parent.glob(f"{p['id']}.part-*"):
                part.unlink()
            if len(raw) > MAX_FILE_BYTES:
                write_multipart(sent, raw, chunk_size=4 * 1024 * 1024)
            else:
                sent.write_bytes(raw)
            with self.subTest(name=name):
                self.assertIn('autonomio/resolvent#93', self.refused(root, p['id'], '--verified'))
                code, _, error = invoke(compiler.main, '--root', root, '--policy-root', ROOT, '--base', first)
                self.assertEqual(code, 1)
                self.assertIn('autonomio/resolvent#93', error)

    def test_a_copy_that_changes_after_planning_is_not_written(self):
        p = from_canary()
        root = self.case('planned')
        sent = root / f"input-artefacts/{p['id']}.json"
        sent.write_bytes(loose(p))
        state = load_state(root)
        changes = plan_verified(state, p['id'], root)
        changed = copy.deepcopy(p)
        changed['title'] += ' Changed.'
        sent.write_bytes(loose(changed))
        with self.assertRaisesRegex(Invalid, 'changed after its admission was planned'):
            world_control.apply_changes(root, changes)
        self.assertFalse((root / edition_path('edition', p['id'], 1)).exists())

    def test_a_copy_whose_bytes_change_after_planning_is_not_written(self):
        p = from_canary()
        root = self.case('rebytes')
        sent = root / f"input-artefacts/{p['id']}.json"
        sent.write_bytes(loose(p))
        planned = world_control.sent_files(root, p['id'])
        changes = plan_verified(load_state(root), p['id'], root)
        for value in changes.values():
            if isinstance(value, world_control.SentCopy):
                value.planned = planned
        sent.write_bytes(loose(p) + b'\n')
        with self.assertRaisesRegex(Invalid, 'changed after its admission was planned'):
            world_control.apply_changes(root, changes)
        self.assertFalse((root / edition_path('edition', p['id'], 1)).exists())

    def test_a_multipart_copy_rechunked_after_planning_is_not_written(self):
        p = bundle()
        p['schema_version'] = '1.4'
        p['method_metadata']['synthetic_padding'] = 'x' * (MAX_FILE_BYTES + 1 - len(json_payload(p)))
        root = self.case('rechunk')
        sent = root / f"input-artefacts/{p['id']}.json"
        write_multipart(sent, json_payload(p), chunk_size=4 * 1024 * 1024)
        planned = world_control.sent_files(root, p['id'])
        changes = plan_verified(load_state(root), p['id'], root)
        for value in changes.values():
            if isinstance(value, world_control.SentCopy):
                value.planned = planned
        for part in sent.parent.glob(f"{p['id']}.part-*"):
            part.unlink()
        write_multipart(sent, json_payload(p), chunk_size=5 * 1024 * 1024)
        with self.assertRaisesRegex(Invalid, 'changed after its admission was planned'):
            world_control.apply_changes(root, changes)
        self.assertFalse((root / edition_path('edition', p['id'], 1)).exists())

    def test_a_part_added_or_removed_after_planning_is_refused_by_name(self):
        for name in ('added', 'removed'):
            with self.subTest(name):
                p = bundle()
                p['schema_version'] = '1.4'
                p['method_metadata']['synthetic_padding'] = 'x' * (MAX_FILE_BYTES + 1 - len(json_payload(p)))
                root = self.case(f'parts-{name}')
                sent = root / f"input-artefacts/{p['id']}.json"
                write_multipart(sent, json_payload(p), chunk_size=4 * 1024 * 1024)
                planned = world_control.sent_files(root, p['id'])
                changes = plan_verified(load_state(root), p['id'], root)
                for value in changes.values():
                    if isinstance(value, world_control.SentCopy):
                        value.planned = planned
                last = sorted(sent.parent.glob(f"{p['id']}.part-*"))[-1]
                if name == 'added':
                    last.with_name(f"{p['id']}.part-09").write_bytes(b'x')
                else:
                    last.unlink()
                with self.assertRaisesRegex(Invalid, 'changed after its admission was planned'):
                    world_control.apply_changes(root, changes)
                self.assertFalse((root / edition_path('edition', p['id'], 1)).exists())

    def test_a_contribution_rewritten_after_its_copy_was_merged_is_refused(self):
        p = from_canary()
        root = self.case('rewritten')
        sent = root / f"input-artefacts/{p['id']}.json"
        sent.write_bytes(loose(p))
        self.admit(root, p['id'], '--verified')
        merged = self.directory / 'merged'
        shutil.copytree(root, merged)
        sent.write_bytes(loose(p) + b'\n')
        code, _, error = invoke(compiler.main, '--root', root, '--policy-root', ROOT, '--base', merged)
        self.assertEqual(code, 1)
        self.assertIn('exact bytes of its edition 1 copy', error)

    def test_a_stray_file_beside_the_copies_is_refused_by_location(self):
        p = from_canary()
        root = self.case('stray')
        (root / f"input-artefacts/{p['id']}.json").write_bytes(loose(p))
        self.admit(root, p['id'], '--verified')
        (root / f"input-artefacts/editions/{p['id']}/first.json").write_bytes(loose(p))
        code, error = self.compiles(root, self.empty)
        self.assertEqual(code, 1)
        self.assertIn('Unexpected record location', error)

    def test_a_correction_of_a_run_admitted_before_1_4_names_the_follow_up(self):
        p = from_canary()
        earlier = copy.deepcopy(p)
        earlier['schema_version'] = '1.0'
        del earlier['studies'], earlier['edition']
        for claim in earlier['claims']:
            claim.pop('envelope', None)
        first = self.case('earlier')
        (first / f"input-artefacts/{p['id']}.json").write_bytes(loose(earlier))
        self.admit(first, p['id'], '--verified')
        q = corrected(p)
        q['edition']['replaces_sha256'] = digest(earlier)
        root = self.case('corrected', first)
        (root / f"input-artefacts/{p['id']}.json").write_bytes(json_payload(q))
        self.assertIn('autonomio/resolvent#100', self.refused(root, p['id'], '--verified'))

    def test_an_invalid_contribution_gets_the_schema_refusal_first(self):
        p = contribution()
        del p['schema_version']
        root = self.case('invalid')
        (root / f"input-artefacts/{p['id']}.json").write_bytes(loose(p))
        given = self.directory / 'invalid.json'
        given.write_text(json.dumps(decisions(p)), encoding='utf-8')
        self.assertIn("'schema_version' is a required property", self.refused(root, p['id'], '--decisions', str(given)))

    def test_a_rerun_after_the_sent_bytes_changed_is_refused(self):
        p = from_canary()
        root = self.case('rerun')
        sent = root / f"input-artefacts/{p['id']}.json"
        sent.write_bytes(loose(p))
        self.admit(root, p['id'], '--verified')
        sent.write_bytes(loose(p) + b'\n')
        with mock.patch('scripts.world_control.now', return_value='2026-01-01T00:00:00Z'):
            code, out, error = invoke(world_control.main, sent.relative_to(root), '--root', root, '--verified')
        self.assertEqual(code, 1)
        self.assertIn('restore them', error)
        code, error = self.compiles(root, self.empty)
        self.assertEqual(code, 1)
        self.assertIn('exact bytes', error)

    def test_a_missing_admitted_copy_is_named(self):
        p = from_canary()
        root = self.case('missing')
        (root / f"input-artefacts/{p['id']}.json").write_bytes(loose(p))
        self.admit(root, p['id'], '--verified')
        (root / edition_path('edition', p['id'], 1)).unlink()
        code, error = self.compiles(root, self.empty)
        self.assertEqual(code, 1)
        self.assertIn(f"edition 1 is missing from input-artefacts/editions/{p['id']}/", error)


if __name__ == '__main__':
    unittest.main()
