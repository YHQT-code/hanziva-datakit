"""Command-line entry point backed by the DataKit processing engine."""

import hashlib
import json
import logging
import shutil
import tempfile
from contextlib import ExitStack
from contextvars import ContextVar
from pathlib import Path
from typing import Annotated

import typer
from platformdirs import user_data_path

from . import __version__
from .analytics import diff as compare_frames
from .analytics import iter_diff_changes
from .analytics import profile as describe
from .analytics import quality_issue_rows
from .analytics import validate as check_quality
from .cleaning import transform
from .comparison_receipt import (
    read_comparison_input_reviews, read_comparison_receipt, read_comparison_schema, reproduce_comparison_export as reproduce_export,
    summarize_comparison_changes, verify_comparison_export, verify_comparison_input_reviews, verify_comparison_schema,
)
from .conversion_receipt import read_conversion_receipt, verify_conversion_export
from .delivery import capture_input, json_digest, pipeline_identity, verify_delivery, write_delivery
from .errors import PipelineInputError, error_code, error_message
from .files import _format, export_file, quality_source_locations, read_file, snapshot_sqlite
from .import_review import import_finding_summary
from .pipeline import run_pipeline
from .serialization import browser_json_data, json_data
from .store import Workspace, page

app = typer.Typer(no_args_is_help=True, invoke_without_command=True,
                  help="HANZIVA DataKit · local data processing")
logger = logging.getLogger("datakit")
Input = Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)]
IMPORT_OPTION_KEYS = {"selection", "encoding", "delimiter", "infer_types", "text_columns", "column_types", "allow_invalid", "json_text_columns"}
IMPORT_TYPES = {"text", "integer", "number", "decimal", "boolean", "date", "datetime"}
_import_findings = ContextVar('datakit_import_findings', default=None)
_allow_invalid = ContextVar('datakit_allow_invalid', default=False)


class ImportConversionError(ValueError):
    def __init__(self, findings):
        super().__init__('Import conversion needs review. See import_diagnostics or explicitly allow conversion.')
        self.findings = findings


def read_input(path: Path, options=None, *, selection=None):
    """Read one CLI input with the portable import settings from a pipeline."""
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise ValueError("Pipeline input_options must be an object.")
    unknown = set(options) - IMPORT_OPTION_KEYS
    if unknown:
        raise ValueError(f"Unknown pipeline input option(s): {', '.join(sorted(unknown))}.")
    resolved = dict(options)
    allow_invalid = resolved.pop('allow_invalid', False)
    if type(allow_invalid) is not bool:
        raise ValueError('The allow_invalid import option must be a boolean.')
    if selection is not None:
        resolved.setdefault("selection", selection)
    diagnostics = []
    warnings = []
    frame = read_file(path, **resolved, diagnostics=diagnostics, warnings=warnings)
    failures = [{'source': str(path), **item} for item in diagnostics if item['invalid_count']]
    mixed = [{'source': str(path), **item} for item in warnings]
    if (failures or mixed) and not (allow_invalid or _allow_invalid.get()):
        raise ImportConversionError(failures + mixed)
    findings = _import_findings.get()
    if findings is not None:
        findings.extend(failures + mixed)
    return frame


def cli_input_options(column_type=None, all_text=False, json_text_columns=None):
    """Parse repeatable FIELD=TYPE overrides shared by file-based commands."""
    options = {"infer_types": False} if all_text else {}
    locks = {}
    for item in column_type or []:
        name, separator, kind = item.partition("=")
        if not separator or not name.strip() or kind not in IMPORT_TYPES:
            raise ValueError("Use --column-type FIELD=TYPE with text, integer, number, decimal, boolean, date or datetime.")
        name = name.strip()
        if name in locks:
            raise ValueError(f"Field {name!r} has more than one --column-type override.")
        locks[name] = kind
    if locks:
        options["column_types"] = locks
    if json_text_columns:
        options['json_text_columns'] = json_text_columns
    return options


