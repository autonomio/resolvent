#!/usr/bin/env python3
"""Prepare a bounded maintenance workset; never invent connections or change claims."""
from __future__ import annotations
import argparse
import json
import subprocess
import sys
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
import yaml
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.editions import transfers
from scripts.signal_contract import metadata_instant
from scripts.model import DATA_ROOTS, Invalid, admission_closures, indexes, load_state, receipt_ref


def recent_workset(root: Path, hours: int = 24, now: datetime | None = None) -> dict | None:
    """Exactly the claims added in the recent window.

    Nothing added, or a recent pass already completed for the same UTC date (its nightly
    brief holds that date), means no workset.
    """
    from scripts.nightly_brief import brief_date, recent_pass
    from scripts.recent_additions import WINDOW_FIELDS, selection
    if subprocess.check_output(['git','-C',str(root),'status','--porcelain','--',*DATA_ROOTS],text=True).strip():
        raise Invalid('Commit the world data before preparing a recent workset')
    idx = indexes(load_state(root))
    maintenance = idx.get('maintenance', {}).values()
    span, added = selection(root, 'HEAD', maintenance, hours=hours, at=now)
    added = sorted(value for value in added if value.startswith('C-'))
    record = {'schema_version':'1.3','id':'M-'+uuid.uuid4().hex,'status':'pending','base_commit':span['to_revision'],
              'created_at':span['at'],'claim_ids':added,'reviewed_claim_ids':[],'touched_files':[], 'findings':[],
              'deferred':[], 'no_change_reason':None, 'window':{key: span[key] for key in WINDOW_FIELDS}}
    if not added or any(recent_pass(other) and brief_date(other) == brief_date(record) for other in maintenance):
        return None
    return record


def awaiting_reassessment(state: dict) -> dict[str, str]:
    """Claims an admission held at medium because their worth fell below 1.8, with why, until maintenance reviews them
    or a later reassessment replaces the admission's; and claims recorded at low that the current worth rules put
    below 1.8, which count as medium until a reassessment changes their grade."""
    from scripts.model_operations import current_assessments, operation_records
    current = current_assessments(operation_records(state))
    idx = indexes(state)
    maintenance = [m for m in idx.get('maintenance', {}).values() if m['status'] == 'completed']
    waiting: dict[str, str] = {}
    for closure in admission_closures(idx):
        for item in closure.get('worth_reassessments', []):
            claim_id = item['claim_id']
            reviewed = reviewed_after(maintenance, claim_id, closure)
            operation = item['operation_id']
            expected = receipt_ref(closure) + '#' + operation if operation else None
            if current.get(claim_id) == expected and not reviewed:
                waiting[claim_id] = (f"{claim_id}: held at medium because run {item['submission_id']} edition "
                                     f"{item['edition']} put its studies at a worth of {item['worth']['decimal']}; "
                                     'reassess its uncertainty')
    from scripts.studies import held_low
    for claim_id, held in held_low(idx.get('claims', {}), idx.get('studies', {})).items():
        waiting.setdefault(claim_id, f"{claim_id}: recorded at low, but under the current worth rules its studies are "
                                     f"worth {held['worth']['decimal']}; it counts as medium until reassessed")
    return waiting


def reviewed_after(maintenance: list[dict], claim_id: str, closure: dict) -> bool:
    """A pass can clear work only for an edition it saw and a claim it reviewed."""
    ref = receipt_ref(closure)
    return any(ref in m.get('reviewed_editions', ()) and claim_id in m['reviewed_claim_ids']
               and created_after(m, closure) for m in maintenance)


def created_after(record: dict, closure: dict) -> bool:
    """Check whether maintenance followed the admission."""
    closed = instant(closure['completed_at'])
    return closed is not None and (instant(record['created_at']) or closed) > closed


def instant(value: str) -> datetime | None:
    """An RFC 3339 time as an instant; one without an offset is read as UTC, as Resolvent writes its times. A value
    that is not a time gives None, so nothing is cleared on it."""
    if not isinstance(value, str):
        return None
    for candidate in (value, value + 'Z'):
        try:
            return metadata_instant(candidate)
        except ValueError:
            continue
    return None


def awaiting_recheck(state: dict) -> dict[str, str]:
    """Claims a later edition released while they keep other runs' evidence, existing claims that a changed candidate
    joined as the replacement of a released claim, and claims using a released claim as a premise, with why, until a
    completed maintenance pass created after that edition reviews them."""
    idx = indexes(state)
    maintenance = [m for m in idx.get('maintenance', {}).values() if m['status'] == 'completed']
    waiting: dict[str, str] = {}
    for closure, cid, why in rechecks(idx):
        if not reviewed_after(maintenance, cid, closure):
            waiting.setdefault(cid, why)
    return waiting


