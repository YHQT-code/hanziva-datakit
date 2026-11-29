"""Portable, content-addressed history for reproducing a derived table."""

from collections import Counter
from hashlib import sha256
import json
import re

from .files import read_file
from .limits import MAX_COMPARISON_RECEIPT_BYTES, MAX_PROCESSING_BYTES, ProcessingLimit
from .pipeline import run_pipeline

_SOURCE_FORMATS = {'csv', 'tsv', 'xlsx', 'json', 'jsonl', 'parquet', 'sqlite'}
_IMPORT_OPTIONS = {'selection', 'encoding', 'delimiter', 'infer_types', 'column_types', 'text_columns', 'json_text_columns'}
_PIPELINE_OPTIONS = {'version', 'rules', 'weights', 'profile', 'minimum_score', 'output'}
_SHA256 = re.compile(r'[a-fA-F0-9]{64}')


def source_spec(provenance):
    if not isinstance(provenance, dict):
        return None
    digest, kind = provenance.get('sha256'), provenance.get('format')
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest) or not isinstance(kind, str) or kind not in _SOURCE_FORMATS:
        return None
    name = provenance.get('name')
    return {'name': name if isinstance(name, str) and name else f'source.{kind}',
            'sha256': digest.lower(), 'format': kind,
            'options': {key: provenance[key] for key in _IMPORT_OPTIONS if key in provenance}}