def read_cli_input(path, *, selection=None, column_type=None, all_text=False, json_text_columns=None, options=None):
    if options is not None and not isinstance(options, dict):
        raise ValueError("Pipeline input_options must be an object.")
    merged = dict(options or {})
    cli_options = cli_input_options(column_type, all_text, json_text_columns)
    merged.update(cli_options)
    if selection is not None:
        merged["selection"] = selection
    return read_input(path, merged)


def emit(data):
    if isinstance(data, dict):
        data = {"schema_version": 1, **data}
    else:
        data = {"schema_version": 1, "result": data}
    if _import_findings.get():
        data['import_diagnostics'] = _import_findings.get()
    typer.echo(json.dumps(json_data(data), ensure_ascii=False, indent=2, allow_nan=False))


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def action(function):
    import functools

    @functools.wraps(function)
    def invoke(*args, **kwargs):
        findings_token = _import_findings.set([])
        allow_token = _allow_invalid.set(kwargs.get('allow_invalid', False))
        try:
            return function(*args, **kwargs)
        except typer.Exit:
            raise
        except Exception as error:
            source_error = error.input_error if isinstance(error, PipelineInputError) else error
            details = {"schema_version": 1, "error": error_message(error), "type": type(error).__name__, "code": error_code(error)}
            if isinstance(source_error, ImportConversionError):
                details['import_diagnostics'] = source_error.findings
            typer.echo(json.dumps(json_data(details),
                                  ensure_ascii=False), err=True)
            raise typer.Exit(2) from error
        finally:
            _allow_invalid.reset(allow_token)
            _import_findings.reset(findings_token)
    return invoke


@app.callback()
def settings(
    context: typer.Context,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
    show_version: Annotated[bool, typer.Option("--version", is_eager=True)] = False,
):
    """Process files without modifying their originals."""
    if show_version:
        typer.echo(__version__)
        raise typer.Exit()
    if verbose:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")


@app.command()
@action
def profile(source: Input, selection: str | None = None,
            all_text: bool = False,
            allow_invalid: bool = False,
            json_text_column: Annotated[list[str] | None, typer.Option('--json-text-column', help='Preserve a JSON field as JSON literal text; repeat as needed.')] = None,
            column_type: Annotated[list[str] | None, typer.Option("--column-type", help="Lock a field type as FIELD=TYPE; repeat as needed.")] = None):
    """Summarize row counts, fields and distributions."""
    logger.info("Profiling %s", source)
    emit(describe(read_cli_input(source, selection=selection, column_type=column_type, all_text=all_text, json_text_columns=json_text_column)))


def reproduce_quality_input(source, config, directory):
    if (not isinstance(config, dict) or type(config.get('schema_version')) is not int
            or config['schema_version'] != 1 or not isinstance(config.get('report'), dict)):
        raise ValueError('Choose a version 1 quality report exported by the workbench.')
    evidence = config.get('source')
    origin = evidence.get('import_source') if isinstance(evidence, dict) and evidence.get('is_import_snapshot') is True else None
    if not isinstance(origin, dict) or not isinstance(origin.get('sha256'), str) or not isinstance(origin.get('format'), str):
        raise ValueError('This report does not identify a scanned original import. Supply a report from the imported version.')
    dataset = evidence.get('dataset')
    if not isinstance(dataset, dict) or type(dataset.get('rows')) is not int:
        raise ValueError('The quality report is missing the scanned row count.')
    kind = _format(Path(), origin['format'])
    copied = Path(directory) / f'input.{kind}'
    shutil.copyfile(source, copied)
    with copied.open('rb') as data:
        if hashlib.file_digest(data, 'sha256').hexdigest() != origin['sha256']:
            raise ValueError('The input SHA-256 does not match the original file recorded in the quality report.')
    import_options = {key: origin[key] for key in IMPORT_OPTION_KEYS - {'allow_invalid'} if key in origin}
    frame = read_input(copied, import_options | {'allow_invalid': True})
    for finding in _import_findings.get():
        finding['source'] = str(source)
    if dataset['rows'] != frame.height:
        raise ValueError('The imported row count differs from the exported quality report.')
    return frame, copied, origin | {'format': kind}