def reviewed_editions(idx: dict, record: dict) -> list[str]:
    """Identify the editions whose follow-up work this pass reviews."""
    reviewed = set(record['reviewed_claim_ids'])
    refs = {receipt_ref(c) for c, cid, _ in rechecks(idx) if cid in reviewed and created_after(record, c)}
    for ref, closure in idx.get('edition_closure', {}).items():
        if any(item['claim_id'] in reviewed for item in closure.get('worth_reassessments', [])) and created_after(record, closure):
            refs.add(ref)
    return sorted(refs)


def rechecks(idx: dict) -> Iterator[tuple[dict, str, str]]:
    """Yield the closure, affected claim and reason for each recheck."""
    for closure in idx.get('edition_closure', {}).values():
        previous = idx['edition_closure'].get(f"{closure['id']}/{closure['edition'] - 1}", {})
        moved = transfers(previous, closure['claim_dispositions'])
        for cid in closure.get('answer_rechecks', []):
            yield closure, cid, f"{cid}: review answers that lost evidence in run {closure['submission_id']} edition {closure['edition']}"
        for release in closure.get('releases', []):
            what = (f"run {closure['submission_id']} edition {closure['edition']} "
                    + ('withdrew' if release['withdrawn'] else 'no longer supports') + f" {release['claim_id']}")
            found = [] if release['withdrawn'] else [(release['claim_id'], f"{release['claim_id']}: {what}; its evidence and worth changed, so reassess its grade")]
            found += [(cid, f'{cid}: {what}, which it uses as a premise; recheck it') for cid in release['dependents']]
            for cid, why in found:
                yield closure, cid, why
        for cid in sorted({cid for destinations in moved.values() for cid in destinations}):
            yield closure, cid, (f"{cid}: gained run {closure['submission_id']} edition {closure['edition']}'s "
                                 'evidence; reassess its grade')


def workset(root: Path, limit: int = 40) -> dict | None:
    if limit < 2:
        raise ValueError('Maintenance workset limit must be at least 2')
    state = load_state(root)
    idx = indexes(state)
    claims = idx.get('claims', {})
    active = sorted(cid for cid, c in claims.items() if c['state'] == 'active')
    waiting = {cid: why for cid, why in {**awaiting_recheck(state), **awaiting_reassessment(state)}.items()
               if cid in active}
    if not active:
        return None
    reviewed = set()
    for record in idx.get('maintenance', {}).values():
        if record['status'] == 'completed':
            reviewed.update(record['reviewed_claim_ids'])
    never_reviewed = [cid for cid in active if cid not in reviewed]
    # Half prioritizes never-reviewed claims, half rotates through the entire model.
    # This reaches disconnected old regions instead of only following existing edges.
    # Targeted and recent worksets count as coverage but do not advance the rotation.
    completed_runs = sum(1 for record in idx.get('maintenance', {}).values()
                         if record['status'] == 'completed' and not record.get('trigger') and 'window' not in record)
    start = (completed_runs * max(1, limit // 2)) % len(active)
    rotating = active[start:] + active[:start]
    selected = list(dict.fromkeys(list(waiting)[:limit] + never_reviewed[:limit // 2] + rotating[:limit // 2]))[:limit]
    selected += [cid for cid in rotating if cid not in selected][:max(0, limit-len(selected))]
    commit = subprocess.check_output(['git','-C',str(root),'rev-parse','HEAD'], text=True).strip()
    return {'schema_version':'1.0','id':'M-'+uuid.uuid4().hex,'status':'pending','base_commit':commit,
            'created_at':datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
            'claim_ids':selected,'reviewed_claim_ids':[],'touched_files':[],
            'findings':[why for cid, why in waiting.items() if cid in selected], 'deferred':[], 'no_change_reason':None}


def main() -> int:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path('.'))
    parser.add_argument('--limit',type=int,default=40)
    parser.add_argument('--write',action='store_true')
    parser.add_argument('--recent',action='store_true',help='Select exactly the claims added in the recent window')
    parser.add_argument('--hours',type=int,default=24,help='Recent window when no recent workset has completed')
    args=parser.parse_args()
    result=recent_workset(args.root,args.hours) if args.recent else workset(args.root,args.limit)
    if result is None:
        print('No recent workset: no claims were added in the window, or a recent pass for this date has completed.'
              if args.recent else 'Empty world model: no maintenance PR needed.')
    elif args.write:
        p=args.root/'maintenance'/f"{result['id']}.yaml"
        p.parent.mkdir(exist_ok=True)
        p.write_text(yaml.safe_dump(result, sort_keys=False))
        print(p.as_posix())
    else:
        print(json.dumps(result,indent=2))
    return 0

if __name__=='__main__':
    raise SystemExit(main())
