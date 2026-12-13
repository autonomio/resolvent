"""Admission writes each 1.4 edition's copy as the exact bytes of the file it admitted."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from scripts import compiler, world_control
from scripts.model import digest, edition_path
from test_model import ROOT, contribution, decisions
from test_multipart_admission import invoke, json_payload
from test_synbiotic_rerun import corrected, from_canary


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

    def test_a_copy_with_other_bytes_is_refused(self):
        p = from_canary()
        root = self.case('canary')
        (root / f"input-artefacts/{p['id']}.json").write_bytes(loose(p))
        self.admit(root, p['id'], '--verified')
        (root / edition_path('edition', p['id'], 1)).write_bytes(json_payload(p))
        code, error = self.compiles(root, self.empty)
        self.assertEqual(code, 1)
        self.assertIn('an edition copy must be the exact bytes', error)


if __name__ == '__main__':
    unittest.main()