@app.command()
@action
def validate(source: Input, rules: Path | None = None, selection: str | None = None,
             minimum_score: Annotated[float | None, typer.Option(min=0, max=100)] = None,
             all_text: bool = False,
             allow_invalid: bool = False,
             reproduce_report: Annotated[bool, typer.Option(help='Reproduce a workbench quality report from its original input.')] = False,
             verify_evidence: Annotated[bool, typer.Option(help='Verify a workbench evidence page and its original source.')] = False,
             issue: Annotated[int | None, typer.Option(min=0, help='Include up to 100 offending records for this issue ID.')] = None,
             json_text_column: Annotated[list[str] | None, typer.Option('--json-text-column')] = None,
             column_type: Annotated[list[str] | None, typer.Option("--column-type", help="Lock a field type as FIELD=TYPE; repeat as needed.")] = None):
    """Check quality, optionally exit 3 if the score is below a threshold."""
    logger.info("Validating %s", source)
    config = load_json(rules) if rules else []
    evidence_page = None
    evidence_offset = 0
    if verify_evidence:
        if not rules or not isinstance(config, dict) or not isinstance(config.get('issue'), dict) or not isinstance(config.get('evidence'), dict):
            raise ValueError('Choose a workbench quality evidence page with --rules.')
        evidence_page = config['evidence']
        issue_id = config['issue'].get('id')
        evidence_offset = evidence_page.get('offset')
        if (evidence_page.get('scope') != 'current_page' or type(issue_id) is not int or issue_id < 0
                or type(evidence_offset) is not int or evidence_offset < 0 or type(evidence_page.get('total')) is not int
                or not isinstance(evidence_page.get('rows'), list) or len(evidence_page['rows']) > 100
                or (evidence_page['total'] > 0 and evidence_offset >= evidence_page['total'])
                or (issue is not None and issue != issue_id)):
            raise ValueError('The quality evidence page has invalid scope, issue, or pagination.')
        issue = issue_id
        reproduce_report = True
    weights = config.get("weights") if isinstance(config, dict) else None
    checks = config.get('rules', []) if isinstance(config, dict) else config
    with ExitStack() as stack:
        if reproduce_report:
            if selection is not None or all_text or column_type or json_text_column:
                raise ValueError('Use the recorded import settings when reproducing a quality report.')
            directory = stack.enter_context(tempfile.TemporaryDirectory(prefix='datakit-quality-source-'))
            frame, copied, origin = reproduce_quality_input(source, config, directory)
        else:
            frame = read_cli_input(source, selection=selection, column_type=column_type, all_text=all_text,
                                   json_text_columns=json_text_column)
        result = check_quality(frame, checks, weights, include_rule_indices=reproduce_report or issue is not None)
        if reproduce_report:
            expected = config['report']
            compared_keys = ('status', 'score', 'dimensions', 'checks', 'issues') + (('coverage',) if 'coverage' in expected else ())
            if any(key not in expected or result[key] != expected[key] for key in compared_keys):
                raise ValueError('The recalculated quality checks differ from the exported report.')
            result['reproduction'] = {'matched': True, 'input_sha256': origin['sha256'], 'rule_set': config.get('rule_set')}
        if issue is not None:
            if issue >= len(result['issues']):
                raise ValueError('This quality issue is no longer available; scan the dataset again')
            evidence = quality_issue_rows(frame, checks, issue, offset=evidence_offset, resolved_issue=result['issues'][issue])
            if reproduce_report:
                evidence['source_locations'] = quality_source_locations(
                    copied, origin, frame, [row[0] for row in evidence['rows']], evidence['issue']['column'],
                )
            if evidence_page is not None:
                normalized = browser_json_data(evidence)
                located = {item['row_number'] for item in normalized['source_locations']}
                unlocated = [row[0] for row in normalized['rows'] if row[0] not in located]
                same_page = all(normalized[key] == evidence_page.get(key) for key in ('offset', 'total', 'columns', 'rows', 'source_locations'))
                if (not same_page or evidence_page.get('source_sha256') != origin['sha256']
                        or evidence_page.get('unlocated_row_numbers') != unlocated
                        or browser_json_data(result['issues'][issue]) != config['issue']):
                    raise ValueError('The recalculated quality evidence differs from the exported page.')
                result['reproduction']['evidence_matched'] = True
            result['evidence'] = browser_json_data(evidence) if evidence_page is not None else evidence
    emit(result)
    if minimum_score is not None and (result["status"] != "scored" or result["score"] < minimum_score):
        raise typer.Exit(3)


