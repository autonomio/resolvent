"""Protocol 1.5 contributions take every path a 1.4 contribution takes: admission, editions and their copies, and the
canonical claim, which keeps the estimate and the comparison as sent."""
from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_claim_envelope import SCHEMA
from test_editions import admit, claim, delta, first, following
from test_envelope_admission import records
from test_model import ROOT, contribution, decisions, state_for
from test_multipart_admission import invoke
from test_protocol_1_5 import STATEMENT, assertion, compared, estimate, spanned, stated
from test_synbiotic_rerun import corrected, from_canary

from scripts import compiler, world_control
from scripts.model import Invalid, digest, edition_path, validate_state
from scripts.world_control import plan_admission


class CanonicalClaimSchemaTests(unittest.TestCase):
    def test_the_canonical_claim_schema_mirrors_the_envelope_definitions(self):
        claims = json.loads((ROOT / 'docs/schemas/claims.schema.json').read_bytes())
        for name in ('decimal', 'unstated', 'span', 'number', 'assertion_value', 'effect_estimate', 'assertion',
                     'test_value', 'binary_group', 'continuous_group'):
            with self.subTest(name=name):
                self.assertEqual(claims['$defs'][name], SCHEMA['$defs'][name])



class AdmissionTests(unittest.TestCase):
    def test_a_1_5_run_admits_and_its_canonical_claim_carries_the_estimate_and_comparison(self):
        test = {'statistic': 'p', 'comparison': '>', 'value': spanned('0.05')}
        p = stated(test=test)
        s = admit({}, p)
        counts = validate_state(s, ROOT, True)
        self.assertEqual(counts['claims'], 1)
        [canonical] = records(s, 'claims')
        found = canonical['envelope']['assertion']
        self.assertEqual(found['value']['estimate'], estimate())
        self.assertEqual(found['test'], test)
        self.assertEqual(canonical['edition'], {'submission_id': p['id'], 'number': 1})
        closure = s[f"briefs/closed/{p['id'].replace('RUN-', 'BC-')}.yaml"]
        self.assertEqual((closure['schema_version'], closure['edition']), ('1.3', 1))
        self.assertEqual(s[edition_path('edition', p['id'], 1)], p)

    def test_runs_stating_the_same_estimate_share_a_claim_and_a_different_estimate_keeps_its_own(self):
        s = admit(admit({}, stated()), stated(token='2' * 32))
        validate_state(s, ROOT, True)
        [shared] = records(s, 'claims')
        self.assertEqual(shared['envelope']['assertion']['value']['estimate'], estimate())
        self.assertEqual(len(shared['envelope']['provenance']['evidence_ids']), 2)
        other = stated(token='3' * 32)
        other['claims'][0]['envelope']['assertion']['value']['estimate']['measure'] = 'odds_ratio'
        admit(s, other)
        validate_state(s, ROOT, True)
        self.assertEqual(sorted(c['envelope']['assertion']['value']['estimate']['measure'] for c in records(s, 'claims')),
                         ['odds_ratio', 'risk_ratio'])

    def test_a_1_5_edition_adding_an_estimate_to_a_1_4_claim_is_a_new_edition_of_the_same_claim(self):
        p = stated('1.4', value=compared(), test={'comparison': '<', 'value': spanned('0.05')})
        s = admit({}, p)
        before = claim(s, p['id'], 'c1')

        def risen(q):
            q['schema_version'] = '1.5'
            q['claims'][0]['envelope']['assertion'] = assertion(test={'comparison': '>', 'value': spanned('0.05')})
        q = following(p, risen)
        admit(s, q)
        validate_state(s, ROOT, True)
        after = claim(s, p['id'], 'c1')
        self.assertEqual(after['id'], before['id'])
        self.assertEqual(after['state'], 'active')
        self.assertEqual(after['edition'], {'submission_id': p['id'], 'number': 2})
        self.assertEqual(after['envelope']['assertion']['value']['estimate'], estimate())
        self.assertEqual(after['envelope']['assertion']['test']['comparison'], '>')
        self.assertNotIn('estimate', after['history'][0]['envelope']['assertion']['value'])
        closure = s[f"briefs/closed/{p['id'].replace('RUN-', 'BC-')}.yaml"]
        self.assertEqual(closure['edition'], 2)
        self.assertNotIn('releases', closure)
        self.assertEqual(s[edition_path('edition', p['id'], 2)], q)

    def test_a_1_4_edition_may_follow_a_1_5_edition(self):
        p = stated()
        s = admit({}, p)

        def fallen(q):
            q['schema_version'] = '1.4'
            q['claims'][0]['envelope']['assertion'] = assertion(value=compared())
        admit(s, following(p, fallen))
        validate_state(s, ROOT, True)
        self.assertNotIn('estimate', claim(s, p['id'], 'c1')['envelope']['assertion']['value'])
        self.assertEqual(claim(s, p['id'], 'c1')['history'][0]['envelope']['assertion']['value']['estimate'], estimate())

    def test_editions_of_two_runs_move_between_1_4_and_1_5_across_three_editions(self):
        a, b = stated('1.4', value=compared()), stated('1.4', token='2' * 32, value=compared())
        s = admit(admit({}, a), b)
        validate_state(s, ROOT, True)
        [shared] = records(s, 'claims')

        def rise(q):
            q['schema_version'] = '1.5'
            q['claims'][0]['envelope']['assertion'] = assertion()

        def fall(q):
            q['schema_version'] = '1.4'
            q['claims'][0]['envelope']['assertion'] = assertion(value=compared())

        def leave(q):
            q['schema_version'] = '1.5'
            q['claims'][0]['statement'] += ' Revised.'

        a2 = following(a, rise)
        s2 = admit(copy.deepcopy(s), a2)
        validate_state(s2, ROOT, True)
        delta(s, s2)
        kept = s2[f"claims/{shared['id']}.yaml"]
        [moved] = [c for c in records(s2, 'claims') if c['id'] != shared['id']]
        self.assertEqual((kept['state'], moved['state']), ('active', 'active'))
        self.assertNotIn('estimate', kept['envelope']['assertion']['value'])
        self.assertEqual(moved['envelope']['assertion']['value']['estimate'], estimate())
        self.assertEqual((kept['history'][-1]['moved_to'], moved['history'][0]['moved_from']), (moved['id'], shared['id']))

        a3 = following(a2, fall)
        s3 = admit(copy.deepcopy(s2), a3)
        validate_state(s3, ROOT, True)
        delta(s2, s3)
        again = s3[f"claims/{moved['id']}.yaml"]
        self.assertEqual((again['state'], again['edition']), ('active', {'submission_id': a['id'], 'number': 3}))
        self.assertNotIn('estimate', again['envelope']['assertion']['value'])
        self.assertEqual(again['history'][-1]['envelope']['assertion']['value']['estimate'], estimate())

        s4 = admit(copy.deepcopy(s3), following(b, leave))
        validate_state(s4, ROOT, True)
        delta(s3, s4)
        self.assertEqual(s4[f"claims/{shared['id']}.yaml"]['state'], 'withdrawn')
        self.assertEqual(s4[f"claims/{moved['id']}.yaml"]['state'], 'active')

    def test_a_claim_withdrawn_resent_and_replaced_across_1_4_and_1_5_editions(self):
        p = stated()
        kept = copy.deepcopy(p['claims'][0])
        other = dict(copy.deepcopy(kept), id='c2', statement='A second synthetic claim.')
        del other['envelope']
        p['claims'].append(other)
        s = admit({}, p)
        first = claim(s, p['id'], 'c1')['id']
        steps = []

        def step(previous, change):
            nonlocal s
            q = following(previous, change)
            after = admit(copy.deepcopy(s), q)
            validate_state(after, ROOT, True)
            delta(s, after)
            s = after
            steps.append(q)
            return q

        def withdraw(q):
            q['schema_version'] = '1.4'
            q['claims'] = [c for c in q['claims'] if c['id'] != 'c1']

        def resend(q):
            q['schema_version'] = '1.5'
            q['claims'].insert(0, copy.deepcopy(kept))

        def restate(q):
            q['schema_version'] = '1.4'
            q['claims'][0]['envelope']['assertion'] = assertion(value=compared())
            q['claims'][0]['statement'] = STATEMENT + ' Restated.'

        def add_estimate(q):
            q['schema_version'] = '1.5'
            q['claims'][0]['envelope']['assertion'] = assertion(test={'comparison': '≥', 'value': spanned('0.05')})

        q2 = step(p, withdraw)
        self.assertEqual(s[f'claims/{first}.yaml']['state'], 'withdrawn')
        q3 = step(q2, resend)
        [resent] = [c for c in records(s, 'claims') if c['state'] == 'active' and c['statement'] == STATEMENT]
        self.assertNotEqual(resent['id'], first)
        self.assertEqual(s[f'claims/{first}.yaml']['state'], 'withdrawn')
        self.assertEqual(resent['envelope']['assertion']['value']['estimate'], estimate())
        q4 = step(q3, restate)
        old = s[f"claims/{resent['id']}.yaml"]
        self.assertEqual(old['state'], 'withdrawn')
        replacement = s[f"claims/{old['replaced_by']}.yaml"]
        self.assertEqual(replacement['replaces'], [resent['id']])
        self.assertNotIn('estimate', replacement['envelope']['assertion']['value'])
        step(q4, add_estimate)
        again = s[f"claims/{replacement['id']}.yaml"]
        self.assertEqual((again['state'], again['edition']['number']), ('active', 5))
        self.assertEqual(again['envelope']['assertion']['value']['estimate'], estimate())
        self.assertEqual(again['envelope']['assertion']['test']['comparison'], '≥')
        self.assertEqual(claim(s, p['id'], 'c2')['state'], 'active')

    def test_a_question_omitted_across_1_4_and_1_5_editions_returns_as_it_was(self):
        for status in ('open', 'resolved', 'retired'):
            with self.subTest(status):
                p = first()
                p['questions'] = [dict(id='q1', question='Was a value reported?', claim_ids=['c1'])]
                s = admit({}, p)
                [question] = records(s, 'questions')
                question.update(state=status, space={'kind': 'categorical', 'values': ['yes', 'no']}, focus=True)
                previous = p
                for change in (lambda r: (r['questions'].clear(), r.update(schema_version='1.5')),
                               lambda r: r.update(schema_version='1.4'),
                               lambda r: r.update(questions=p['questions'], schema_version='1.5')):
                    previous = following(previous, change)
                    after = admit(copy.deepcopy(s), previous)
                    validate_state(after, ROOT, True)
                    delta(s, after)
                    s = after
                self.assertEqual(records(s, 'questions'), [question])

    def test_a_1_5_edition_of_a_run_admitted_before_1_4_is_refused_by_name(self):
        p = contribution()
        s = admit({}, p)
        q = copy.deepcopy(p)
        q['schema_version'] = '1.5'
        q['edition'] = {'number': 2, 'replaces_sha256': digest(p)}
        s.update(state_for(q))
        with self.assertRaisesRegex(Invalid, 'autonomio/resolvent#100'):
            plan_admission(s, q['id'], decisions(q), ROOT)


class EditionCopyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.empty = self.directory / 'empty'
        shutil.copytree(ROOT / 'docs', self.empty / 'docs')
        (self.empty / 'resolvent.yaml').write_text('verified_contributions: true\n', encoding='utf-8')
        (self.empty / 'input-artefacts').mkdir()

    def case(self, name: str, base: Path) -> Path:
        root = self.directory / name
        shutil.copytree(base, root)
        return root

    def admit(self, root: Path, p: dict) -> list[str]:
        given = self.directory / f"{root.name}.json"
        given.write_text(json.dumps(decisions(p)), encoding='utf-8')
        (root / f"input-artefacts/{p['id']}.json").write_bytes((json.dumps(p, indent=3) + '\n').encode('utf-8'))
        with mock.patch('scripts.world_control.now', return_value='2026-01-01T00:00:00Z'):
            code, out, error = invoke(world_control.main, f"input-artefacts/{p['id']}.json", '--root', root,
                                      '--decisions', str(given), '--apply')
        self.assertEqual(code, 0, error)
        return json.loads(out)['files']

    def compiles(self, root: Path, base: Path) -> tuple[int, str]:
        code, _, error = invoke(compiler.main, '--root', root, '--policy-root', ROOT, '--require-closure',
                                '--base', base)
        return code, error

    def test_a_1_5_edition_after_a_1_4_edition_keeps_both_copies_and_passes_the_delta_gate(self):
        p = stated('1.4', value=compared())
        p['edition'] = {'number': 1, 'replaces_sha256': None}
        first = self.case('first', self.empty)
        self.assertIn(edition_path('edition', p['id'], 1), self.admit(first, p))
        self.assertEqual(self.compiles(first, self.empty), (0, ''))
        sent = (first / f"input-artefacts/{p['id']}.json").read_bytes()
        self.assertEqual((first / edition_path('edition', p['id'], 1)).read_bytes(), sent)

        q = following(p, lambda q: q.update(schema_version='1.5', claims=stated()['claims']))
        second = self.case('second', first)
        self.assertIn(edition_path('edition', p['id'], 2), self.admit(second, q))
        self.assertEqual((second / edition_path('edition', p['id'], 2)).read_bytes(),
                         (second / f"input-artefacts/{p['id']}.json").read_bytes())
        self.assertEqual((second / edition_path('edition', p['id'], 1)).read_bytes(), sent)
        self.assertEqual(self.compiles(second, first), (0, ''))

    def test_canarys_output_admits_verified_as_a_1_5_first_edition_and_a_1_5_correction(self):
        p = from_canary()
        p['schema_version'] = '1.5'
        run, sent = p['id'], f"input-artefacts/{p['id']}.json"
        first = self.case('canary-first', self.empty)
        (first / sent).write_bytes((json.dumps(p, indent=3) + '\n').encode('utf-8'))
        self.assertIn(edition_path('edition', run, 1), self.verified(first, run))
        self.assertEqual(self.compiles(first, self.empty), (0, ''))
        q = corrected(p)
        second = self.case('canary-second', first)
        (second / sent).write_bytes((json.dumps(q, indent=3) + '\n').encode('utf-8'))
        self.assertIn(edition_path('edition', run, 2), self.verified(second, run))
        self.assertEqual((second / edition_path('edition', run, 2)).read_bytes(), (second / sent).read_bytes())
        self.assertEqual(self.compiles(second, first), (0, ''))

    def verified(self, root: Path, run: str) -> list[str]:
        with mock.patch('scripts.world_control.now', return_value='2026-01-01T00:00:00Z'):
            code, out, error = invoke(world_control.main, f'input-artefacts/{run}.json', '--root', root, '--verified',
                                      '--apply')
        self.assertEqual(code, 0, error)
        return json.loads(out)['files']


if __name__ == '__main__':
    unittest.main()
