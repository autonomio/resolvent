"""Synthetic worlds only: a pinned package reads exactly what an inline package reads."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Barrier
import unittest
from unittest import mock

from scripts.build_knowledge import PINNED, PINNED_FORMAT_VERSION, compile_revision, git, json_bytes
from scripts import build_knowledge, world_control
from scripts.model import MAX_FILE_BYTES, Invalid
from scripts.query_knowledge import Knowledge
from scripts.research_index import ARTIFACT, HEADER, ResearchReader, ScopedResearch
from test_knowledge import linked_state
from test_model import PROTOCOL_1_4, ROOT, admitted, decisions, state_for, write_state
from test_model_operations import comparison, fixture, ids, maintain
from test_research_state import proposal, research
from test_multipart_admission import invoke, json_payload, write_multipart
from test_uncertainty_review import handoff
from test_verified_admission import bundle
from test_editions import RUN, admit as admit_edition, first, following, second

POINTER = '/method_metadata/external/question'


def portal(token='3'):
    """A run selected by a reference the build resolves, beside one only its submission holds."""
    p = proposal(token)
    p['method_metadata']['reference'] = {'question': 'external-question-9'}
    return p


class Packages:
    """One commit, compiled inline and pinned, read back as a reader holds each."""

    def __init__(self, state, pointers=(POINTER,), *, world=None, scoped=False):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.repo = root / 'repo'
        if world is None:
            self.repo.mkdir()
            write_state(self.repo, state)
        else:
            shutil.copytree(world, self.repo)
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=Synthetic fixture',
                        '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'Synthetic state'], check=True)
        self.inline_dir, self.pinned_dir = root / 'inline', root / 'pinned'
        for directory, options in ((self.inline_dir, {}),
                                   (self.pinned_dir, {'provenance': 'pinned', 'reference_pointers': pointers, 'research_index': scoped})):
            directory.mkdir()
            for name, data in compile_revision(self.repo, 'HEAD', **options).items():
                (directory / name).write_bytes(data)
        self.pin = hashlib.sha256((self.pinned_dir / 'manifest.json').read_bytes()).hexdigest()
        # The two builds' manifests differ by design; a read may quote its own package's digest.
        self.digests = (self.pin, hashlib.sha256((self.inline_dir / 'manifest.json').read_bytes()).hexdigest())
        self.inline = Knowledge(self.inline_dir)
        self.pinned = Knowledge(self.pinned_dir, self.pin, source_repo=self.repo)


def outcome(call, digests=()):
    """A query's result with each package's own manifest digest set aside, or its failure.

    Paged exports check their state checksum before normalization. The page text
    is compared with the manifest digest replaced, and the page boundaries still have to agree.
    """
    try:
        text = json_bytes(call()).decode('utf-8')
    except Invalid as error:
        return ('Invalid', str(error))
    for digest in digests:
        text = text.replace(digest, '<manifest>')
    result = json.loads(text)
    if isinstance(result, dict):
        result.pop('state_sha256', None)
    return result


class PinnedPackageTests(unittest.TestCase):
    def packages(self, state, **options):
        packages = Packages(state, **options)
        self.addCleanup(packages.temp.cleanup)
        return packages

    def same(self, packages, read):
        self.assertEqual(outcome(lambda: read(packages.pinned), packages.digests),
                         outcome(lambda: read(packages.inline), packages.digests))

    def assert_same_reads(self, packages, reference=None, pointer=None):
        inline, pinned = packages.inline, packages.pinned
        for name in ('model_sha256', 'groups', 'current_assessments', 'supplied_assessments', 'records'):
            self.assertEqual(getattr(pinned, name), getattr(inline, name), name)
        self.assertEqual(pinned.reviewed_claims(), inline.reviewed_claims())
        self.assertEqual(pinned.input_hashes, inline.input_hashes)
        for kind, records in inline.records.items():
            for record_id in records:
                for level in (0, 1, 2):
                    self.same(packages, lambda k: k.lookup(record_id, level=level))
        for claim in inline.records['claims']:
            self.same(packages, lambda k: k.context(claim))
            self.same(packages, lambda k: k.assessments(claim))
            self.same(packages, lambda k: k.dependents(claim, depth=2))
        self.same(packages, lambda k: k.search('', limit=100))
        self.same(packages, lambda k: k.candidates(''))
        self.same(packages, lambda k: k.lineage(limit=100))
        if reference is not None:
            for source_repo in (None, packages.repo):
                options = dict(repository='example/world', reference_pointer=pointer, source_repo=source_repo)
                complete = [k.research_state(reference, **options, complete=True) for k in (pinned, inline)]
                pages = [k.research_state(reference, **options, max_bytes=4096) for k in (pinned, inline)]
                for state, paged in zip(complete, pages):
                    serialized = json_bytes(state).removesuffix(b'\n')
                    self.assertEqual(paged['state_sha256'], hashlib.sha256(serialized).hexdigest())
                for results in (complete, pages):
                    left, right = results
                    self.assertEqual(outcome(lambda: left, packages.digests),
                                     outcome(lambda: right, packages.digests))

    def test_scoped_research_reads_only_linked_state_at_the_frozen_revision(self):
        selected, unrelated = proposal('4'), proposal('5')
        unrelated['method_metadata']['external']['question'] = 'another-question'
        unrelated_state = admitted(unrelated)
        state = admitted(selected) | unrelated_state
        packages = self.packages(state, scoped=True)
        index_pin = hashlib.sha256((packages.pinned_dir / HEADER).read_bytes()).hexdigest()
        options = dict(repository='example/world', reference_pointer=POINTER, source_repo=packages.repo)
        reference = selected['method_metadata']['external']['question']
        complete = packages.pinned.research_state(reference, **options, complete=True)
        page = packages.pinned.research_state(reference, **options, max_bytes=4096)
        self.assertEqual(complete['selection']['matched_submission_ids'], [selected['id']])

        frozen = complete['build']['source_revision']
        # The checked-out branch advances and no longer contains the original selected bytes.
        subprocess.run(['git', '-C', str(packages.repo), '-c', 'user.name=Synthetic fixture',
                        '-c', 'user.email=fixture@example.invalid', 'rm', '-q',
                        f"input-artefacts/{selected['id']}.json"], check=True)
        subprocess.run(['git', '-C', str(packages.repo), '-c', 'user.name=Synthetic fixture',
                        '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'Advance after build'],
                       check=True)
        open_path = Path.open

        def scoped_open(path, *args, **kwargs):
            if path.name in ('knowledge.json', 'manifest.json'):
                self.fail(f'Scoped read opened a whole-package artifact: {path.name}')
            return open_path(path, *args, **kwargs)

        with mock.patch.object(Path, 'open', scoped_open), mock.patch(
                'scripts.research_state.git', wraps=git) as git_read:
            scoped = ScopedResearch(packages.pinned_dir, packages.pin, index_pin)
            read = ResearchReader.row
            with mock.patch.object(ResearchReader, 'row', autospec=True, side_effect=read) as lookup:
                self.assertEqual(scoped.research_state(reference, **options, complete=True), complete)
                self.assertEqual(scoped.research_state(reference, **options, max_bytes=4096), page)
                with self.assertRaisesRegex(Invalid, 'No preserved submission matches'):
                    scoped.research_state('missing', **options, complete=True)
        visited = {call.args[1:] for call in lookup.call_args_list}
        self.assertTrue(visited.isdisjoint({('run', unrelated['id'])} |
                        {('record', item['id']) for item in unrelated_state.values()} |
                        {('provenance', path) for path in unrelated_state}))
        self.assertTrue(git_read.call_args_list)
        self.assertEqual({call.args[-1] for call in git_read.call_args_list},
                         {f"{frozen}:input-artefacts/{selected['id']}.json"})

    def test_scoped_canonical_question_preserves_linked_maintenance(self):
        state = fixture()
        state, _, _ = maintain(state, [comparison(ids(state, 'claims'))])
        packages = self.packages(state, scoped=True)
        index_pin = hashlib.sha256((packages.pinned_dir / HEADER).read_bytes()).hexdigest()
        scoped = ScopedResearch(packages.pinned_dir, packages.pin, index_pin)
        self.assertNotIn('studies', scoped.header['counts'])
        for reader in (packages.inline, packages.pinned):
            self.assertNotIn('studies', reader.knowledge['records'])
            self.assertEqual(reader.records['studies'], {})
        for question in ids(state, 'questions'):
            options = dict(repository='example/world', source_repo=packages.repo, complete=True)
            self.assertEqual(scoped.research_state(question, **options),
                             packages.pinned.research_state(question, **options))

    def test_scoped_research_skips_payloads_for_excluded_graph_edges_and_endpoints(self):
        state = linked_state()
        question, = ids(state, 'questions')
        included, excluded = ids(state, 'claims')
        state[f'questions/{question}.yaml']['claim_ids'] = [included]
        packages = self.packages(state, scoped=True)
        index_pin = hashlib.sha256((packages.pinned_dir / HEADER).read_bytes()).hexdigest()
        scoped = ScopedResearch(packages.pinned_dir, packages.pin, index_pin)
        excluded_rows = {('record', identity) for identity in (excluded, *ids(state, 'graph'))}
        read = ResearchReader.row

        def guard(reader, *parts):
            self.assertNotIn(parts, excluded_rows, 'An excluded connector or endpoint was opened')
            return read(reader, *parts)

        options = dict(repository='example/world', source_repo=packages.repo, complete=True)
        expected = packages.pinned.research_state(question, **options)
        with mock.patch.object(ResearchReader, 'row', guard):
            self.assertEqual(scoped.research_state(question, **options), expected)

    def test_concurrent_scoped_exports_use_independent_handles_and_caches(self):
        preferred, alternate = proposal('4'), proposal('5')
        alternate['method_metadata']['external']['question'] = 'another-question'
        packages = self.packages(admitted(preferred) | admitted(alternate), scoped=True)
        index_pin = hashlib.sha256((packages.pinned_dir / HEADER).read_bytes()).hexdigest()
        scoped = ScopedResearch(packages.pinned_dir, packages.pin, index_pin)
        options = dict(repository='example/world', reference_pointer=POINTER, source_repo=packages.repo, complete=True)
        references = [p['method_metadata']['external']['question'] for p in (preferred, alternate)]
        expected = [packages.pinned.research_state(reference, **options) for reference in references]
        read = ResearchReader.read
        first_reads = Barrier(2)
        caches = []

        def overlap(reader, location):
            if not reader.ranges:
                caches.append(reader.ranges)
                first_reads.wait(timeout=10)
            return read(reader, location)

        with mock.patch.object(ResearchReader, 'read', overlap), ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(lambda ref: scoped.research_state(ref, **options), references)), expected)
        self.assertEqual(len(caches), 2)
        self.assertIsNot(caches[0], caches[1])

    def test_build_reports_the_compiled_header_digest_after_installing_the_package(self):
        packages = self.packages(admitted(proposal()), scoped=True)
        expected = hashlib.sha256((packages.pinned_dir / HEADER).read_bytes()).hexdigest()
        output = packages.pinned_dir.parent / 'reported'
        build = build_knowledge.build

        def replace_header(*args, **kwargs):
            result = build(*args, **kwargs)
            (output / HEADER).write_bytes(b'Replaced after publication')
            return result

        with mock.patch.object(build_knowledge, 'build', replace_header):
            code, reply, error = invoke(build_knowledge.main, '--repo', packages.repo, '--revision', 'HEAD',
                                        '--output', output, '--provenance', 'pinned', '--reference-pointer',
                                        POINTER, '--research-index')
        self.assertEqual(code, 0, error)
        self.assertEqual(json.loads(reply)['research_index_sha256'], expected)

    def test_scoped_research_rejects_mismatched_pin_and_damaged_index(self):
        packages = self.packages(admitted(proposal()), scoped=True)
        index_pin = hashlib.sha256((packages.pinned_dir / HEADER).read_bytes()).hexdigest()
        with self.assertRaisesRegex(Invalid, 'does not belong to the pinned manifest'):
            ScopedResearch(packages.pinned_dir, '0' * 64, index_pin)
        index = packages.pinned_dir / ARTIFACT
        content = bytearray(index.read_bytes())
        content[-2] ^= 1
        index.write_bytes(content)
        scoped = ScopedResearch(packages.pinned_dir, packages.pin, index_pin)
        with self.assertRaisesRegex(Invalid, 'data integrity check failed'):
            scoped.research_state('external-question-9', repository='example/world',
                                  reference_pointer=POINTER, source_repo=packages.repo, complete=True)

    def test_pinned_submissions_are_kept_by_their_input_hash(self):
        p = proposal()
        packages = self.packages(admitted(p))
        knowledge = json.loads((packages.pinned_dir / 'knowledge.json').read_bytes())
        manifest = json.loads((packages.pinned_dir / 'manifest.json').read_bytes())
        inline = json.loads((packages.inline_dir / 'knowledge.json').read_bytes())
        self.assertEqual(knowledge['format_version'], PINNED_FORMAT_VERSION)
        self.assertEqual(manifest['artifact_format_version'], PINNED_FORMAT_VERSION)
        self.assertNotIn('multipart_files', knowledge)
        path = f"input-artefacts/{p['id']}.json"
        stub = knowledge['provenance'][path]
        self.assertEqual(stub[PINNED], {'sha256': manifest['input_files'][path], 'keys': sorted(p)})
        self.assertEqual({k: v for k, v in stub.items() if k != PINNED},
                         {k: p[k] for k in ('id', 'input_method', 'created_at', 'researcher', 'parent_run_id', 'brief')})
        for other, record in inline['provenance'].items():
            if other != path:
                self.assertEqual(knowledge['provenance'][other], record)
        self.assertEqual(knowledge['records'], inline['records'])
        self.assertEqual(knowledge['pinned']['references'], {POINTER: {p['id']: 'external-question-9'}})
        self.assertLess(len(json_bytes(knowledge)), len(json_bytes(inline)))

    def test_research_state_reads_the_same_by_resolved_and_unresolved_pointers(self):
        packages = self.packages(admitted(portal()))
        for pointer in (POINTER, '/method_metadata/reference/question'):
            with self.subTest(pointer=pointer):
                self.assert_same_reads(packages, 'external-question-9', pointer)
        self.same(packages, lambda k: k.research_state(
            'no-such-question', repository='example/world', reference_pointer=POINTER, complete=True))

    def test_unindexed_pointer_scan_propagates_pinned_input_failures(self):
        selected, other = portal(), proposal('4')
        packages = self.packages(admitted(selected) | admitted(other))
        path = f"input-artefacts/{other['id']}.json"
        options = dict(repository='example/world', reference_pointer='/method_metadata/reference/question',
                       complete=True)
        with self.subTest(failure='missing Git repository'):
            with self.assertRaisesRegex(Invalid, '^fatal:'):
                packages.pinned.research_state('external-question-9', **options,
                                               source_repo=packages.repo / 'missing')
        with self.subTest(failure='input hash mismatch'):
            with mock.patch.dict(packages.pinned.input_hashes, {path: '0' * 64}):
                with self.assertRaisesRegex(Invalid, 'differs from the pinned input-file hash'):
                    packages.pinned.research_state('external-question-9', **options)

    def test_unindexed_pointer_scan_does_not_cache_submissions(self):
        selected, other = portal(), proposal('4')
        packages = self.packages(admitted(selected) | admitted(other))
        options = dict(repository='example/world', reference_pointer='/method_metadata/reference/question',
                       complete=True)
        self.same(packages, lambda k: k.research_state('external-question-9', **options))
        self.assertEqual(packages.pinned.loaded, {})

    def test_level_two_lookup_reads_only_the_requested_provenance_page(self):
        submission = proposal()
        packages = self.packages(admitted(submission))
        detached = Knowledge(packages.pinned_dir, packages.pin)
        claim = next(iter(detached.records['claims']))
        provenance = packages.inline.lookup(claim, level=2)['provenance']['items']
        path = f"input-artefacts/{submission['id']}.json"
        submission_offset = next(i for i, item in enumerate(provenance) if item['path'] == path)
        options = dict(level=2, related_limit=1)
        for offset in (0, len(provenance)):
            with self.subTest(offset=offset):
                expected = packages.inline.lookup(claim, **options, related_offset=offset)['provenance']
                self.assertEqual(detached.lookup(claim, **options, related_offset=offset)['provenance'], expected)
        with self.assertRaisesRegex(Invalid, 'source repository'):
            detached.lookup(claim, **options, related_offset=submission_offset)

    def test_supplied_grades_reviews_and_merges_read_the_same(self):
        state = admitted(handoff())
        packages = self.packages(state)
        self.assertTrue(packages.inline.reviewed_claims())
        self.assert_same_reads(packages)

    def test_maintained_comparisons_and_their_provenance_read_the_same(self):
        state = fixture()
        state, _, _ = maintain(state, [comparison(ids(state, 'claims'))])
        packages = self.packages(state)
        self.assert_same_reads(packages)
        self.same(packages, lambda k: k.recent(packages.repo, at='2026-01-02T00:00:00Z', hours=48))

    def test_a_pinned_multipart_submission_reads_the_same(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        world = Path(temporary.name) / 'world'
        shutil.copytree(ROOT / 'docs', world / 'docs')
        (world / 'resolvent.yaml').write_text('verified_contributions: true\n', encoding='utf-8')
        (world / 'input-artefacts').mkdir()
        source = bundle()
        source['method_metadata']['synthetic_padding'] = ''
        source['method_metadata']['synthetic_padding'] = 'x' * (MAX_FILE_BYTES + 1 - len(json_payload(source)))
        relative = f"input-artefacts/{source['id']}.json"
        self.assertEqual(len(write_multipart(world / relative, json_payload(source), 4 * 1024 * 1024)), 3)
        with mock.patch('scripts.world_control.now', return_value='2026-01-01T00:00:00Z'):
            code, _, error = invoke(world_control.main, relative, '--root', world, '--verified', '--apply')
        self.assertEqual(code, 0, error)
        packages = self.packages(None, world=world)
        self.assertIn(relative, packages.pinned.input_hashes)
        self.assertEqual(packages.pinned.provenance_record(relative), packages.inline.knowledge['provenance'][relative])
        self.assert_same_reads(packages)

    @mock.patch.object(build_knowledge, 'ROOT', PROTOCOL_1_4)
    @mock.patch('scripts.query_knowledge.ROOT', PROTOCOL_1_4)
    def test_study_links_and_worth_reach_both_sides_of_the_neighbourhood(self):
        from test_worth import two_studies

        p = two_studies(10)
        p['questions'] = [dict(id='q1', question='What changed?', claim_ids=['c1'])]
        packages = self.packages(admit_edition({}, p), scoped=True)
        cid, = packages.inline.records['claims']
        qid, = packages.inline.records['questions']
        studies = packages.inline.records['studies']
        report = packages.inline.lookup(cid)['worth']
        pin = hashlib.sha256((packages.pinned_dir / HEADER).read_bytes()).hexdigest()
        scoped = ScopedResearch(packages.pinned_dir, packages.pin, pin)
        for view in (packages.inline, packages.pinned, scoped):
            export = view.research_state(qid, repository='example/world', source_repo=packages.repo, complete=True)
            self.assertEqual(export['worth'][cid], report)
        for view in (packages.inline, packages.pinned):
            context = view.context(cid, purpose='reassessment')
            self.assertEqual({i['id'] for i in context['items'] if i['kind'] == 'studies'}, set(studies))
            for sid in studies:
                self.assertIn(cid, {i['id'] for i in view.context(sid)['items']})
                for level in (1, 2):
                    related = view.lookup(sid, level=level)['related']['claims']
                    self.assertEqual([i['id'] for i in related['items']], [cid])
            added, = view.recent(packages.repo)['added']
            self.assertEqual(added['envelope'], view.records['claims'][cid]['envelope'])
            self.assertEqual(added['worth'], report)
            self.assertEqual({s['id'] for s in added['studies']}, set(studies))
            self.assertTrue(studies.keys() <= set(added['added_in_window_ids']))

    @mock.patch.object(build_knowledge, 'ROOT', PROTOCOL_1_4)
    @mock.patch('scripts.query_knowledge.ROOT', PROTOCOL_1_4)
    def test_each_closure_uses_its_own_candidates_once(self):
        p = first()
        p['method_metadata']['external'] = {'question': 'external-question-9'}
        choices = decisions(p)
        choices['claims']['c2']['action'] = 'reject'
        del choices['connection_review']['c2']
        state = state_for(p)
        state.update(world_control.plan_admission(state, RUN, choices, PROTOCOL_1_4))
        admit_edition(state, following(p, second))
        packages = self.packages(state, scoped=True)
        index_pin = hashlib.sha256((packages.pinned_dir / HEADER).read_bytes()).hexdigest()
        scoped = ScopedResearch(packages.pinned_dir, packages.pin, index_pin)
        for view in (packages.inline, packages.pinned, scoped):
            result = view.research_state('external-question-9', repository='example/world',
                                         reference_pointer=POINTER, source_repo=packages.repo, complete=True)
            self.assertEqual([r['path'].split('/')[-1] for r in result['provenance']['receipts']], ['1.yaml', '2.yaml'])
            rejected, = result['rejected_deferred_findings']
            self.assertEqual(rejected['claims'], [p['claims'][1]])
        for view in (packages.inline, packages.pinned):
            ids = [a['id'] for entries in view.supplied_assessments.values() for a in entries]
            self.assertCountEqual(ids, [RUN + ref for ref in ('/1#c1', '/1#c3', '/2#c1', '/2#c2')])

    @mock.patch.object(build_knowledge, 'ROOT', PROTOCOL_1_4)
    @mock.patch('scripts.query_knowledge.ROOT', PROTOCOL_1_4)
    def test_external_question_selects_only_the_editions_that_named_it(self):
        p = first()
        p['method_metadata']['external'] = {'question': 'earlier'}
        choices = decisions(p)
        choices['claims']['c2']['action'] = 'reject'
        del choices['connection_review']['c2']
        state = state_for(p)
        state.update(world_control.plan_admission(state, RUN, choices, PROTOCOL_1_4))

        def update(q):
            q['method_metadata']['external']['question'] = 'later'
            q['claims'].pop(1)

        admit_edition(state, following(p, update))
        packages = self.packages(state, scoped=True)
        pin = hashlib.sha256((packages.pinned_dir / HEADER).read_bytes()).hexdigest()
        scoped = ScopedResearch(packages.pinned_dir, packages.pin, pin)
        for view in (packages.inline, packages.pinned, scoped):
            for ref, edition in [('earlier', 1), ('later', 2)]:
                result = view.research_state(ref, repository='example/world', reference_pointer=POINTER,
                                             source_repo=packages.repo, complete=True)
                submitted, = result['provenance']['submissions']
                self.assertEqual(submitted['path'], f'input-artefacts/editions/{RUN}/{edition}.json')
                receipt, = result['provenance']['receipts']
                self.assertTrue(receipt['path'].endswith(f'/{edition}.yaml'))
                self.assertEqual([r['claims'] for r in result['rejected_deferred_findings']],
                                 [[p['claims'][1]]] if edition == 1 else [])

    @mock.patch.object(build_knowledge, 'ROOT', PROTOCOL_1_4)
    @mock.patch('scripts.query_knowledge.ROOT', PROTOCOL_1_4)
    def test_external_question_links_follow_the_matching_editions(self):
        claims = first()['claims']
        state = {}
        sent = first()
        for i, ref in enumerate(('earlier', 'later', 'omitted'), 1):
            if i > 1:
                sent = following(sent, lambda q: None)
            sent['method_metadata']['external'] = {'question': ref}
            sent['claims'] = [claims[i - 1]]
            sent['questions'] = [] if i == 3 else [
                dict(id='q1', question='What changed?', claim_ids=[f'c{i}'])]
            admit_edition(state, sent)

        packages = self.packages(state, scoped=True)
        pin = hashlib.sha256((packages.pinned_dir / HEADER).read_bytes()).hexdigest()
        scoped = ScopedResearch(packages.pinned_dir, packages.pin, pin)
        for view in (packages.inline, packages.pinned, scoped):
            for i, ref in enumerate(('earlier', 'later', 'omitted'), 1):
                with self.subTest(view=type(view).__name__, ref=ref):
                    result = view.research_state(ref, repository='example/world', reference_pointer=POINTER,
                                                 source_repo=packages.repo, complete=True)
                    cid = world_control.canonical_id(RUN, 'claims', f'c{i}')
                    self.assertEqual([c['id'] for c in result['claims']], [cid])
                    self.assertEqual([q['claim_ids'] for q in result['questions']], [] if i == 3 else [[cid]])
                    self.assertEqual([r['path'].split('/')[-1] for r in result['provenance']['receipts']],
                                     [f'{i}.yaml'])
            qid = world_control.canonical_id(RUN, 'questions', 'q1')
            current = view.research_state(qid, repository='example/world', source_repo=packages.repo, complete=True)
            self.assertEqual([c['id'] for c in current['claims']], [world_control.canonical_id(RUN, 'claims', 'c2')])

    @mock.patch.object(build_knowledge, 'ROOT', PROTOCOL_1_4)
    @mock.patch('scripts.query_knowledge.ROOT', PROTOCOL_1_4)
    def test_external_lineage_follows_only_the_matching_inputs_even_without_accepted_claims(self):
        state = {}
        a, b = ('RUN-' + token * 32 for token in '23')
        for parent in (a, b):
            p = first()
            p['id'] = parent
            p['claims'] = [dict(p['claims'][0], statement=f'Finding from {parent}.')]
            admit_edition(state, p)
        child = first()
        editions = [('first', a), ('changed', a), ('removed', None), ('changed', b), ('latest', b)]
        for i, (ref, parent) in enumerate(editions):
            if i:
                child = following(child, lambda q: None)
            child['parent_run_id'] = parent
            child['method_metadata']['external'] = {'question': ref}
            state.update(state_for(child))
            given = decisions(child, 'accept' if ref == 'first' else 'reject')
            state.update(world_control.plan_admission(state, RUN, given, PROTOCOL_1_4))

        packages = self.packages(state, scoped=True)
        pin = hashlib.sha256((packages.pinned_dir / HEADER).read_bytes()).hexdigest()
        scoped = ScopedResearch(packages.pinned_dir, packages.pin, pin)
        for view in (packages.inline, packages.pinned, scoped):
            for ref, parents in (('first', {a}), ('changed', {a, b}), ('removed', set()), ('latest', {b})):
                with self.subTest(view=type(view).__name__, ref=ref):
                    result = view.research_state(ref, repository='example/world', reference_pointer=POINTER,
                                                 source_repo=packages.repo, complete=True)
                    self.assertEqual({s['id'] for s in result['provenance']['submissions']}, parents | {RUN})
                    coverage = result['review_coverage']['submissions']
                    self.assertEqual({s['submission_id'] for s in coverage if s['status'] == 'lineage_only'}, parents)
                    self.assertEqual(len(result['claims']), 3 if ref == 'first' else 0)

    @mock.patch.object(build_knowledge, 'ROOT', PROTOCOL_1_4)
    @mock.patch('scripts.query_knowledge.ROOT', PROTOCOL_1_4)
    def test_every_edition_of_a_run_is_pinned_by_its_input_hash(self):
        state = admit_edition({}, first())
        admit_edition(state, following(state[f'input-artefacts/{RUN}.json'], second))
        packages = self.packages(state)
        knowledge = json.loads((packages.pinned_dir / 'knowledge.json').read_bytes())
        manifest = json.loads((packages.pinned_dir / 'manifest.json').read_bytes())
        self.assertEqual(packages.inline.knowledge['format_version'], '1.4')
        self.assertEqual(knowledge['format_version'], '1.6')
        for number in (1, 2):
            path = f'input-artefacts/editions/{RUN}/{number}.json'
            self.assertEqual(knowledge['provenance'][path][PINNED]['sha256'], manifest['input_files'][path])
            self.assertEqual(packages.pinned.provenance_record(path), packages.inline.knowledge['provenance'][path])
        self.assert_same_reads(packages)

    def test_changes_compare_pinned_packages_by_their_pins(self):
        state = fixture()
        before = self.packages(state)
        later, _, _ = maintain(state, [comparison(ids(state, 'claims'))])
        after = self.packages(later)
        inline = after.inline.changes(before.inline_dir)
        pinned = after.pinned.changes(before.pinned_dir, before_manifest_sha256=before.pin)
        digests = (*before.digests, *after.digests)
        self.assertEqual(outcome(lambda: pinned, digests), outcome(lambda: inline, digests))
        self.assertTrue(inline['items'])
        with self.assertRaisesRegex(Invalid, 'pinned manifest digest'):
            after.pinned.changes(before.pinned_dir)
        # The command line passes the earlier package's pin.
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/query_knowledge.py'),
                                 '--package', str(after.pinned_dir), '--manifest-sha256', after.pin,
                                 'changes', '--before-package', str(before.pinned_dir),
                                 '--before-manifest-sha256', before.pin],
                                capture_output=True, check=True, cwd=ROOT)
        self.assertEqual(outcome(lambda: json.loads(result.stdout), digests), outcome(lambda: inline, digests))

    def test_the_command_line_keeps_a_callers_knowledge_constructor(self):
        # A downstream wrapper may replace Knowledge with a subclass of the original signature.
        packages = self.packages(admitted(proposal()))
        wrapper = '\n'.join([
            'import sys',
            'from scripts import query_knowledge as query',
            'class Wrapped(query.Knowledge):',
            '    def __init__(self, package, manifest_sha256=None):',
            '        super().__init__(package, manifest_sha256)',
            'query.Knowledge = Wrapped',
            'sys.argv[0] = "scripts/query_knowledge.py"',
            'raise SystemExit(query.main())',
        ])
        for package, pin in ((packages.pinned_dir, packages.pin), (packages.inline_dir, None)):
            args = ['--package', str(package), *(['--manifest-sha256', pin] if pin else []), 'research-state',
                    'external-question-9', '--repository', 'example/world', '--reference-pointer', POINTER,
                    '--source-repo', str(packages.repo), '--complete']
            result = subprocess.run([sys.executable, '-c', wrapper, *args], capture_output=True, cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            expected = packages.inline.research_state('external-question-9', repository='example/world',
                reference_pointer=POINTER, source_repo=packages.repo, complete=True)
            self.assertEqual(outcome(lambda: json.loads(result.stdout), packages.digests),
                             outcome(lambda: expected, packages.digests))

    def test_a_pinned_package_is_read_only_with_its_pin(self):
        packages = self.packages(admitted(proposal()))
        with self.assertRaisesRegex(Invalid, 'pinned manifest digest'):
            Knowledge(packages.pinned_dir)
        with self.assertRaisesRegex(Invalid, 'Pinned manifest hash does not match'):
            Knowledge(packages.pinned_dir, '0' * 64)

    def test_pinned_submission_reads_need_the_source_repository(self):
        p = proposal()
        packages = self.packages(admitted(p))
        detached = Knowledge(packages.pinned_dir, packages.pin)
        claim = next(iter(detached.records['claims']))
        self.assertEqual(outcome(lambda: detached.lookup(claim, level=1), packages.digests),
                         outcome(lambda: packages.inline.lookup(claim, level=1), packages.digests))
        with self.assertRaisesRegex(Invalid, 'source repository'):
            detached.lookup(claim, level=2)
        # The research-state source repository is enough for the runs it reads.
        self.assertEqual(outcome(lambda: detached.research_state(
            'external-question-9', repository='example/world', reference_pointer=POINTER,
            source_repo=packages.repo, complete=True), packages.digests),
            outcome(lambda: packages.inline.research_state(
                'external-question-9', repository='example/world', reference_pointer=POINTER,
                source_repo=packages.repo, complete=True), packages.digests))

    def test_a_pinned_submission_must_have_its_recorded_bytes(self):
        p = proposal()
        packages = self.packages(admitted(p))
        other = self.packages(admitted(proposal()))
        claim = next(iter(packages.inline.records['claims']))
        # Another repository without the pinned revision cannot stand in for it.
        stranger = Knowledge(packages.pinned_dir, packages.pin, source_repo=other.repo)
        with self.assertRaises(Invalid):
            stranger.lookup(claim, level=2)
        # A package whose reference disagrees with the manifest's input hash is refused.
        knowledge = json.loads((packages.pinned_dir / 'knowledge.json').read_bytes())
        knowledge['provenance'][f"input-artefacts/{p['id']}.json"][PINNED]['sha256'] = '0' * 64
        manifest = json.loads((packages.pinned_dir / 'manifest.json').read_bytes())
        changed = json_bytes(knowledge)
        manifest['artifacts']['knowledge.json'] = {'sha256': hashlib.sha256(changed).hexdigest(), 'bytes': len(changed)}
        (packages.pinned_dir / 'knowledge.json').write_bytes(changed)
        (packages.pinned_dir / 'manifest.json').write_bytes(json_bytes(manifest))
        pin = hashlib.sha256(json_bytes(manifest)).hexdigest()
        with self.assertRaisesRegex(Invalid, 'disagrees with the input-tree manifest'):
            Knowledge(packages.pinned_dir, pin, source_repo=packages.repo)

    def test_reference_pointers_are_checked_and_only_for_pinned_packages(self):
        packages = self.packages(admitted(proposal()))
        with self.assertRaisesRegex(Invalid, 'Invalid submission reference pointer'):
            compile_revision(packages.repo, 'HEAD', provenance='pinned', reference_pointers=('no-slash',))
        with self.assertRaisesRegex(Invalid, 'only for a pinned package'):
            compile_revision(packages.repo, 'HEAD', reference_pointers=(POINTER,))
        with self.assertRaisesRegex(Invalid, 'inline or pinned'):
            compile_revision(packages.repo, 'HEAD', provenance='other')

    def test_inline_packages_are_unchanged_by_default(self):
        packages = self.packages(admitted(proposal()))
        self.assertEqual(compile_revision(packages.repo, 'HEAD'),
                         compile_revision(packages.repo, 'HEAD', provenance='inline'))
        knowledge = json.loads((packages.inline_dir / 'knowledge.json').read_bytes())
        self.assertNotIn('pinned', knowledge)
        self.assertFalse(any(PINNED in record for record in knowledge['provenance'].values()))


if __name__ == '__main__':
    unittest.main()