@app.command()
@action
def clean(source: Input, deduplicate: bool = False,
          key: Annotated[list[str] | None, typer.Option("--key")] = None,
          output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
          selection: str | None = None, steps: Path | None = None, preview: bool = False,
          all_text: bool = False,
          allow_invalid: bool = False,
          json_text_column: Annotated[list[str] | None, typer.Option('--json-text-column')] = None,
          column_type: Annotated[list[str] | None, typer.Option("--column-type", help="Lock a field type as FIELD=TYPE; repeat as needed.")] = None):
    """Preview or apply cleaning steps. With no output, show the preview."""
    config = load_json(steps) if steps else {"steps": []}
    if isinstance(config, list):
        config = {"steps": config}
    frame = read_cli_input(source, selection=selection, column_type=column_type, all_text=all_text, json_text_columns=json_text_column,
                           options=config.get("input_options"))
    if deduplicate:
        config["steps"] = [*config.get("steps", []), {"op": "deduplicate", "keys": key or []}]
    if not config.get("steps"):
        raise ValueError("Choose --deduplicate or provide --steps.")
    def resolve_secondary(step):
        selected = source.parent / step["source"]
        return read_input(selected, step.get("input_options"), selection=step.get("selection"))

    result, details = run_pipeline(frame, config, resolve_secondary)
    if output and not preview:
        export_file(result, output)
        details["output"] = str(output)
    else:
        details["preview"] = result.head(8).to_dicts()
    emit(details)


@app.command()
@action
def convert(source: Input, to: Annotated[str, typer.Option("--to")],
            output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
            selection: str | None = None, encoding: str = "utf-8",
            delimiter: str | None = None, allow_lossy: bool = False, all_text: bool = False,
            formula_safe: bool = False,
            allow_invalid: bool = False,
            json_text_column: Annotated[list[str] | None, typer.Option('--json-text-column')] = None,
            column_type: Annotated[list[str] | None, typer.Option("--column-type", help="Lock a field type as FIELD=TYPE; repeat as needed.")] = None):
    """Convert to CSV, TSV, XLSX, JSON, JSONL or Parquet."""
    output = output or source.with_name(f"{source.stem}.converted.{to.lower()}")
    frame = read_cli_input(source, selection=selection, column_type=column_type, all_text=all_text, json_text_columns=json_text_column)
    export_file(frame, output, format=to, encoding=encoding, delimiter=delimiter,
                allow_lossy=allow_lossy, formula_safe=formula_safe)
    emit({"output": str(output), "rows": frame.height, "columns": frame.width})


