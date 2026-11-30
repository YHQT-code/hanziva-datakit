"""Bounded, value-free summaries of import findings for handoffs."""

import json


def import_finding_summary(diagnostics, warnings):
    """Keep bounded counts and field names, but never retain example cell values."""
    items = [{'kind': 'invalid_conversion', 'column': note['column'], 'count': note['invalid_count']}
             for note in diagnostics if note.get('invalid_count')]
    for note in warnings:
        if note.get('kind') in {'numeric_representation', 'json_representation', 'xlsx_formula_cache', 'xlsx_error_cell'}:
            item = {'kind': note['kind'], 'column': note['column'], 'count': note.get('count', 0)}
            if note.get('missing_cache_count'):
                item['missing_cache_count'] = note['missing_cache_count']
            items.append(item)
    if not items:
        return None
    retained = []
    remaining = 16384
    for item in items:
        size = len(json.dumps(item, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8'))
        if len(retained) < 100 and size <= remaining:
            retained.append(item)
            remaining -= size
    return {'items': retained, 'omitted': len(items) - len(retained)}


def original_import_handoff(origin, position):
    """Describe a direct input's root import, without claiming complete lineage."""
    if not isinstance(origin, dict):
        return {'scope': 'unavailable'}
    keys = ('name', 'format', 'sha256', 'selection', 'formula_cache_accepted',
            'xlsx_errors_accepted', 'invalid_values_accepted', 'representation_changes_accepted',
            'accepted_import_findings')
    return {'scope': 'original_import' if position == 0 else 'root_import_only',
            **{key: origin[key] for key in keys if key in origin}}
