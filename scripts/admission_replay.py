"""Replay the admission writer on the trusted base and compare its outputs with the proposed records."""
from __future__ import annotations

from pathlib import Path

from scripts.model import (Invalid, admitted_input_path, digest, fail, family, indexes, validate_state,
                           validate_submission)
from scripts.signal_contract import metadata_instant
from scripts.world_control import admission_changes


def decisions(closure: dict) -> dict:
    """Read the original decisions or reconstruct them from a legacy closure."""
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


def difference(expected: object, actual: object) -> str:
    """Locate the first difference between two admission records."""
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


def check_admissions(old: dict, current: dict, changed: set[str], policy_root: Path | None = None) -> None:
    """Check each input against its predecessors and validate intermediate states before later writes replace them.
    The compiler already validates the final state.
    """
    closures = [current[path] for path in changed if family(path) == 'closure' and current[path] != old.get(path)]
    state = dict(old)
    written: set[str] = set()
    try:
        closures.sort(key=lambda c: (metadata_instant(c['completed_at']), c['id']))
    except ValueError as error:
        raise Invalid('Invalid admission completion time') from error
    maintenance = any(family(path) == 'maintenance' for path in changed)
    for index, closure in enumerate(closures):
        run = closure['submission_id']
        for path in {f'input-artefacts/{run}.json', admitted_input_path(closure)}:
            fail(path in current, f'{run}: missing input for admission')
            state[path] = current[path]
        prior = indexes(state)
        validate_submission(prior['submission'][run], prior.get('claims', {}), prior.get('sources', {}))
        try:
            made = admission_changes(state, run, decisions(closure), closure['completed_at'])
        except (KeyError, TypeError, AttributeError, IndexError, ValueError) as error:
            raise Invalid(f'{run}: cannot replay admission decisions: {error}') from error
        state.update(made)
        written.update(made)
        if index + 1 < len(closures) or maintenance:
            validate_state(state, policy_root or Path(__file__).resolve().parents[1])
    check_maintenance_writes(old, current, changed - written)
    for path in sorted(written):
        expected, actual = state[path], current.get(path)
        if digest(expected, stream=True) != digest(actual, stream=True):
            raise Invalid(f"{path} differs from admission at {difference(expected, actual) or '/'}")


def check_maintenance_writes(old: dict, current: dict, outside: set[str]) -> None:
    """Protect edition records even when a change has no new admission to replay."""
    def fixed(record: dict) -> dict:
        return {k: v for k, v in record.items() if k not in ('uncertainty', 'answers')}

    support = {path for path in outside if family(path) in ('sources', 'evidence')}
    if support:
        for path, receipt in old.items():
            if family(path) == 'edition_closure':
                fail(support.isdisjoint(receipt['touched_files']), 'Only admission can change an edition’s support')
    for path in outside:
        kind = family(path)
        fail(kind != 'edition_closure', f'{path}: only admission can archive a closure')
        fail(kind != 'studies', f'{path}: only admission can write study records')
        if kind == 'claims':
            before, after = old.get(path, {}), current[path]
            fields = {'envelope', 'edition', 'history', 'replaces', 'replaced_by', 'admission_uncertainty'}
            if fields.intersection(before) or fields.intersection(after):
                fail(digest(fixed(before)) == digest(fixed(after)),
                     f'{path}: only admission can change an edition’s claim beyond its grade and answers')