@app.command()
@action
def diff(old: Input, new: Input, key: Annotated[list[str], typer.Option("--key")],
         offset: Annotated[int, typer.Option(min=0)] = 0,
         limit: Annotated[int, typer.Option(min=1, max=1000)] = 200,
         tolerance: Annotated[str, typer.Option("--tolerance")] = "0",
         tolerance_unit: Annotated[str | None, typer.Option("--tolerance-unit", help="Record the default tolerance unit as a label.")] = None,
         field_tolerance: Annotated[list[str] | None, typer.Option("--field-tolerance", help="Set an absolute tolerance as FIELD=VALUE; repeat for other fields.")] = None,
         field_tolerance_unit: Annotated[list[str] | None, typer.Option("--field-tolerance-unit", help="Record the unit for an overridden field as FIELD=UNIT; repeat as needed.")] = None,
         change_type: Annotated[str | None, typer.Option("--change-type", help="Filter added, removed or modified rows.")] = None,
         filter_file: Annotated[Path | None, typer.Option("--filters", exists=True, dir_okay=False, readable=True,
             help="Read shared source filters from a JSON array or a workbench comparison summary.")] = None,
         changes_output: Annotated[Path | None, typer.Option("--changes-output")] = None,
         all_text: bool = False,
         allow_invalid: bool = False,
         json_text_column: Annotated[list[str] | None, typer.Option('--json-text-column')] = None,
         column_type: Annotated[list[str] | None, typer.Option("--column-type", help="Lock a field type as FIELD=TYPE; repeat as needed.")] = None):
    """Compare datasets with an optional absolute numeric tolerance."""
    filters = None
    tolerances = {}
    for entry in field_tolerance or []:
        name, separator, value = entry.rpartition('=')
        if not separator or not name or not value or name in tolerances:
            raise ValueError('Use --field-tolerance FIELD=VALUE once per field.')
        tolerances[name] = value
    units = {}
    for entry in field_tolerance_unit or []:
        name, separator, value = entry.rpartition('=')
        if not separator or not name or not value or name in units:
            raise ValueError('Use --field-tolerance-unit FIELD=UNIT once per field.')
        units[name] = value
    if filter_file is not None:
        filters = json.loads(filter_file.read_text(encoding='utf-8-sig'), parse_float=str)
        if isinstance(filters, dict) and isinstance(filters.get('scope'), dict):
            filters = filters['scope'].get('filters')
        if not isinstance(filters, list):
            raise ValueError("Use a JSON filter array or a comparison summary containing scope.filters.")
    old_frame = read_cli_input(old, column_type=column_type, all_text=all_text, json_text_columns=json_text_column)
    new_frame = read_cli_input(new, column_type=column_type, all_text=all_text, json_text_columns=json_text_column)
    result = compare_frames(old_frame, new_frame, key, offset, limit, tolerance, change_type=change_type, filters=filters, column_tolerances=tolerances, column_tolerance_units=units, numeric_tolerance_unit=tolerance_unit)
    if changes_output:
        created = False
        try:
            with changes_output.open("x", encoding="utf-8", newline="\n") as target:
                created = True
                for change in iter_diff_changes(old_frame, new_frame, key, tolerance, change_type=change_type, filters=filters, column_tolerances=tolerances, column_tolerance_units=units, numeric_tolerance_unit=tolerance_unit):
                    target.write(json.dumps(json_data(change), ensure_ascii=False, allow_nan=False) + "\n")
        except BaseException:
            if created:
                changes_output.unlink(missing_ok=True)
            raise
        result["changes_output"] = str(changes_output)
    emit(result)


@app.command()
@action
def backup(output: Annotated[Path, typer.Argument()],
           workspace: Annotated[Path | None, typer.Option("--workspace", "-w")] = None):
    """Create a checksummed workspace backup archive."""
    root = workspace or user_data_path("HANZIVA DataKit")
    destination = output.expanduser().resolve()
    if destination.is_relative_to(root.expanduser().resolve()):
        raise ValueError('Store workspace backups outside the workspace directory.')
    if output.expanduser().is_symlink() or destination.exists():
        raise FileExistsError(f'Backup destination already exists: {destination}')
    destination.parent.mkdir(parents=True, exist_ok=True)
    current = Workspace(root, migration_backup_dir=destination.parent)
    result = current.backup(destination)
    if current.migrated_this_run:
        result['pre_migration_backup'] = current.pre_migration_backup
    emit(result)


