"""Replay the admission writer on the trusted base and compare its outputs with the proposed records."""
from __future__ import annotations

from scripts.model import Invalid, digest, fail, family
from scripts.world_control import admission_changes


def decisions(closure: dict) -> dict:
    if 'admission_decisions' in closure:
        given = closure['admission_decisions']
        fail(digest(given) == closure.get('model_decisions_sha256'),
             f"{closure['id']}: the admission decisions do not match their digest")
        return given
    fail(closure['schema_version'] == '1.0' and 'model_decisions_sha256' not in closure,
         f"{closure['id']}: the original admission decisions are missing")
    actions = {'created': 'accept', 'merged': 'merge', 'rejected': 'reject', 'deferred': 'defer'}
    claims = {}
    for item in closure['claim_dispositions']:
        action = actions[item['disposition']]
        decision = {'action': action, 'reason': item['reason']}
        if action == 'merge':
            decision['target'] = item['claim_id']
        claims[item['candidate_id']] = decision
    reviews = {r['candidate_id']: {k: v for k, v in r.items() if k != 'candidate_id'}
               for r in closure['connection_review']}
    return {'claims': claims, 'connection_review': reviews, 'follow_up_gaps': closure['follow_up_gaps']}


def difference(expected, actual) -> str:
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(expected.keys() | actual.keys()):
            if key not in expected or key not in actual:
                return '/' + key
            if expected[key] != actual[key]:
                return '/' + key + difference(expected[key], actual[key])
    if isinstance(expected, list) and isinstance(actual, list):
        for i, (left, right) in enumerate(zip(expected, actual)):
            if left != right:
                return f'/{i}' + difference(left, right)
    return ''


def check_admissions(old: dict, current: dict, changed: set[str]) -> None:
    closures = [current[path] for path in changed if family(path) == 'closure' and current[path] != old.get(path)]
    if not closures:
        return
    state = dict(old)
    written = set()
    for closure in sorted(closures, key=lambda c: (c['completed_at'], c['id'])):
        run = closure['submission_id']
        for path in changed:
            if family(path) in ('submission', 'edition') and current[path]['id'] == run:
                state[path] = current[path]
        try:
            made = admission_changes(state, run, decisions(closure))
        except (KeyError, TypeError, AttributeError, IndexError, ValueError) as error:
            raise Invalid(f'{run}: cannot replay admission decisions: {error}') from error
        for path, record in made.items():
            if family(path) in ('closure', 'edition_closure'):
                record['completed_at'] = closure['completed_at']
        state.update(made)
        written.update(made)
    for path in sorted(written):
        expected, actual = state[path], current.get(path)
        if expected != actual:
            raise Invalid(f'{path} differs from admission at {difference(expected, actual) or "/"}')
