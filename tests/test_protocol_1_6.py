"""Protocol 1.6: an outcome's scale range, a confidence level's span, reported values and the span forms a statement
commonly writes."""
from __future__ import annotations

import unittest

from test_claim_envelope import envelope, errors, submission
from test_editions import admit, claim, following
from test_model import ROOT, state_for
from test_protocol_1_5 import assertion, compared, estimate, spanned, stated

from scripts.model import keeps_editions, validate_state


class VersionTests(unittest.TestCase):
    def test_a_1_5_submission_validates_unchanged_under_1_6(self):
        for p in (submission(), submission(envelope=envelope()), stated(),
                  stated(value=compared(), test={'comparison': '>', 'value': spanned('0.05')})):
            with self.subTest(p=p['claims'][0].get('envelope')):
                p['schema_version'] = '1.6'
                self.assertEqual(errors(p), [])

    def test_a_1_5_submission_admits_unchanged_under_1_6(self):
        for p in (stated(), stated(value=compared(), test={'comparison': '>', 'value': spanned('0.05')})):
            with self.subTest(p=p['claims'][0]['envelope']['assertion']):
                p['schema_version'] = '1.6'
                validate_state(state_for(p), ROOT)

    def test_1_6_keeps_editions_like_1_5(self):
        self.assertTrue(keeps_editions({'schema_version': '1.6'}))

    def test_a_1_6_edition_of_a_1_5_claim_that_changes_nothing_else_is_a_new_edition_of_the_same_claim(self):
        p = stated()
        s = admit({}, p)
        before = claim(s, p['id'], 'c1')

        def risen(q):
            q['schema_version'] = '1.6'
        admit(s, following(p, risen))
        validate_state(s, ROOT, True)
        after = claim(s, p['id'], 'c1')
        self.assertEqual(after['id'], before['id'])
        self.assertEqual(after['edition'], {'submission_id': p['id'], 'number': 2})
        self.assertEqual(after['envelope']['assertion']['value']['estimate'], estimate())

    def test_a_1_5_edition_may_follow_a_1_6_edition(self):
        p = stated('1.6')
        s = admit({}, p)

        def fallen(q):
            q['schema_version'] = '1.5'
            q['claims'][0]['envelope']['assertion'] = assertion(value=compared())
        admit(s, following(p, fallen))
        validate_state(s, ROOT, True)
        self.assertNotIn('estimate', claim(s, p['id'], 'c1')['envelope']['assertion']['value'])


if __name__ == '__main__':
    unittest.main()
