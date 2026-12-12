"""Synthetic recent-window fixtures: exact additions in, judgments stay external."""
from __future__ import annotations

import copy
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

from scripts.build_knowledge import compile_revision
from scripts.gap_finder import recent_workset, workset as weekly_workset
from scripts.model import Invalid, digest, load_state, validate_delta, validate_state
from scripts.model_operations import model_digest
from scripts.nightly_brief import check_texts, citation_ids, load_briefs, render, validate_briefs, written
from scripts.query_knowledge import Knowledge
from scripts.recent_additions import WINDOW_FIELDS, recorded_ids, window
from scripts.signal_contract import signal_id
from scripts.world_control import apply_changes, canonical_id, plan_admission, plan_maintenance
from test_change_signals import signal
from test_model import ROOT, contribution, decisions, state_for, write_state
from test_uncertainty_review import existing, handoff

T0, T1 = '2026-01-01T00:00:00Z', '2026-01-02T12:00:00Z'
NIGHT1, COMPLETED = '2026-01-03T06:00:00Z', '2026-01-03T07:00:00Z'
BRIEF = 'nightly-briefs/2026-01-03.md'
TRIAL = {'kind': 'publication', 'title': 'Synthetic trial report', 'uri': 'https://example.invalid/synthetic-trial',
         'excerpt': 'Synthetic compound K lowered fever in the fixture cohort.', 'access': 'inspected'}


def run(token, entries, questions=(), schema='1.0'):
    """One synthetic run: each entry is (statement, uncertainty, source fields) with its own evidence."""
    p = contribution(token=token * 32)
    p['schema_version'] = schema
    source, evidence, claim = (copy.deepcopy(p[group][0]) for group in ('sources', 'evidence', 'claims'))
    p.update(sources=[], evidence=[], claims=[], questions=copy.deepcopy(list(questions)))
    for number, (statement, uncertainty, fields) in enumerate(entries, 1):
        p['sources'].append({**copy.deepcopy(source), 'id': f's{number}', **copy.deepcopy(fields)})
        p['evidence'].append({**copy.deepcopy(evidence), 'id': f'e{number}', 'source_ids': [f's{number}'],
                              'summary': f'Synthetic report {number} in run {token}.'})
        p['claims'].append({**copy.deepcopy(claim), 'id': f'c{number}', 'statement': statement,
                            'uncertainty': uncertainty, 'evidence_ids': [f'e{number}']})
    return p


def ident(p, group, local):
    return canonical_id(p['id'], group, local)


FIRST = run('1', [('Synthetic compound K lowers fever in adults.', 'medium', TRIAL),
                  ('Synthetic lake levels rose during the fixture decade.', 'high', {})],
            [{'id': 'q1', 'question': 'Does synthetic compound K lower fever?', 'claim_ids': ['c1']}])
X, Y = ident(FIRST, 'claims', 'c1'), ident(FIRST, 'claims', 'c2')
REUSE = dict(TRIAL, ancestry={'status': 'derived', 'parent_source_ids': [ident(FIRST, 'sources', 's1')],
                              'notes': ['Synthetic declared reuse of the earlier trial report.']})
# A restates X with a different grade (a real duplicate); B depends on X (a real connection candidate).
SECOND = run('2', [('Synthetic compound K lowers fever in adults.', 'high', REUSE),
                   ('Lower fever from synthetic compound K reduces dehydration risk in adults.', 'high', {})],
             [{'id': 'q1', 'question': 'What follows from synthetic fever reduction?', 'claim_ids': ['c2', X]}], '1.2')
A, B = ident(SECOND, 'claims', 'c1'), ident(SECOND, 'claims', 'c2')
Q1, Q2 = ident(FIRST, 'questions', 'q1'), ident(SECOND, 'questions', 'q1')
TEXTS = {'what_moved': f'### {Q2}\n\n- {A} restates {X}; the pass merged them and settled the grade at high.\n'
                       f'- {B} depends on {X}, so the pass connected them.',
         'course': f'Attention stayed on fever ({Q2}): both additions converge on {X}. One grade moved, upward.'}


def instant(text):
    return datetime.fromisoformat(text.replace('Z', '+00:00'))


def texts(record):
    """Synthetic pass text citing each added claim."""
    return {'what_moved': '\n'.join(f'- Synthetic comparison of {cid} with the model.' for cid in record['claim_ids']),
            'course': f"Synthetic reading of the window: {len(record['claim_ids'])} additions, no change of course."}


def data_only(changes):
    return {path: value for path, value in changes.items() if not path.startswith('nightly-briefs/')}


def gate(root, base):
    """What the World model integrity step runs: compiler.py --require-closure --base."""
    state = load_state(root)
    validate_state(state, ROOT, require_closure=True)
    validate_briefs(state, load_briefs(root))
    validate_delta(root, base, state)


class RecentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / 'world'
        self.repo.mkdir()
        self.git('init', '-q')
        self.git('config', 'core.autocrlf', 'false')
        self.state = {}
        self.first = self.admit(FIRST, T0)
        self.second = self.admit(SECOND, T1)

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], text=True).strip()

    def commit(self, when):
        stamp = f"{int(instant(when).timestamp())} +0000"
        self.git('add', '-A')
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=Synthetic test', '-c',
                        'user.email=test@example.invalid', 'commit', '-qm', 'Synthetic fixture'], check=True,
                       env={**os.environ, 'GIT_AUTHOR_DATE': stamp, 'GIT_COMMITTER_DATE': stamp})
        return self.git('rev-parse', 'HEAD')

    def admit(self, p, when):
        self.state.update(state_for(p))
        self.state.update(plan_admission(self.state, p['id'], decisions(p), ROOT))
        write_state(self.repo, self.state)
        return self.commit(when)

    def pending(self, record):
        return dict(load_state(self.repo), **{'maintenance/' + record['id'] + '.yaml': record})

    def complete(self, record, when, operations=(), **fields):
        state = self.pending(record)
        decision = dict(expected_model_sha256=model_digest(state), model_operations=list(operations),
                        reviewed_claim_ids=record['claim_ids'], nightly_brief=texts(record), **fields)
        changes = plan_maintenance(state, record['id'], decision, ROOT)
        write_state(self.repo, changes)
        self.state.update(data_only(changes))
        return self.commit(when)

    def knowledge(self, revision='HEAD'):
        package = Path(tempfile.mkdtemp(dir=self.temp.name))
        for name, contents in compile_revision(self.repo, revision).items():
            (package / name).write_bytes(contents)
        return Knowledge(package), package

    def prepared(self):
        record = recent_workset(self.repo, now=instant(NIGHT1))
        query, _ = self.knowledge(record['base_commit'])
        return record, query, query.recent(self.repo, at=record['created_at'])

    def snapshot(self):
        """The base branch as plain files, as CI's trusted policy checkout holds it."""
        base = Path(tempfile.mkdtemp(dir=self.temp.name)) / 'base'
        shutil.copytree(self.repo, base, ignore=shutil.ignore_patterns('.git'))
        return base

    def propose(self, changes):
        """A proposed change in the working tree, on top of committed main."""
        self.git('checkout', '-q', '--', '.')
        self.git('clean', '-fdq')
        write_state(self.repo, changes)

    @staticmethod
    def operations(response):
        added = {entry['id']: entry for entry in response['added']}
        duplicate = next(target for target in added[A]['compare_with'] if target['id'] == X)
        merge = {'id': 'merge1', 'kind': 'comparison', 'subject_ids': [A, X], 'outcome': 'equivalent',
                 'basis_ids': added[A]['evidence_ids'] + duplicate['evidence_ids'], 'supersedes': None,
                 'reason': 'Synthetic: the same proposition, class and temporal scope.'}
        grade = {'id': 'grade1', 'kind': 'reassessment', 'subject_ids': [X], 'basis_ids': added[A]['evidence_ids'],
                 'uncertainty': added[A]['uncertainty'], 'predecessors': {X: duplicate['current_assessment']},
                 'reason': 'Synthetic: settle the grades the merge joined.'}
        connector = {'id': 'R-' + 'c' * 32, 'from': B, 'to': X, 'type': 'dependency', 'spec': 'structural:moderate:inward',
                     'reason': 'Synthetic: the consequence depends on the effect.', 'uncertainty': 'high',
                     'evidence_ids': added[B]['evidence_ids'], 'state': 'active'}
        link = {'id': 'link1', 'kind': 'linkage', 'subject_ids': [B, X], 'basis_ids': added[B]['evidence_ids'],
                'record': connector, 'previous_sha256': None, 'reason': 'Synthetic justified connection.'}
        return merge, grade, link

    def test_the_window_scanner_counts_study_records(self):
        study = 'T-' + '4' * 32
        (self.repo / 'studies').mkdir(exist_ok=True)
        (self.repo / 'studies' / f'{study}.yaml').write_text(f'id: {study}\n')
        self.assertIn(study, recorded_ids(self.repo, self.commit(NIGHT1)))

    def test_workset_contains_exactly_the_added_claims(self):
        record = recent_workset(self.repo, now=instant(NIGHT1))
        self.assertEqual(record['claim_ids'], sorted([A, B]))
        self.assertEqual(record['schema_version'], '1.3')
        self.assertEqual((record['base_commit'], record['created_at']), (self.second, NIGHT1))
        self.assertEqual(record['window'], {'start': 'hours', 'previous_workset_id': None, 'from_revision': self.first,
                                            'from_committed_at': T0, 'to_committed_at': T1, 'hours': 24,
                                            'new_source_ids': sorted(ident(SECOND, 'sources', s) for s in ('s1', 's2')),
                                            'question_ids': [Q2]})
        weekly = weekly_workset(self.repo)['claim_ids']
        self.assertTrue({X, Y} <= set(weekly))  # Never-reviewed and rotating claims stay weekly-only.
        self.assertFalse({X, Y} & set(record['claim_ids']))
        state = self.pending(record)
        validate_state(state, ROOT)
        with self.assertRaisesRegex(Invalid, 'Awaiting maintenance'):
            validate_state(state, ROOT, require_closure=True)

    def test_call_alone_supplies_a_duplicate_merge_a_connection_and_the_brief(self):
        record, query, response = self.prepared()
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertEqual({key: response['window'][key] for key in WINDOW_FIELDS}, record['window'])
        self.assertEqual(response['window']['to_revision'], record['base_commit'])
        self.assertEqual(response['decisions'], {'expected_model_sha256': query.model_sha256,
                                                 'reviewed_claim_ids': record['claim_ids'],
                                                 'nightly_brief': {'what_moved': '', 'course': ''}})
        self.assertIsNone(response['previous_brief'])
        sources = sorted([ident(FIRST, 'sources', 's1'), ident(FIRST, 'sources', 's2'),
                          ident(SECOND, 'sources', 's1'), ident(SECOND, 'sources', 's2')])
        self.assertEqual(response['shape'], {
            'claims': 4, 'claims_per_question': {Q1: 1, Q2: 2}, 'claims_without_question': 2,
            'grade_spread': {'low': 0, 'medium': 1, 'high': 3}, 'disputed_groups': 0,
            'source_concentration': {'cited_sources': 4, 'largest': [{'source_id': s, 'claims': 1} for s in sources],
                                     'claims_citing_largest': 4, 'sources_by_claim_count': [{'claims': 1, 'sources': 4}]}})
        added = {entry['id']: entry for entry in response['added']}
        self.assertEqual(sorted(added), record['claim_ids'])
        duplicate = next(target for target in added[A]['compare_with'] if target['id'] == X)
        self.assertTrue({'statement', 'class', 'temporal_scope', 'uncertainty', 'evidence_ids', 'source_ids',
                         'reasons', 'links', 'current_assessment'} <= set(duplicate))
        self.assertEqual(duplicate['reasons'], ['shared_source', 'wording_overlap'])
        self.assertEqual(duplicate['shared_source_ids'], [ident(FIRST, 'sources', 's1')])
        self.assertEqual((duplicate['statement'], duplicate['class'], duplicate['uncertainty']),
                         (added[A]['statement'], added[A]['class'], 'medium'))
        self.assertEqual(duplicate['temporal_scope'], added[A]['temporal_scope'])
        self.assertFalse(duplicate['added_in_window'])
        self.assertEqual(duplicate['links'], {'connectors': [], 'comparisons': [], 'premise_evidence_ids': []})
        reused = ident(SECOND, 'sources', 's1')
        self.assertEqual([source['id'] for source in added[A]['sources']], sorted([ident(FIRST, 'sources', 's1'), reused]))
        self.assertEqual(added[A]['added_in_window_ids'], sorted([ident(SECOND, 'evidence', 'e1'), reused]))
        self.assertEqual(added[A]['admissions'][0]['submission_id'], SECOND['id'])
        candidate = next(target for target in added[B]['compare_with'] if target['id'] == X)
        self.assertIn('same_question', candidate['reasons'])
        self.assertEqual(candidate['shared_question_ids'], [Q2])
        self.assertEqual(set(added[B]['questions'][0]['claim_ids']), {B, X})
        # Wording-only matches are ranked and capped; a shared source is never capped.
        self.assertEqual([target['id'] for target in added[A]['compare_with']], [X, B, Y])
        for limit, kept, counts in ((1, [X, B], {'matches': 2, 'included': 1, 'omitted': 1}),
                                    (0, [X], {'matches': 2, 'included': 0, 'omitted': 2})):
            bounded = {entry['id']: entry for entry in query.recent(self.repo, at=NIGHT1, overlap_limit=limit)['added']}
            self.assertEqual([target['id'] for target in bounded[A]['compare_with']], kept)
            self.assertEqual(bounded[A]['wording_overlap'], counts)

        merge, grade, link = self.operations(response)
        pending, base = self.pending(record), self.snapshot()
        decision = dict(response['decisions'], model_operations=[merge, grade, link], nightly_brief=TEXTS,
                        findings=['Synthetic duplicate merged and connection added.'])
        regrade = {'id': 'grade2', 'kind': 'reassessment', 'subject_ids': [Y], 'basis_ids': [Y], 'uncertainty': 'medium',
                   'predecessors': {Y: None}, 'reason': 'Synthetic regrade.'}
        for operations, message in (([grade], 'outside the selected'),
                                    ([dict(merge, subject_ids=[X, Y]), grade], 'outside the selected'),
                                    ([merge, dict(grade, subject_ids=[Y], predecessors={Y: None})], 'outside the selected'),
                                    ([merge, grade, link, dict(regrade, subject_ids=[B], predecessors={B: None})],
                                     'reassesses only an added claim'),
                                    ([dict(merge, subject_ids=[B, Y]), regrade], 'reassesses only an added claim')):
            with self.subTest(operations=[op['id'] for op in operations]), self.assertRaisesRegex(Invalid, message):
                plan_maintenance(pending, record['id'], dict(decision, model_operations=operations), ROOT)
        changes = plan_maintenance(pending, record['id'], decision, ROOT)
        self.assertEqual(sorted(changes), sorted(['claims/' + X + '.yaml', 'graph/' + link['record']['id'] + '.yaml',
                                                  'maintenance/' + record['id'] + '.yaml', BRIEF]))
        completed = changes['maintenance/' + record['id'] + '.yaml']
        self.assertEqual((completed['schema_version'], completed['window']), ('1.3', record['window']))
        brief = changes[BRIEF]
        self.assertTrue(brief.startswith('# Nightly brief 2026-01-03\n'))
        self.assertEqual(brief.split('\n## What moved\n')[0].splitlines()[-7:], [
            f'- Window: from `{self.first}` (committed {T0}) to `{self.second}` (committed {T1})',
            '- Claims added: 2', '- Claims merged: 1', '- Connections added: 1', '- Grades changed: 1',
            '- Questions touched: 1', '- New sources: 2'])
        self.assertEqual(written(brief), TEXTS)
        self.propose(changes)
        gate(self.repo, base)  # Green on the gate alone: no review stands between this pass and merge.
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/compiler.py'), '--root', str(self.repo),
                                 '--base', str(base), '--require-closure'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.commit(COMPLETED)
        query, _ = self.knowledge()
        self.assertFalse(any(path.startswith('nightly-briefs/') for path in query.input_hashes))  # A report, not knowledge.
        self.assertEqual(query.lookup(A)['current_assessment']['status'], 'agreed')
        later = query.recent(self.repo, at='2026-01-03T08:00:00Z')
        self.assertEqual((later['window']['start'], later['window']['previous_workset_id']),
                         ('last_completed_recent_workset', record['id']))
        self.assertEqual((later['added'], later['decisions']['reviewed_claim_ids']), ([], []))
        self.assertEqual(later['previous_brief'], brief)
        self.assertEqual((later['shape']['grade_spread'], later['shape']['disputed_groups']),
                         ({'low': 0, 'medium': 0, 'high': 4}, 0))
        self.assertIsNone(recent_workset(self.repo, now=instant('2026-01-03T08:00:00Z')))

    def test_briefs_cite_only_existing_records_and_editions(self):
        from test_editions import CLOSURE, RUN, admit, following, two_studies

        p = two_studies(10)
        state = admit({}, p)
        admit(state, following(p, lambda r: None))
        known = citation_ids(state)
        cid = next(k for k in known if k.startswith('C-'))
        tid = next(k for k in known if k.startswith('T-'))
        bc = state[CLOSURE]['id']
        for ref in (tid, bc, RUN, bc + '/1', bc + '/2', RUN + '/1', RUN + '/2'):
            with self.subTest(ref=ref):
                check_texts(dict(what_moved=f'{cid} cites {ref}.', course='Review the evidence.'), known)
        for ref in ('T-' + 'f' * 32, tid[:10], tid + '/1', bc + '/0', bc + '/9999', RUN + '/3'):
            for section in ('what_moved', 'course'):
                with self.subTest(ref=ref, section=section), self.assertRaises(Invalid):
                    check_texts(dict.fromkeys(('what_moved', 'course'), cid) | {section: f'{cid} cites {ref}.'}, known)

    def test_a_recent_pass_can_cite_an_input_and_a_closure_by_edition(self):
        from test_editions import admit, following, two_studies
        from test_model import PROTOCOL_1_4

        p = two_studies(10, '7' * 32)
        admit(self.state, p)
        admit(self.state, following(p, lambda q: None))
        write_state(self.repo, self.state)
        self.commit('2026-01-02T14:00:00Z')
        record = recent_workset(self.repo, now=instant(NIGHT1))
        pending, base = self.pending(record), self.snapshot()
        brief = texts(record)
        run, closure = p['id'], p['id'].replace('RUN-', 'BC-')
        study = next(row['id'] for path, row in pending.items() if path.startswith('studies/'))
        brief['course'] = f'Compare {study} in {run}/2 with {closure}/1.'
        decision = dict(expected_model_sha256=model_digest(pending), model_operations=[],
                        reviewed_claim_ids=record['claim_ids'], nightly_brief=brief, no_change_reason='No new results.')
        changes = plan_maintenance(pending, record['id'], decision, PROTOCOL_1_4)
        self.propose(changes)
        state = load_state(self.repo)
        validate_state(state, PROTOCOL_1_4, True)
        validate_briefs(state, load_briefs(self.repo))
        validate_delta(self.repo, base, state, PROTOCOL_1_4)
        for ref in (run + '/2', closure + '/1'):
            self.propose({**changes, BRIEF: changes[BRIEF].replace(ref, ref + '9')})
            with self.subTest(ref=ref), self.assertRaisesRegex(Invalid, 'unknown record'):
                validate_delta(self.repo, base, state, PROTOCOL_1_4)

    def test_the_gate_alone_holds_a_recent_pass_to_its_rules(self):
        record, query, response = self.prepared()
        merge, grade, link = self.operations(response)
        pending, base = self.pending(record), self.snapshot()
        path = 'maintenance/' + record['id'] + '.yaml'
        decision = dict(response['decisions'], model_operations=[merge, grade, link], nightly_brief=TEXTS)
        changes = plan_maintenance(pending, record['id'], decision, ROOT)
        completed, text = changes[path], changes[BRIEF]

        def rewrite(**fields):  # A changed record with a brief regenerated to match it.
            bad = dict(copy.deepcopy(completed), **fields)
            return {path: bad, BRIEF: render(bad, written(text))}

        def statement(extra):
            return {BRIEF: text.replace(TEXTS['what_moved'], TEXTS['what_moved'] + '\n- ' + extra)}

        evidence = 'evidence/' + ident(SECOND, 'evidence', 'e1') + '.yaml'
        old_pair = {'id': 'oldpair', 'kind': 'comparison', 'subject_ids': [X, Y], 'basis_ids': [X, Y],
                    'outcome': 'distinct', 'supersedes': None, 'reason': 'Synthetic old-to-old comparison.',
                    'read_sha256': {X: digest(pending['claims/' + X + '.yaml']), Y: digest(pending['claims/' + Y + '.yaml'])}}
        with patch('scripts.recent_additions.pass_scope'):  # The writer refuses this; the gate must too.
            loose = plan_maintenance(pending, record['id'], dict(decision, model_operations=[merge, grade, link, {
                'id': 'grade2', 'kind': 'reassessment', 'subject_ids': [B], 'basis_ids': [B], 'uncertainty': 'medium',
                'predecessors': {B: None}, 'reason': 'Synthetic regrade with no merge.'}]), ROOT)
        cases = [
            ('lacks its nightly brief', changes, {}, [BRIEF]),
            ('numbers or headings differ', changes, {BRIEF: text.replace('- Claims merged: 1', '- Claims merged: 2')}, []),
            ('unknown record', changes, statement(f'{A} also bears on C-' + 'e' * 32 + '.'), []),
            ('unknown record', changes, statement(f'{A} also bears on T-' + 'e' * 32 + '.'), []),
            ('complete record IDs', changes, statement(f'{A} also bears on T-12345678.'), []),
            ('cites a claim ID', changes, statement('An uncited statement.'), []),
            ('complete record IDs', changes, statement(f'{A} narrows C-1234abcd.'), []),
            ('exactly the window', changes, rewrite(window=dict(completed['window'], from_revision=None,
                                                                from_committed_at=None)), []),
            ('exactly the window', changes, rewrite(claim_ids=sorted([A, B, Y]), reviewed_claim_ids=sorted([A, B, Y])), []),
            ('needs an added claim', changes, rewrite(model_operations=completed['model_operations'] + [old_pair]), []),
            ('only by reassessing', changes, {'claims/' + X + '.yaml': dict(changes['claims/' + X + '.yaml'],
                                                                            statement='Synthetic reworded claim.')}, []),
            ('uncertainty differs', changes, {'claims/' + X + '.yaml': dict(changes['claims/' + X + '.yaml'],
                                                                            uncertainty='medium')}, []),
            ('results of its recorded operations', changes,
             dict(rewrite(touched_files=sorted(completed['touched_files'] + [evidence])),
                  **{evidence: dict(pending[evidence], summary='Synthetic edit outside the pass.')}), []),
            ('reassesses only an added claim', loose, {}, []),
            ('belongs to a completed recent pass', {}, {BRIEF: text}, []),
        ]
        self.propose(changes)
        gate(self.repo, base)
        for message, proposal, overwrite, remove in cases:
            with self.subTest(message=message):
                self.propose(proposal)
                apply_changes(self.repo, overwrite)
                for item in remove:
                    (self.repo / item).unlink()
                with self.assertRaisesRegex(Invalid, message):
                    gate(self.repo, base)
        self.propose(changes)
        unversioned = Path(tempfile.mkdtemp(dir=self.temp.name)) / 'copy'
        shutil.copytree(self.repo, unversioned, ignore=shutil.ignore_patterns('.git'))
        with self.assertRaisesRegex(Invalid, 'Git history'):
            gate(unversioned, base)
        self.commit(COMPLETED)
        merged = self.snapshot()
        apply_changes(self.repo, statement(f'{A} was later reread.'))
        with self.assertRaisesRegex(Invalid, 'immutable'):
            gate(self.repo, merged)

    def test_cycle_retains_both_merges_and_their_grade_after_the_window_advances(self):
        self.check_cycle_recovery('graph')

    def test_evidence_cycle_retains_premises_and_replays_after_the_window_advances(self):
        self.check_cycle_recovery('evidence')

    def check_cycle_recovery(self, witness_kind):
        older = run('3', [('Synthetic A.', 'medium', {}), ('Synthetic B.', 'high', {})])
        newer = run('4', [('Synthetic A rephrased.', 'high', {}), ('Synthetic B rephrased.', 'high', {}),
                          ('Synthetic independent addition.', 'high', {})])

        def dependency(identity, start, end, evidence):
            return {'id': identity, 'from': start, 'to': end, 'type': 'dependency',
                    'spec': 'structural:moderate:inward', 'reason': 'Synthetic dependency.',
                    'uncertainty': 'high', 'evidence_ids': [evidence]}

        if witness_kind == 'evidence':
            older['evidence'][0].update(kind='derivation', independent=False, premise_claim_ids=['c2'])
            newer['evidence'][1].update(kind='derivation', independent=False, premise_claim_ids=['c1'])
            originals = [ident(older, 'evidence', 'e1'), ident(newer, 'evidence', 'e2')]
            witness_id = 'evidence_id'
            cycle_error = 'Circular grouped evidential self-validation'
        else:
            older['connectors'] = [dependency('r1', 'c1', 'c2', 'e1')]
            newer['connectors'] = [dependency('r1', 'c2', 'c1', 'e2')]
            originals = [ident(p, 'graph', 'r1') for p in (older, newer)]
            witness_id = 'id'
            cycle_error = 'Circular grouped dependency'
        self.admit(older, '2026-01-03T12:00:00Z')
        self.admit(newer, '2026-01-04T12:00:00Z')
        a, b = [ident(older, 'claims', f'c{i}') for i in range(1, 3)]
        a_prime, b_prime, fresh = [ident(newer, 'claims', f'c{i}') for i in range(1, 4)]
        evidence = ident(newer, 'evidence', 'e3')
        record = recent_workset(self.repo, now=instant('2026-01-05T06:00:00Z'))
        self.assertEqual(set(record['claim_ids']), {a_prime, b_prime, fresh})
        state = self.pending(record)
        path = f"maintenance/{record['id']}.yaml"

        def merge(local, old, new, i):
            return {'id': local, 'kind': 'comparison', 'subject_ids': [old, new], 'outcome': 'equivalent',
                    'supersedes': None, 'basis_ids': [ident(p, 'evidence', f'e{i}') for p in (older, newer)],
                    'reason': 'Synthetic equivalents on the cited evidence.'}

        grade = {'id': 'grade-a', 'kind': 'reassessment', 'subject_ids': [a], 'basis_ids': [evidence],
                 'uncertainty': 'high', 'predecessors': {a: None}, 'reason': 'Synthetic grade settlement for A.'}
        connector = dependency('R-' + 'c' * 32, fresh, a, evidence)
        link = {'id': 'link', 'kind': 'linkage', 'subject_ids': [fresh, a], 'basis_ids': [evidence],
                'record': dict(connector, state='active'), 'previous_sha256': None,
                'reason': 'Synthetic independent linkage.'}
        judgments = [merge('merge-a', a, a_prime, 1), merge('merge-b', b, b_prime, 2), grade, link]
        decision = {'expected_model_sha256': model_digest(state), 'model_operations': judgments,
                    'reviewed_claim_ids': record['claim_ids'], 'nightly_brief': texts(record)}
        if witness_kind == 'evidence':
            # Each equivalence is safe alone. Raw self-support still fails before partitioning.
            for proposal in ([judgments[0], grade], [judgments[1]]):
                single = plan_maintenance(state, record['id'], dict(decision, model_operations=proposal), ROOT)
                self.assertNotIn('pending_operations', single[path])
                self.assertEqual(len(single[path]['model_operations']), len(proposal))
            evidence_path = f'evidence/{originals[0]}.yaml'
            raw_cycle = dict(state, **{evidence_path: dict(state[evidence_path], premise_claim_ids=[a])})
            with self.assertRaisesRegex(Invalid, 'Circular evidential self-validation'):
                plan_maintenance(raw_cycle, record['id'],
                                 dict(decision, expected_model_sha256=model_digest(raw_cycle)), ROOT)

        changes = plan_maintenance(state, record['id'], decision, ROOT)
        result = changes[path]
        self.assertEqual(result['reviewed_claim_ids'], sorted([a_prime, b_prime, fresh]))
        self.assertEqual([op['id'] for op in result['model_operations']], ['link'])
        link_path = f"graph/{connector['id']}.yaml"
        self.assertEqual(changes[link_path], link['record'])
        block, = result['pending_operations']
        self.assertEqual([op['id'] for op in block['operations']], ['grade-a', 'merge-a', 'merge-b'])
        expected_witnesses = [
            {witness_id: rid, 'from': start, 'to': end,
             'sha256': digest(state[f'{witness_kind}/{rid}.yaml']),
             'base_sha256': digest(state[f'{witness_kind}/{rid}.yaml'])}
            for rid, start, end in zip(originals, (a, b_prime), (b, a_prime))
        ]
        self.assertEqual(block['cycle_edges'], sorted(expected_witnesses, key=lambda edge: edge[witness_id]))
        if witness_kind == 'evidence':
            for rid, op in zip(originals, block['operations'][1:]):
                self.assertEqual(op['read_sha256'][rid], digest(state[f'evidence/{rid}.yaml']))
        reversed_changes = plan_maintenance(state, record['id'],
                                            dict(decision, model_operations=list(reversed(judgments))), ROOT)
        self.assertEqual(reversed_changes[path]['pending_operations'], result['pending_operations'])
        self.assertEqual(reversed_changes[path]['model_operations'], result['model_operations'])
        self.assertEqual(reversed_changes[link_path], changes[link_path])
        only_blocked = plan_maintenance(state, record['id'], dict(decision, model_operations=judgments[:-1]), ROOT)
        self.assertEqual(only_blocked[path]['model_operations'], [])
        self.assertIsNone(only_blocked[path]['no_change_reason'])
        text = changes['nightly-briefs/2026-01-05.md']
        for line in ('Claims merged: 0', 'Connections added: 1', 'Grades changed: 0'):
            self.assertIn(line, text)

        cli_world = self.snapshot()
        shutil.copytree(ROOT / 'docs/schemas', cli_world / 'docs/schemas')
        write_state(cli_world, {path: record})
        decision_path = cli_world / 'decisions.json'
        decision_path.write_text(json.dumps(decision), encoding='utf-8')
        command = [sys.executable, str(ROOT / 'scripts/world_control.py'), record['id'],
                   '--root', str(cli_world), '--decisions', str(decision_path)]
        dry_run = json.loads(subprocess.check_output(command))
        ref = record['id'] + '#grade-a'
        self.assertEqual(dry_run['pending_operations'][ref]['operations'], block['operations'])
        self.assertEqual(dry_run['pending_operations'][ref]['cycle_edges'], block['cycle_edges'])
        self.assertEqual(dry_run['pending_operations'][ref]['window'], record['window'])
        self.assertFalse((cli_world / link_path).exists())
        self.assertEqual(json.loads(subprocess.check_output(command + ['--apply']))['mode'], 'applied')
        self.assertTrue(json.loads(subprocess.check_output(command + ['--apply']))['already_processed'])

        base = self.snapshot()
        self.propose(changes)
        gate(self.repo, base)
        forged = copy.deepcopy(result)
        forged['pending_operations'][0]['cycle_edges'][0]['base_sha256'] = '0' * 64
        write_state(self.repo, {path: forged})
        with self.assertRaisesRegex(Invalid, 'differ from the grouped cycle blockers'):
            gate(self.repo, base)
        write_state(self.repo, {path: result})
        current = load_state(self.repo)
        self.assertEqual(plan_maintenance(current, record['id'], decision, ROOT), {})
        self.state = current
        self.commit('2026-01-05T07:00:00Z')

        later = run('5', [('Synthetic following night.', 'high', {})])
        self.admit(later, '2026-01-06T02:00:00Z')
        nightly = recent_workset(self.repo, now=instant('2026-01-06T06:00:00Z'))
        self.assertEqual(nightly['window']['previous_workset_id'], record['id'])
        self.assertEqual(nightly['claim_ids'], [ident(later, 'claims', 'c1')])
        self.complete(nightly, '2026-01-06T07:00:00Z', no_change_reason='Synthetic review found no change.')
        query, _ = self.knowledge()
        recovered = query.recent(self.repo, at='2026-01-07T06:00:00Z')['pending_operations']
        ref, = recovered
        self.assertEqual(recovered[ref], dict(block, workset_id=record['id'], base_commit=record['base_commit'],
                                             created_at=record['created_at'], window=record['window'],
                                             model_base_sha256=decision['expected_model_sha256']))

        def prepare_reviewed(claim_ids, operations=(), **fields):
            current = load_state(self.repo)
            task = dict(weekly_workset(self.repo), claim_ids=sorted(claim_ids))
            inputs = dict(expected_model_sha256=model_digest(current), model_operations=list(operations),
                          reviewed_claim_ids=task['claim_ids'], **fields)
            return task, self.pending(task), inputs

        replay_fields = {'resume_pending': {ref: {}}}
        replay_task, replay_state, replay_input = prepare_reviewed([a_prime, b_prime], **replay_fields)
        with self.assertRaisesRegex(Invalid, cycle_error + '.*remain pending'):
            plan_maintenance(replay_state, replay_task['id'], replay_input, ROOT)
        if witness_kind == 'evidence':
            # The evidence warrants overlap, so revise the judgment through ordinary
            # maintenance and leave the evidence and original completion intact.
            revised_b = dict(judgments[1], outcome='overlap',
                             reason='The cited premises support overlap between the claims.')
            inputs = dict(replay_input, resume_pending={ref: {'merge-b': revised_b}})
            base = self.snapshot()
            applied = plan_maintenance(replay_state, replay_task['id'], inputs, ROOT)
            replay_path = f"maintenance/{replay_task['id']}.yaml"
            self.assertEqual([op.get('outcome') for op in applied[replay_path]['model_operations']],
                             [None, 'equivalent', 'overlap'])
            for rid in originals:
                self.assertNotIn(f'evidence/{rid}.yaml', applied)
            write_state(self.repo, applied)
            gate(self.repo, base)

            # A replay cannot smuggle an edit to the underlying premise record.
            forged = dict(applied[replay_path], touched_files=applied[replay_path]['touched_files'] + [evidence_path])
            write_state(self.repo, {replay_path: forged,
                                    evidence_path: dict(replay_state[evidence_path], premise_claim_ids=[])})
            with self.assertRaisesRegex(Invalid, 'A replay applies only the pending operations'):
                gate(self.repo, base)
            write_state(self.repo, {replay_path: applied[replay_path], evidence_path: replay_state[evidence_path]})
            self.commit('2026-01-07T09:00:00Z')
            query, _ = self.knowledge()
            self.assertEqual(query.recent(self.repo, at='2026-01-07T10:00:00Z')['pending_operations'], {})
            self.assertEqual(load_state(self.repo)[path], result)
            return

        old_rid = originals[0]
        old_path = f'graph/{old_rid}.yaml'
        old_edge = replay_state[old_path]
        old_evidence = ident(older, 'evidence', 'e1')
        correction = {'id': 'correct', 'kind': 'linkage', 'subject_ids': [a, b], 'basis_ids': [old_evidence],
                      'record': dict(old_edge, type='coupling', spec='structural:moderate:balanced',
                                     reason='Synthetic evidence supports association without direction.'),
                      'previous_sha256': digest(old_edge),
                      'reason': 'Synthetic evidence supports only a coupling for the older claims.'}
        with self.assertRaisesRegex(Invalid, 'outside the selected maintenance workset'):
            plan_maintenance(state, record['id'],
                             dict(decision, model_operations=judgments + [correction]), ROOT)
        task, correction_state, inputs = prepare_reviewed([a, b], [correction])
        with self.assertRaisesRegex(Invalid, 'Stale relationship write'):
            plan_maintenance(correction_state, task['id'],
                             dict(inputs, model_operations=[dict(correction, previous_sha256='0' * 64)]), ROOT)

        # A reviewed but unrelated change cannot clear the blocker.
        unrelated = dict(link, record=dict(link['record'], reason='Synthetic clarification.'),
                         previous_sha256=digest(link['record']))
        unrelated_task, unrelated_state, unrelated_input = prepare_reviewed([fresh], [unrelated])
        write_state(self.repo, plan_maintenance(unrelated_state, unrelated_task['id'], unrelated_input, ROOT))
        self.commit('2026-01-07T07:00:00Z')
        task, replay_state, replay_input = prepare_reviewed([a_prime, b_prime], **replay_fields)
        with self.assertRaisesRegex(Invalid, 'remain pending'):
            plan_maintenance(replay_state, task['id'], replay_input, ROOT)

        base = self.snapshot()
        task, correction_state, inputs = prepare_reviewed([a, b], [correction])
        write_state(self.repo, plan_maintenance(correction_state, task['id'], inputs, ROOT))
        gate(self.repo, base)
        self.commit('2026-01-07T08:00:00Z')

        replay_task, replay_state, replay_input = prepare_reviewed([a_prime, b_prime], **replay_fields)
        grade_path = f'claims/{a}.yaml'
        stale = dict(replay_state, **{grade_path: dict(replay_state[grade_path], statement='Synthetic A restated.')})
        stale_inputs = dict(replay_input, expected_model_sha256=model_digest(stale))
        with self.assertRaisesRegex(Invalid, 'Stale pending operation read.*evidence-backed revision'):
            plan_maintenance(stale, replay_task['id'], stale_inputs, ROOT)
        with self.assertRaisesRegex(Invalid, 'updated reason and cited evidence'):
            revised = dict(stale_inputs, resume_pending={ref: {'grade-a': grade}})
            plan_maintenance(stale, replay_task['id'], revised, ROOT)
        revisions = {'grade-a': dict(grade, reason='Inspected the evidence again for the restated claim.'),
                     'merge-a': dict(judgments[0], reason='The cited evidence supports equivalence after restatement.')}
        revised = dict(stale_inputs, resume_pending={ref: revisions})
        revised_changes = plan_maintenance(stale, replay_task['id'], revised, ROOT)
        self.assertEqual(revised_changes[grade_path]['uncertainty'], 'high')

        base = self.snapshot()
        applied = plan_maintenance(replay_state, replay_task['id'], replay_input, ROOT)
        replay_path = f"maintenance/{replay_task['id']}.yaml"
        self.assertEqual([(op['kind'], op['reason']) for op in applied[replay_path]['model_operations']],
                         [(op['kind'], op['reason']) for op in (grade, *judgments[:2])])
        self.assertEqual(applied[grade_path]['uncertainty'], 'high')
        self.assertNotIn(link_path, applied)
        write_state(self.repo, applied)
        gate(self.repo, base)
        self.assertEqual(plan_maintenance(load_state(self.repo), replay_task['id'], replay_input, ROOT), {})
        self.commit('2026-01-07T09:00:00Z')
        query, _ = self.knowledge()
        self.assertEqual(query.recent(self.repo, at='2026-01-07T10:00:00Z')['pending_operations'], {})
        self.assertEqual(load_state(self.repo)[path], result)
        retry_task, retry_state, retry_input = prepare_reviewed([a_prime, b_prime], **replay_fields)
        with self.assertRaisesRegex(Invalid, 'already replayed'):
            plan_maintenance(retry_state, retry_task['id'], retry_input, ROOT)

    def test_a_merge_into_an_existing_group_settles_the_whole_group(self):
        weekly = weekly_workset(self.repo)
        state = self.pending(weekly)
        grouped = {'id': 'xy', 'kind': 'comparison', 'subject_ids': [X, Y], 'basis_ids': [X, Y], 'outcome': 'equivalent',
                   'supersedes': None, 'reason': 'Synthetic: an earlier grouping of different grades.'}
        changes = plan_maintenance(state, weekly['id'], dict(expected_model_sha256=model_digest(state),
                                   model_operations=[grouped], reviewed_claim_ids=weekly['claim_ids']), ROOT)
        write_state(self.repo, changes)
        self.commit('2026-01-02T13:00:00Z')
        record, query, response = self.prepared()
        self.assertEqual(record['claim_ids'], sorted([A, B]))
        merge = self.operations(response)[0]
        settle = {'id': 'settle', 'kind': 'reassessment', 'subject_ids': [X, Y], 'basis_ids': [X, Y, A],
                  'uncertainty': 'high', 'predecessors': {X: None, Y: None},
                  'reason': 'Synthetic: settle every grade of the group the merge formed.'}
        pending, base = self.pending(record), self.snapshot()
        decision = dict(response['decisions'], model_operations=[merge, settle], nightly_brief=TEXTS)
        # Y is not named by the merge, but the merge joins its group, whose grades differ.
        changes = plan_maintenance(pending, record['id'], decision, ROOT)
        self.assertIn('- Grades changed: 1', changes[BRIEF])
        self.propose(changes)
        gate(self.repo, base)
        with self.assertRaisesRegex(Invalid, 'reassesses only'):
            plan_maintenance(pending, record['id'], dict(decision, model_operations=[merge, dict(
                settle, subject_ids=[X, Y, B], predecessors={X: None, Y: None, B: None})]), ROOT)

    def test_each_card_gives_the_runs_a_mixed_grade_merge_cites(self):
        # Before the window: R's run carried a producer uncertainty_review, and R shares a group with P.
        plain, reviewed, restated = existing('medium', '3'), handoff('4'), handoff('5', 'high')
        P, R, N = (ident(p, 'claims', 'c1') for p in (plain, reviewed, restated))
        self.admit(plain, '2026-01-03T00:00:00Z')
        self.admit(reviewed, '2026-01-03T01:00:00Z')
        weekly = weekly_workset(self.repo)
        state = self.pending(weekly)
        grouped = {'id': 'pr', 'kind': 'comparison', 'subject_ids': [P, R], 'basis_ids': [P, R], 'outcome': 'equivalent',
                   'supersedes': None, 'reason': 'Synthetic: the same proposition at the same grade.'}
        changes = plan_maintenance(state, weekly['id'], dict(expected_model_sha256=model_digest(state),
                                   model_operations=[grouped], reviewed_claim_ids=weekly['claim_ids']), ROOT)
        write_state(self.repo, changes)
        self.state.update(changes)
        self.commit('2026-01-03T02:00:00Z')
        # In the window: N, from another reviewed run, restates R at a different grade.
        self.admit(restated, '2026-01-03T12:00:00Z')
        record = recent_workset(self.repo, now=instant('2026-01-04T06:00:00Z'))
        self.assertEqual(record['claim_ids'], [N])
        query, _ = self.knowledge(record['base_commit'])
        response = query.recent(self.repo, at=record['created_at'])
        entry = response['added'][0]
        cards = {card['id']: card for card in [entry] + entry['compare_with']}
        self.assertEqual(entry['reviewing_run_ids'], {N: [restated['id']]})
        for cid in (P, R):  # A card covers every member of its group, not only its own claim.
            self.assertEqual(cards[cid]['reviewing_run_ids'], {P: [], R: [reviewed['id']]})
        # From the response alone: merge N with R and settle every grade of the group the merge forms.
        members = sorted(set(entry['equivalence_group'] + cards[R]['equivalence_group']))
        runs = sorted({run for cid in (N, R) for ids in cards[cid]['reviewing_run_ids'].values() for run in ids})
        evidence = entry['evidence_ids'] + cards[R]['evidence_ids']
        merge = {'id': 'merge1', 'kind': 'comparison', 'subject_ids': [N, R], 'basis_ids': evidence, 'outcome': 'equivalent',
                 'supersedes': None, 'reason': 'Synthetic: the same proposition, class and temporal scope.'}
        grade = {'id': 'grade1', 'kind': 'reassessment', 'subject_ids': members, 'basis_ids': evidence + runs,
                 'uncertainty': 'high', 'predecessors': {cid: cards[cid]['current_assessment'] for cid in members},
                 'reason': 'Synthetic: settle the grades the merge joined, citing each reviewing run.'}
        pending, base = self.pending(record), self.snapshot()
        decision = dict(response['decisions'], model_operations=[merge, grade], nightly_brief=texts(record))
        self.propose(plan_maintenance(pending, record['id'], decision, ROOT))
        gate(self.repo, base)  # check_merges accepts it, in the writer and in the gate.
        for run_id in runs:  # The same merge without a run the read gave is still refused.
            uncited = dict(grade, basis_ids=[value for value in grade['basis_ids'] if value != run_id])
            with self.subTest(uncited=run_id), self.assertRaisesRegex(Invalid, 'cites each run'):
                plan_maintenance(pending, record['id'], dict(decision, model_operations=[merge, uncited]), ROOT)

    def test_a_recent_pass_reviews_every_addition_and_only_it_writes_a_brief(self):
        record, query, response = self.prepared()
        pending = self.pending(record)
        decision = dict(response['decisions'], model_operations=[], nightly_brief=texts(record),
                        no_change_reason='Synthetic pass found no justified change.')
        with self.assertRaisesRegex(Invalid, 'reviews every claim in its workset'):
            plan_maintenance(pending, record['id'], dict(decision, reviewed_claim_ids=[A],
                                                         deferred=['Synthetic: B was not compared.']), ROOT)
        with self.assertRaisesRegex(Invalid, 'writes a nightly brief'):
            plan_maintenance(pending, record['id'], {k: v for k, v in decision.items() if k != 'nightly_brief'}, ROOT)
        for bad in ({'what_moved': texts(record)['what_moved']}, {'what_moved': ' ', 'course': 'Synthetic.'}):
            with self.subTest(brief=bad), self.assertRaises(Invalid):
                plan_maintenance(pending, record['id'], dict(decision, nightly_brief=bad), ROOT)
        weekly = weekly_workset(self.repo)
        state = self.pending(weekly)
        with self.assertRaisesRegex(Invalid, 'writes a nightly brief'):
            plan_maintenance(state, weekly['id'], dict(expected_model_sha256=model_digest(state), model_operations=[],
                                                       reviewed_claim_ids=weekly['claim_ids'], nightly_brief=texts(weekly),
                                                       no_change_reason='Synthetic weekly pass.'), ROOT)

    def test_missed_night_starts_at_the_last_completed_window(self):
        first = recent_workset(self.repo, now=instant(NIGHT1))
        self.complete(first, COMPLETED, no_change_reason='Synthetic pass found no justified change.')
        third = run('3', [('Synthetic river flow fell in the fixture spring.', 'high', {})])
        fourth = run('4', [('Synthetic soil moisture rose after the fixture rains.', 'high', {})])
        self.admit(third, '2026-01-04T12:00:00Z')
        self.admit(fourth, '2026-01-05T12:00:00Z')
        # No workset completed on the night of 2026-01-05; 24 hours alone would miss the third run.
        night = '2026-01-06T06:00:00Z'
        record = recent_workset(self.repo, now=instant(night))
        self.assertEqual(record['claim_ids'], sorted([ident(third, 'claims', 'c1'), ident(fourth, 'claims', 'c1')]))
        self.assertEqual(record['window'], {'start': 'last_completed_recent_workset', 'previous_workset_id': first['id'],
                                            'from_revision': first['base_commit'], 'from_committed_at': T1,
                                            'to_committed_at': '2026-01-05T12:00:00Z', 'hours': 24,
                                            'new_source_ids': sorted([ident(third, 'sources', 's1'),
                                                                      ident(fourth, 'sources', 's1')]),
                                            'question_ids': []})
        query, _ = self.knowledge()
        response = query.recent(self.repo, at=night)
        self.assertEqual([entry['id'] for entry in response['added']], record['claim_ids'])
        self.assertEqual({key: response['window'][key] for key in WINDOW_FIELDS}, record['window'])
        self.assertEqual(response['previous_brief'], (self.repo / BRIEF).read_bytes().decode('utf-8'))

    def test_one_recent_pass_per_date(self):
        first = recent_workset(self.repo, now=instant(NIGHT1))
        self.complete(first, COMPLETED, no_change_reason='Synthetic pass found no justified change.')
        later = run('3', [('Synthetic river flow fell in the fixture spring.', 'high', {})])
        self.admit(later, '2026-01-03T09:00:00Z')
        self.assertIsNone(recent_workset(self.repo, now=instant('2026-01-03T20:00:00Z')))
        record = recent_workset(self.repo, now=instant('2026-01-04T06:00:00Z'))
        self.assertEqual(record['claim_ids'], [ident(later, 'claims', 'c1')])
        same_day = dict(record, created_at='2026-01-03T20:00:00Z')
        state = self.pending(same_day)
        with self.assertRaisesRegex(Invalid, 'has completed'):
            plan_maintenance(state, same_day['id'], dict(expected_model_sha256=model_digest(state), model_operations=[],
                                                         reviewed_claim_ids=same_day['claim_ids'],
                                                         nightly_brief=texts(same_day),
                                                         no_change_reason='Synthetic pass.'), ROOT)

    def test_a_later_package_still_returns_exactly_the_workset(self):
        record = recent_workset(self.repo, now=instant(NIGHT1))
        later = run('3', [('Synthetic compound K lowers fever in older adults.', 'high', {})])
        self.admit(later, COMPLETED)  # Main advances and the workset branch is updated before the pass.
        query, _ = self.knowledge()
        response = query.recent(self.repo, at=record['created_at'], to=record['base_commit'])
        self.assertEqual({key: response['window'][key] for key in WINDOW_FIELDS}, record['window'])
        self.assertEqual(response['window']['to_revision'], record['base_commit'])
        self.assertEqual(response['decisions']['reviewed_claim_ids'], record['claim_ids'])
        entry = next(entry for entry in response['added'] if entry['id'] == A)
        target = next(target for target in entry['compare_with'] if target['id'] == ident(later, 'claims', 'c1'))
        self.assertFalse(target['added_in_window'])
        state, base = self.pending(record), self.snapshot()
        decision = dict(response['decisions'], model_operations=[], nightly_brief=texts(record),
                        no_change_reason='Synthetic pass found no justified change.')
        changes = plan_maintenance(state, record['id'], decision, ROOT)
        self.assertEqual(sorted(changes), sorted(['maintenance/' + record['id'] + '.yaml', BRIEF]))
        self.propose(changes)
        gate(self.repo, base)  # A no-change pass on a branch updated from a newer main.
        unrelated = subprocess.check_output(['git', '-C', str(self.repo), '-c', 'user.name=Synthetic test', '-c',
                                             'user.email=test@example.invalid', 'commit-tree', self.git('write-tree'),
                                             '-m', 'Unrelated history'], text=True).strip()
        with self.assertRaisesRegex(Invalid, 'ancestors'):
            query.recent(self.repo, at=NIGHT1, to=unrelated)

    def test_the_documented_read_reproduces_a_widened_recovery_workset(self):
        third = run('3', [('Synthetic river flow fell in the fixture spring.', 'high', {})])
        self.admit(third, '2026-01-03T12:00:00Z')
        added = ident(third, 'claims', 'c1')
        # Nothing has completed and the night of 2026-01-03 was missed: 24 hours now start after A and B.
        night = '2026-01-04T06:00:00.250000Z'  # datetime.now gives created_at microseconds in production.
        self.assertEqual(recent_workset(self.repo, now=instant(night))['claim_ids'], [added])
        record = recent_workset(self.repo, hours=48, now=instant(night))
        self.assertEqual(record['claim_ids'], sorted([A, B, added]))
        self.assertEqual((record['created_at'], record['window']['hours'], record['window']['from_revision']),
                         (night, 48, self.first))
        query, package = self.knowledge(record['base_commit'])
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/query_knowledge.py'), '--package', str(package),
                                 'recent', '--repo', str(self.repo), '--at', record['created_at'],
                                 '--to', record['base_commit'], '--hours', str(record['window']['hours'])],
                                capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout)
        self.assertEqual({key: response['window'][key] for key in WINDOW_FIELDS}, record['window'])
        self.assertEqual([entry['id'] for entry in response['added']], record['claim_ids'])
        self.assertEqual(response['decisions']['reviewed_claim_ids'], record['claim_ids'])
        pending, base = self.pending(record), self.snapshot()
        decision = dict(response['decisions'], model_operations=[], nightly_brief=texts(record),
                        no_change_reason='Synthetic pass found no justified change.')
        # Without the recorded hours the read narrows, and its reviewed_claim_ids cannot complete the workset.
        narrow = query.recent(self.repo, at=record['created_at'], to=record['base_commit'])
        self.assertEqual(narrow['decisions']['reviewed_claim_ids'], [added])
        with self.assertRaisesRegex(Invalid, 'reviews every claim in its workset'):
            plan_maintenance(pending, record['id'],
                             dict(decision, reviewed_claim_ids=narrow['decisions']['reviewed_claim_ids']), ROOT)
        changes = plan_maintenance(pending, record['id'], decision, ROOT)
        self.assertIn('nightly-briefs/2026-01-04.md', changes)
        self.propose(changes)
        gate(self.repo, base)  # The gate re-derives the widened window from the recorded hours.

    def test_empty_windows_prepare_nothing(self):
        self.assertIsNone(recent_workset(self.repo, now=instant('2026-01-04T00:00:00Z')))
        query, _ = self.knowledge()
        response = query.recent(self.repo, at='2026-01-04T00:00:00Z')
        self.assertEqual((response['window']['from_revision'], response['added_total']), (self.second, 0))
        # History younger than the cutoff opens at the empty model, so nothing older is lost.
        young = recent_workset(self.repo, hours=48, now=instant('2026-01-02T18:00:00Z'))
        self.assertEqual(young['claim_ids'], sorted([A, B, X, Y]))
        self.assertEqual((young['window']['from_revision'], young['window']['from_committed_at']), (None, None))
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/gap_finder.py'), '--root', str(self.repo),
                                 '--recent', '--write'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('No recent workset', result.stdout)
        self.assertFalse((self.repo / 'maintenance').exists() and any((self.repo / 'maintenance').glob('M-*.yaml')))

    def test_cli_matches_the_library_and_reads_only_git_objects(self):
        query, package = self.knowledge()
        command = [sys.executable, str(ROOT / 'scripts/query_knowledge.py'), '--package', str(package), 'recent',
                   '--repo', str(self.repo), '--at', NIGHT1]
        for flags, options in (([], {}), (['--to', self.first, '--hours', '48', '--overlap-limit', '1'],
                                          {'to': self.first, 'hours': 48, 'overlap_limit': 1})):
            result = subprocess.run(command + flags, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), query.recent(self.repo, at=NIGHT1, **options))
        (self.repo / 'claims' / (A + '.yaml')).write_text('Uncommitted edit.\n')
        self.assertEqual(query.recent(self.repo, at=NIGHT1)['added_total'], 2)
        with self.assertRaisesRegex(Invalid, 'Commit the world data'):
            recent_workset(self.repo, now=instant(NIGHT1))

    def test_unsupported_windows_fail_closed(self):
        for options in ({'hours': 0}, {'hours': 8761}, {'at': '2026-01-03'}):
            with self.subTest(options=options), self.assertRaises(Invalid):
                window(self.repo, 'HEAD', [], **{'at': NIGHT1, **options})
        shallow = Path(self.temp.name) / 'shallow'
        subprocess.run(['git', 'clone', '-q', '--depth', '1', self.repo.resolve().as_uri(), str(shallow)], check=True)
        with self.assertRaisesRegex(Invalid, 'shallow'):
            recent_workset(shallow, now=instant(NIGHT1))

    def test_recent_profile_requires_its_window_and_excludes_signal_triggers(self):
        record = recent_workset(self.repo, now=instant(NIGHT1))
        state = load_state(self.repo)
        path = 'maintenance/' + record['id'] + '.yaml'
        for mutate in (lambda r: r.pop('window'), lambda r: r.update(schema_version='1.2'),
                       lambda r: r['window'].update(start='last_completed_recent_workset'),
                       lambda r: r['window'].update(from_committed_at=None),
                       lambda r: r['window'].pop('question_ids'),
                       lambda r: r['window'].update(new_source_ids=['C-' + 'a' * 32]),
                       lambda r: r.update(subject_ids=[A]),
                       lambda r: r.update(trigger={'signal_id': signal_id(signal()), 'signal': signal()})):
            bad = copy.deepcopy(record)
            mutate(bad)
            with self.subTest(record=bad), self.assertRaises(Invalid):
                validate_state(dict(state, **{path: bad}), ROOT)

    def test_recent_completions_do_not_advance_weekly_rotation(self):
        active = ['C-' + format(number, '032x') for number in range(1, 81)]
        claims = {cid: {'id': cid, 'state': 'active'} for cid in active}
        records = {cid: {'status': 'completed', 'reviewed_claim_ids': [cid]} for cid in active}
        with patch('scripts.gap_finder.load_state', return_value={}), \
                patch('scripts.gap_finder.indexes', return_value={'claims': claims, 'maintenance': records}):
            first = weekly_workset(self.repo)['claim_ids']
            records['recent'] = {'status': 'completed', 'reviewed_claim_ids': [active[0]], 'window': {}}
            self.assertEqual(weekly_workset(self.repo)['claim_ids'], first)

    def test_nightly_schedule_is_opt_in_and_replaces_the_weekly_selection(self):
        workflow = yaml.load((ROOT / '.github/workflows/maintenance.yml').read_text(), Loader=yaml.BaseLoader)
        crons = [entry['cron'] for entry in workflow['on']['schedule']]
        self.assertEqual(len(crons), 2)
        job = workflow['jobs']['prepare']
        weekly, nightly = crons
        self.assertIn(f"github.event.schedule == '{weekly}' && vars.RESOLVENT_MAINTENANCE_SCHEDULE != 'nightly'", job['if'])
        self.assertIn(f"github.event.schedule == '{nightly}' && vars.RESOLVENT_MAINTENANCE_SCHEDULE == 'nightly'", job['if'])
        self.assertIn("github.event_name == 'workflow_dispatch'", job['if'])
        self.assertEqual(job['env']['MODE'], "${{ vars.RESOLVENT_MAINTENANCE_SCHEDULE == 'nightly' && 'recent' || 'weekly' }}")
        # The hours input only widens a window that no completed recent workset anchors yet.
        self.assertEqual(workflow['on']['workflow_dispatch']['inputs']['hours']['default'], '24')
        self.assertEqual(job['env']['HOURS'], "${{ inputs.hours || '24' }}")
        self.assertEqual(job['steps'][0]['with']['fetch-depth'], '0')
        script = next(step['run'] for step in job['steps'] if 'gap_finder.py' in step.get('run', ''))
        self.assertIn('python scripts/gap_finder.py --recent --hours "$HOURS" --write', script)
        self.assertIn('python scripts/gap_finder.py --write', script)
        self.assertIn('merges on green CI alone', script)
        validation = yaml.load((ROOT / '.github/workflows/validate.yml').read_text(), Loader=yaml.BaseLoader)
        candidate = next(step for step in validation['jobs']['integrity']['steps']
                         if step.get('with', {}).get('path') == 'candidate')
        self.assertEqual(candidate['with']['fetch-depth'], '0')  # The gate reads the window from full history.


if __name__ == '__main__':
    unittest.main()