def _node_bytes(node):
    return json.dumps(node, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _add_node(nodes, node):
    identifier = sha256(_node_bytes(node)).hexdigest()
    nodes.setdefault(identifier, {'id': identifier, **node})
    return identifier


def _secondary_id(step):
    return step.get('other_id') or step.get('other')


def recorded_replay_options(config):
    return {key: config[key] for key in _PIPELINE_OPTIONS if key in config}


def history_branch(history):
    """Build one branch from ordered version steps, including retired metadata."""
    nodes = {}
    root = None
    try:
        for position, version in enumerate(history):
            if position != version['position']:
                return None
            step = json.loads(version['step'])
            if position == 0:
                source = source_spec(step.get('source'))
                if step.get('op') != 'import' or source is None:
                    return None
                root = _add_node(nodes, {'kind': 'source', 'source': source})
                continue
            metadata = step.pop('_replay', {})
            step.pop('task_id', None)
            step.pop('result_revision', None)
            if step.get('op') == 'pipeline' and 'options' not in metadata:
                return None
            steps = step['steps'] if step.get('op') == 'pipeline' else [step]
            if not isinstance(steps, list) or any(not isinstance(item, dict) or not isinstance(item.get('op'), str) for item in steps):
                return None
            bindings = {}
            for item in steps:
                if item['op'] in {'join', 'append'}:
                    binding = _secondary_id(item)
                    branch = metadata.get('secondary', {}).get(binding)
                    if branch is None:
                        return None
                    bindings[binding] = branch['root']
                    nodes.update((node['id'], node) for node in branch['nodes'])
            root = _add_node(nodes, {'kind': 'transform', 'input': root, 'steps': steps,
                                     'bindings': bindings, 'options': metadata.get('options', {})})
        branch = {'root': root, 'nodes': list(nodes.values())}
        if root is not None and len(_node_bytes(branch)) <= MAX_COMPARISON_RECEIPT_BYTES:
            return branch
    except (ValueError, TypeError, KeyError, AttributeError):
        # A historical step without a complete recipe must stay unverifiable.
        return None
    return None


def comparison_plan(branches):
    if any(branch is None for branch in branches.values()):
        return None
    nodes = {node['id']: node for branch in branches.values() for node in branch['nodes']}
    return {'schema_version': 1, 'inputs': {side: branch['root'] for side, branch in branches.items()},
            'nodes': list(nodes.values())}


def original_plan(references):
    by_side = {item['side']: item for item in references if isinstance(item, dict) and item.get('side') in ('old', 'new')}
    if set(by_side) != {'old', 'new'} or len(references) != 2:
        raise ValueError('The receipt is missing original input provenance.')
    nodes = {}
    roots = {}
    for side in ('old', 'new'):
        reference = by_side[side]
        source = source_spec(reference.get('import_source'))
        if type(reference.get('snapshot_position')) is not int or reference['snapshot_position'] != 0 or source is None:
            raise ValueError('Reproduction requires two original import snapshots with recorded provenance.')
        roots[side] = _add_node(nodes, {'kind': 'source', 'source': source})
    return {'schema_version': 1, 'inputs': roots, 'nodes': list(nodes.values())}


def validated_plan(plan):
    """Check ordered dependencies, node identity and the source manifest."""
    invalid = 'The comparison replay plan is incomplete or invalid.'
    if not isinstance(plan, dict) or type(plan.get('schema_version')) is not int or plan['schema_version'] != 1:
        raise ValueError(invalid)
    inputs, entries = plan.get('inputs'), plan.get('nodes')
    if not isinstance(inputs, dict) or set(inputs) != {'old', 'new'} or not isinstance(entries, list):
        raise ValueError(invalid)
    if len(_node_bytes(plan)) > MAX_COMPARISON_RECEIPT_BYTES:
        raise ValueError('The comparison replay plan exceeds the receipt size limit.')
    nodes = {}
    sources = {}
    uses = Counter()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(invalid)
        node = dict(entry)
        identifier = node.pop('id', None)
        if identifier != sha256(_node_bytes(node)).hexdigest() or identifier in nodes:
            raise ValueError(invalid)
        if node.get('kind') == 'source':
            source = node.get('source')
            spec = source_spec(source)
            if (spec is None or not isinstance(source.get('options'), dict) or
                    set(source['options']) - _IMPORT_OPTIONS):
                raise ValueError(invalid)
            sources.setdefault(spec['sha256'], spec['name'])
        elif node.get('kind') == 'transform':
            bindings, steps, options = node.get('bindings'), node.get('steps'), node.get('options')
            if (not isinstance(bindings, dict) or not isinstance(steps, list) or len(steps) > 100 or
                    not isinstance(options, dict) or set(options) - _PIPELINE_OPTIONS):
                raise ValueError(invalid)
            if any(not isinstance(value, str) or value not in nodes for value in (node.get('input'), *bindings.values())):
                raise ValueError(invalid)
            for step in steps:
                if not isinstance(step, dict) or not isinstance(step.get('op'), str):
                    raise ValueError(invalid)
                if step['op'] in {'join', 'append'}:
                    binding = _secondary_id(step)
                    if not isinstance(binding, str) or binding not in bindings:
                        raise ValueError(invalid)
            uses.update([node['input'], *bindings.values()])
        else:
            raise ValueError(invalid)
        nodes[identifier] = node
    if any(not isinstance(value, str) or value not in nodes for value in inputs.values()):
        raise ValueError(invalid)
    uses.update(inputs.values())
    if uses.keys() != nodes.keys():
        raise ValueError(invalid)
    return nodes, sources, uses, inputs


def replay_frames(validated, copies, check_cancel):
    nodes, _, uses, inputs = validated
    frames = {}
    import_diagnostics = []
    retained_bytes = 0
    for identifier, node in nodes.items():
        check_cancel()
        if node['kind'] == 'source':
            source = node['source']
            digest = source['sha256'].lower()
            original = copies[digest]
            path = original.with_suffix('.' + source['format'])
            if path != original:
                original.rename(path)
                copies[digest] = path
            diagnostics, warnings = [], []
            frame = read_file(path, **source['options'], diagnostics=diagnostics, warnings=warnings)
            for finding in [*warnings, *(item for item in diagnostics if item['invalid_count'])]:
                import_diagnostics.append({'source': source['name'], **finding})
        else:
            bindings = node['bindings']
            frame, result = run_pipeline(
                frames[node['input']], node['options'] | {'steps': node['steps']},
                lambda step: frames[bindings[_secondary_id(step)]], check_cancel=check_cancel,
            )
            gate = result.get('quality_gate')
            if gate and not gate['passed']:
                raise ValueError('A recorded pipeline no longer passes its quality gate.')
            for dependency in (node['input'], *bindings.values()):
                uses[dependency] -= 1
                if not uses[dependency]:
                    retained_bytes -= frames.pop(dependency).estimated_size()
        retained_bytes += frame.estimated_size()
        if retained_bytes > MAX_PROCESSING_BYTES:
            raise ProcessingLimit('Comparison replay inputs exceed the processing size limit.')
        frames[identifier] = frame
    return frames[inputs['old']], frames[inputs['new']], import_diagnostics