@app.command()
@action
def restore(archive: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
            workspace: Annotated[Path, typer.Option("--workspace", "-w")]):
    """Restore a verified backup into a new or empty workspace directory."""
    emit(Workspace.restore(archive, workspace))


@app.command('verify-backup')
@action
def verify_workspace_backup(
    archive: Input,
    expected_sha256: Annotated[str | None, typer.Option('--expected-sha256', help='Compare an independently supplied backup checksum.')] = None,
    scratch: Annotated[Path | None, typer.Option('--scratch', help='Existing directory for temporary verification files.')] = None,
    deep: Annotated[bool, typer.Option('--deep', help='Read all snapshot data and verify page checksums when present.')] = False,
):
    """Verify a workspace backup without replacing or creating a workspace."""
    if scratch is not None and not scratch.is_dir():
        raise ValueError('Choose an existing directory for temporary verification files.')
    emit(Workspace.verify_backup(archive, scratch_root=scratch, expected_sha256=expected_sha256, deep=deep))


@app.command()
@action
def run(pipeline: Input, source: Annotated[Path | None, typer.Option("--input", "-i")] = None,
        output: Annotated[Path | None, typer.Option("--output", "-o", help="Choose the destination file. A relative path uses the current directory.")] = None,
        delivery: Annotated[Path | None, typer.Option("--delivery", help="Write the result and its verification manifest as a ZIP archive.")] = None,
        bind: Annotated[list[str] | None, typer.Option("--bind", help="Map a portable secondary binding as NAME=PATH; repeat as needed.")] = None,
        preview: bool = False,
        allow_invalid: bool = False,
        json_text_column: Annotated[list[str] | None, typer.Option('--json-text-column', help='Preserve a primary JSON field as JSON literal text.')] = None,
        minimum_score: Annotated[float | None, typer.Option("--minimum-score", min=0, max=100)] = None):
    """Run a version 1 JSON pipeline. Relative template paths resolve next to it."""
    if delivery is not None and (output is not None or preview):
        raise ValueError('Use --delivery without --output or --preview.')
    template_bytes = pipeline.read_bytes()
    config = json.loads(template_bytes.decode('utf-8-sig'))
    if not isinstance(config, dict):
        raise ValueError("Expected a version 1 pipeline object.")
    if source is None:
        configured_input = config.get('input')
        if not isinstance(configured_input, str) or not configured_input.strip():
            raise ValueError('Set an input path in the pipeline template or supply --input.')
        source = pipeline.parent / configured_input
    if minimum_score is not None:
        config["minimum_score"] = minimum_score

    bindings = {}
    for item in bind or []:
        name, separator, path = item.partition("=")
        if not separator or not name.strip() or not path.strip():
            raise ValueError("Use --bind NAME=PATH for each secondary pipeline input.")
        name, path = name.strip(), path.strip()
        if name in bindings:
            raise ValueError(f"Secondary pipeline binding {name!r} was provided more than once.")
        candidate = Path(path).expanduser()
        bindings[name] = candidate if candidate.is_absolute() else pipeline.parent / candidate

    def resolve_secondary(step, read):
        binding = step.get("binding")
        selected = bindings.get(binding) if isinstance(binding, str) else None
        relative = step.get("source")
        if selected is None and isinstance(relative, str) and relative.strip():
            selected = pipeline.parent / relative
        if selected is None:
            label = binding or "(unnamed)"
            raise ValueError(f"Secondary input {label!r} needs a source path or --bind {label}=PATH.")
        return read(selected, step.get("input_options"), selection=step.get("selection"), binding=binding)

    primary_options = dict(config.get('input_options') or {})
    if json_text_column:
        primary_options['json_text_columns'] = json_text_column
    inputs = []
    with ExitStack() as stack:
        copies = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='datakit-inputs-'))) if delivery else None
        captured_inputs = {}

        def read(path, options, *, selection=None, binding=None):
            if copies is None:
                return read_input(path, options, selection=selection)
            key = path.absolute()
            if key not in captured_inputs:
                captured_inputs[key] = capture_input(path, copies / str(len(captured_inputs)))
            captured, receipt = captured_inputs[key]
            findings = _import_findings.get()
            previous = len(findings)
            try:
                frame = read_input(captured, options, selection=selection)
            except ImportConversionError as error:
                for item in error.findings:
                    item['source'] = str(path)
                raise
            for item in findings[previous:]:
                item['source'] = str(path)
            observed = findings[previous:]
            summary = import_finding_summary([item for item in observed if 'invalid_count' in item], observed)
            inputs.append(receipt | {'binding': binding, 'selection': selection or (options or {}).get('selection'),
                                     'rows': frame.height, 'import_settings_sha256': json_digest(options or {}),
                                     **({'accepted_import_findings': summary} if summary else {})})
            return frame

        result, details = run_pipeline(
            read(source, primary_options, selection=config.get("selection")), config,
            lambda step: resolve_secondary(step, read),
        )
    if details.get("quality_gate") and not details["quality_gate"]["passed"]:
        emit(details)
        raise typer.Exit(3)
    configured_output = config.get("output")
    if delivery is not None:
        settings = {"path": configured_output} if isinstance(configured_output, str) else dict(configured_output or {})
        configured_path = settings.pop('path', None)
        settings['format'] = _format(Path(configured_path or 'result.parquet'), settings.get('format'))
        effective_config = config | {'input_options': primary_options}
        identity = pipeline_identity(effective_config, original_sha256=hashlib.sha256(template_bytes).hexdigest())
        details['delivery'] = write_delivery(delivery.expanduser(), result, settings, inputs=inputs,
                                             identity=identity, result=details)
        details['output'] = str(delivery)
    elif (output is not None or configured_output) and not preview:
        settings = {"path": configured_output} if isinstance(configured_output, str) else dict(configured_output or {})
        configured_path = settings.pop("path", None)
        if output is None and (not isinstance(configured_path, str) or not configured_path.strip()):
            raise ValueError("Set an output path in the pipeline template or supply --output.")
        output_path = output.expanduser() if output is not None else pipeline.parent / configured_path
        export_file(result, output_path, **settings)
        details["output"] = str(output_path)
    else:
        details["preview"] = page(result.lazy(), limit=8, total=result.height)['rows']
    emit(details)


