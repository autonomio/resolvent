"""Contract for the optional reader, independent of Git and package compilation."""
import json
import unittest

from scripts.claim_reader import ClaimReader, inverted_index


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.rows = {str(i): dict(statement=f'Key {i} résumé ' + 'ä' * 240, state='active') for i in range(1200)}
        self.rows['2']['state'] = 'retired'
        self.rows['3']['state'] = 'withdrawn'
        self.reads = []

        def load(key):
            self.reads.append(key)
            return dict(id=key, detail='🍂\n"\\' * 1000)

        self.reader = ClaimReader('revision', self.rows, [('1', 'dependency', '2', 'edge')], load)

    def test_find_pages_are_ordered_complete_and_bounded(self):
        seen, offset = [], 0
        while offset is not None:
            page = self.reader.read('find', 'RÉSUMÉ 1199', offset=offset, max_bytes=4096)
            self.assertLessEqual(len(json.dumps(page, ensure_ascii=False).encode()), 4096)
            self.assertEqual(page['revision'], 'revision')
            seen.extend(item['id'] for item in page['items'])
            offset = page['next_offset']
        self.assertEqual(seen[0], '1199')
        self.assertEqual(len(seen), 1198)
        self.assertEqual(set(seen), set(self.rows) - {'2', '3'})
        self.assertEqual(self.reads, [])

    def test_explicit_history_and_both_directions(self):
        self.assertEqual(self.reader.read('expand', '1')['items'], [])
        for seed, direction in [('1', 'outgoing'), ('2', 'incoming')]:
            item, = self.reader.read('expand', seed, include_retired=True)['items']
            self.assertEqual((item['relation'], item['direction'], item['via']), ('dependency', direction, 'edge'))
        with self.assertRaises(ValueError):
            self.reader.read('inspect', '2')
        with self.assertRaises(ValueError):
            self.reader.read('inspect', '3', include_retired=True)
        self.assertEqual(self.reads, [])

    def test_inspect_round_trips_escaped_unicode_across_pages(self):
        parts, offset = [], 0
        while offset is not None:
            page = self.reader.read('inspect', '2', include_retired=True, offset=offset, max_bytes=1024)
            self.assertEqual(page['state'], 'retired')
            self.assertLessEqual(len(json.dumps(page, ensure_ascii=False).encode()), 1024)
            parts.append(page['text'])
            offset = page['next_offset']
        self.assertGreater(len(parts), 1)
        self.assertEqual(json.loads(''.join(parts)), self.reader.load('2'))

    def test_bounds_and_unknown_ids_fail_closed(self):
        for kwargs in (dict(limit=0), dict(offset=-1), dict(max_bytes=32769), dict(limit=True),
                       dict(include_retired=1), dict(max_bytes=1)):
            with self.assertRaises(ValueError):
                self.reader.read('find', '', **kwargs)
        for op, query in [('find', 'x' * 40000), ('expand', 'other'), ('inspect', 'other'), ('write', '1')]:
            with self.assertRaises(ValueError):
                self.reader.read(op, query)
        self.assertEqual(self.reads, [])
        with self.assertRaises(ValueError):
            ClaimReader('revision', self.rows, [('1', 'dependency', 'other', 'edge')], None)

    def test_index_matches_scan_for_all_pages_and_states(self):
        postings = inverted_index(self.rows)
        indexed = ClaimReader('revision', self.rows, (), self.reader.load, postings=postings)
        for history in (False, True):
            for query in ('', 'RÉSUMÉ 1199 résumé 2', '3', '2', 'missing', 'key'):
                for offset in (0, 3, 1196, 1250):
                    args = dict(offset=offset, include_retired=history, max_bytes=2048)
                    self.assertEqual(self.reader.read('find', query, **args),
                                     indexed.read('find', query, **args))
        self.assertEqual(self.reads, [])

    def test_lazy_store_only_resolves_the_selected_page(self):
        class Lazy(dict):
            def items(self):
                raise AssertionError('No scan')

            def get(self, key):
                if key not in ('1', '2'):
                    raise AssertionError('Not requested')
                return super().get(key)

        reader = ClaimReader('revision', Lazy(self.rows), (), self.reader.load,
                             postings=inverted_index(self.rows), state=lambda k: self.rows[k]['state'],
                             neighbors=lambda key: [('2', 'dependency', 'outgoing', 'edge')])
        self.assertEqual(reader.read('find', '1 KEY', limit=1)['items'][0]['id'], '1')
        for history in (False, True):
            args = dict(include_retired=history)
            for op in ('expand', 'inspect'):
                self.assertEqual(self.reader.read(op, '1', **args), reader.read(op, '1', **args))
        bad = ClaimReader('revision', self.rows, (), self.reader.load, postings=lambda *_: ['3'])
        with self.assertRaisesRegex(ValueError, 'outside'):
            bad.read('find', '3', include_retired=True)
        with self.assertRaisesRegex(ValueError, 'either'):
            ClaimReader('r', self.rows, [('1', 'p', '2', 'id')], None, neighbors=lambda _: [])

    def test_bad_off_page_ids_cannot_inflate_totals(self):
        for hidden in ('2', '3', 'not-in-scope'):
            reader = ClaimReader('revision', self.rows, (), self.reader.load,
                                 postings=lambda *_: ['1', hidden])
            for offset in (0, 100):
                with self.assertRaisesRegex(ValueError, 'outside'):
                    reader.read('find', 'key', offset=offset, limit=1)
        self.assertEqual(self.reads, [])
