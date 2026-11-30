"""Review complete duplicate groups and bind decisions to their typed contents."""

from collections import Counter
from hashlib import sha256
import json
import re

import polars as pl
import polars.selectors as cs

from .limits import MAX_PROCESSING_BYTES, ProcessingLimit
from .serialization import browser_json_data
from .temporal_values import present_temporals

_SHA256 = re.compile(r'[a-f0-9]{64}')
_REASON_LIMIT = 1000


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _groups(frame, keys):
    available = set(frame.columns)
    if (not isinstance(keys, (list, tuple)) or not keys or
            any(not isinstance(key, str) or key not in available for key in keys) or len(set(keys)) != len(keys)):
        raise ValueError('Choose distinct duplicate review key fields.')
    key_rows = frame.select(pl.struct(cs.by_name(*keys)).alias('duplicate_key')).with_row_index('position')
    return (key_rows.filter(pl.col('duplicate_key').is_duplicated())
            .group_by('duplicate_key', maintain_order=True).agg('position').get_column('position'))


def _fingerprints(frame, positions, seed, check_cancel):
    hashes = []
    for start in range(0, len(positions), 128):
        if check_cancel is not None:
            check_cancel()
        chunk = frame[positions.slice(start, 128).to_list()]
        rows = present_temporals(chunk, nested=True, duration=True, all_durations=True)
        for row in rows.iter_rows(named=True):
            digest = seed.copy()
            digest.update(_encode(browser_json_data(row)))
            hashes.append(digest.hexdigest())
    return hashes


def _seed(frame):
    if any(dtype == pl.Object for dtype in frame.schema.values()):
        raise ValueError('Duplicate review requires serializable table fields.')
    schema = sorted((name, str(dtype)) for name, dtype in frame.schema.items())
    return sha256(_encode(['datakit.duplicate-row.v1', schema]) + b'\n')


def _group_digest(keys, hashes):
    # The multiset includes repeated occurrences of identical records.
    return sha256(_encode(['datakit.duplicate-group.v1', sorted(keys), sorted(hashes)])).hexdigest()


def review_duplicate_group(frame, keys, *, group=0, offset=0, limit=8, check_cancel=None):
    """Return one group and candidate fingerprints with one-based input record positions."""
    if any(type(value) is not int or value < 0 for value in (group, offset)) or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('Choose a valid duplicate review page.')
    if frame.estimated_size() > MAX_PROCESSING_BYTES:
        raise ProcessingLimit('Duplicate review exceeds the processing size limit. Use a smaller input.')
    groups = _groups(frame, keys)
    if not len(groups) and not group:
        return {'total_groups': 0, 'group': None}
    if group >= len(groups):
        raise ValueError('The selected duplicate group is out of range.')
    positions = groups[group]
    hashes = _fingerprints(frame, positions, _seed(frame), check_cancel)
    counts = Counter(hashes)
    seen = Counter()
    candidates = []
    for index, digest in enumerate(hashes):
        seen[digest] += 1
        if offset <= index < offset + limit:
            candidates.append({'record': positions[index] + 1, 'row_sha256': digest,
                               'occurrence': seen[digest], 'identical_count': counts[digest]})
    return {'total_groups': len(groups), 'group': {
        'group_sha256': _group_digest(keys, hashes), 'candidate_count': len(hashes), 'first_record': positions[0] + 1,
        'candidates': candidates,
    }}


def _reviewed_groups(frame, keys, decisions, check_cancel, *, require_occurrence=False):
    if not isinstance(decisions, list):
        raise ValueError('Provide a list of duplicate review decisions.')
    remaining = {}
    for decision in decisions:
        if (not isinstance(decision, dict) or not all(isinstance(decision.get(name), str) and _SHA256.fullmatch(decision[name])
                for name in ('group_sha256', 'keep_sha256'))):
            raise ValueError('Every duplicate decision needs valid group and retained record fingerprints.')
        reason = decision.get('reason')
        if not isinstance(reason, str) or not reason.strip() or len(reason) > _REASON_LIMIT:
            raise ValueError('Every duplicate decision needs a reason of 1 to 1000 characters.')
        if require_occurrence:
            if type(decision.get('keep_occurrence')) is not int or decision['keep_occurrence'] < 1:
                raise ValueError('Every duplicate decision needs a positive identical-record occurrence.')
        elif 'keep_occurrence' in decision:
            raise ValueError('Use reviewed_occurrence for decisions that select an identical-record occurrence.')
        group_digest = decision['group_sha256']
        if group_digest in remaining:
            raise ValueError('Provide only one decision per duplicate group.')
        remaining[group_digest] = decision

    seed = _seed(frame)
    for positions in _groups(frame, keys):
        hashes = _fingerprints(frame, positions, seed, check_cancel)
        group_digest = _group_digest(keys, hashes)
        decision = remaining.pop(group_digest, None)
        if decision is None:
            raise ValueError(f'Duplicate candidates at input record {positions[0] + 1} need review.')
        matching = [index for index, digest in enumerate(hashes) if digest == decision['keep_sha256']]
        occurrence = decision['keep_occurrence'] if require_occurrence else 1
        if occurrence > len(matching):
            raise ValueError(f'The approved duplicate occurrence at input record {positions[0] + 1} is no longer present.')
        keep = matching[occurrence - 1]
        yield positions, hashes, keep, decision, group_digest
    if remaining:
        raise ValueError('Some approved duplicate groups are no longer present. Review the current input.')


def reviewed_removals(frame, keys, decisions, check_cancel, *, require_occurrence=False):
    removed = []
    examples = []
    for positions, hashes, keep, decision, group_digest in _reviewed_groups(
        frame, keys, decisions, check_cancel, require_occurrence=require_occurrence,
    ):
        removed.extend(position for index, position in enumerate(positions) if index != keep)
        if len(examples) < 5:
            selected = frame.slice(positions[keep], 1).select(cs.by_name(*keys))
            examples.append({'record': positions[keep] + 1, 'group_sha256': group_digest,
                             'key': present_temporals(selected, nested=True, duration=True, all_durations=True).row(0, named=True),
                             'keep_sha256': decision['keep_sha256'], 'reason': decision['reason']})
    return removed, {'reviewed_groups': len(decisions), 'retained_examples': examples}


def iter_reviewed_records(frame, keys, decisions, check_cancel, *, require_occurrence=False):
    """Explain every retained or removed candidate against the exact reviewed input."""
    for positions, hashes, keep, decision, group_digest in _reviewed_groups(
        frame, keys, decisions, check_cancel, require_occurrence=require_occurrence,
    ):
        selected = frame.slice(positions[keep], 1).select(cs.by_name(*keys))
        key = present_temporals(selected, nested=True, duration=True, all_durations=True).row(0, named=True)
        for index, position in enumerate(positions):
            if check_cancel is not None:
                check_cancel()
            yield {'group_sha256': group_digest, 'key': key, 'input_record': position + 1,
                   'row_sha256': hashes[index], 'decision': 'keep' if index == keep else 'remove',
                   'reason': decision['reason']}