@app.command('snapshot-sqlite')
@action
def snapshot_sqlite_file(source: Input, output: Annotated[Path, typer.Option('--output', '-o')]):
    """Create a standalone SQLite snapshot, including committed WAL data."""
    snapshot_sqlite(source, output)
    emit({'output': str(output)})


@app.command('verify-delivery')
@action
def verify_delivery_archive(
    archive: Input,
    expected_sha256: Annotated[str | None, typer.Option(
        '--expected-output-sha256', help='Compare with an output digest obtained separately.',
    )] = None,
):
    """Check a pipeline delivery ZIP, including its output digest, rows and fields."""
    emit(verify_delivery(archive, expected_sha256=expected_sha256))


@app.command('verify-comparison-export')
@action
def verify_comparison_export_file(
    source: Input,
    receipt: Annotated[Path, typer.Option('--receipt', help='Comparison export receipt JSON.')],
):
    """Compare a JSONL file with its export receipt without changing either file."""
    with source.open('rb') as stream:
        result = verify_comparison_export(stream, load_json(receipt))
    emit(result)
    if not result['matched']:
        raise typer.Exit(3)


@app.command('verify-conversion-export')
@action
def verify_conversion_export_file(
    source: Input,
    receipt: Annotated[Path, typer.Option('--receipt', help='Conversion receipt JSON.')],
):
    """Compare a conversion file or ZIP with its separately saved receipt."""
    if receipt.stat().st_size > 1024 * 1024:
        raise ValueError('Choose a receipt up to 1 MiB.')
    document = read_conversion_receipt(receipt.read_text(encoding='utf-8-sig'))
    with source.open('rb') as stream:
        result = verify_conversion_export(stream, document)
    emit(result)
    if not result['matched']:
        raise typer.Exit(3)


@app.command('summarize-comparison-export')
@action
def summarize_comparison_export_file(source: Input):
    """Count added, removed and modified rows in a comparison JSONL file."""
    with source.open('rb') as stream:
        emit(summarize_comparison_changes(stream))


@app.command('verify-comparison-schema')
@action
def verify_comparison_schema_file(source: Input, receipt: Annotated[Path, typer.Option('--receipt', help='Comparison export receipt JSON.')]):
    """Verify separately saved input field types against an export receipt."""
    if source.stat().st_size > 512 * 1024 * 1024:
        raise ValueError('Choose a comparison input schema of 512 MiB or less.')
    result = verify_comparison_schema(read_comparison_schema(source.read_text(encoding='utf-8-sig')), load_json(receipt))
    emit(result)
    if not result['matched']:
        raise typer.Exit(3)


@app.command('verify-comparison-input-review')
@action
def verify_comparison_input_review_file(source: Input, receipt: Annotated[Path, typer.Option('--receipt', help='Comparison export receipt JSON.')]):
    """Verify a separately saved import review against its export receipt."""
    if source.stat().st_size > 1024 * 1024:
        raise ValueError('Choose a comparison input review of 1 MiB or less.')
    if receipt.stat().st_size > 1024 * 1024:
        raise ValueError('Choose a receipt up to 1 MiB.')
    result = verify_comparison_input_reviews(read_comparison_input_reviews(source.read_text(encoding='utf-8-sig')),
                                             read_comparison_receipt(receipt.read_text(encoding='utf-8-sig')))
    emit(result)
    if not result['matched']:
        raise typer.Exit(3)


@app.command('reproduce-comparison-export')
@action
def reproduce_comparison_export(
    receipt: Annotated[Path, typer.Option('--receipt', help='Comparison export receipt JSON.')],
    old: Annotated[Path | None, typer.Argument(exists=True, dir_okay=False, readable=True)] = None,
    new: Annotated[Path | None, typer.Argument(exists=True, dir_okay=False, readable=True)] = None,
    source: Annotated[list[Path] | None, typer.Option('--source', exists=True, dir_okay=False, readable=True,
                       help='Original input named in the receipt. Repeat for additional sources.')] = None,
):
    """Reproduce the complete comparison from its original files and check its digest."""
    document = read_comparison_receipt(receipt.read_text(encoding='utf-8-sig'))
    paths = [path for path in (old, new, *(source or [])) if path is not None]
    result = reproduce_export(document, paths)
    emit(result)
    if not result['matched']:
        raise typer.Exit(3)


@app.command()
def serve(
    port: Annotated[int, typer.Option(min=1, max=65535)] = 18765,
    workspace: Path | None = None,
    migration_backup_dir: Annotated[Path | None, typer.Option('--migration-backup-dir',
        help='Existing directory for the automatic pre-upgrade backup.')] = None,
):
    """Start the local workbench on http://127.0.0.1:18765."""
    import uvicorn
    from .api import create_app

    uvicorn.run(create_app(workspace, migration_backup_dir=migration_backup_dir), host="127.0.0.1", port=port, proxy_headers=False)


@app.command()
def schema():
    """Print the JSON Schema for version 1 pipeline templates."""
    path = Path(__file__).with_name("pipeline-v1.schema.json")
    typer.echo(path.read_text(encoding="utf-8"), nl=False)
