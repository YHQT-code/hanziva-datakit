"""Run the same declarative processing steps from the SDK, CLI and workbench."""

from .analytics import profile, validate
from .cleaning import check_processing_inputs, transform
from .errors import PipelineInputError
from .limits import ProcessingLimit


def run_pipeline(frame, config, resolve_dataset=None, *, progress_callback=None, cancel_event=None, check_cancel=None, before_step=None):
    if not isinstance(config, dict) or config.get("version", 1) != 1:
        raise ValueError("Expected a version 1 pipeline object.")
    steps = config.get("steps", [])
    if not isinstance(steps, list) or len(steps) > 100:
        raise ValueError("A pipeline requires an array of up to 100 steps.")
    reports = []
    result = frame
    total = max(1, len(steps) + 1)
    def ensure_running():
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Pipeline cancelled at a safe step boundary.")
        if check_cancel is not None:
            check_cancel()

    def checkpoint(completed, phase):
        ensure_running()
        if progress_callback is not None:
            progress_callback({"completed": completed, "total": total, "phase": phase})

    checkpoint(0, "starting")
    check_processing_inputs([frame])
    for index, step in enumerate(steps, start=1):
        checkpoint(index - 1, f"step {index}/{len(steps)}")
        if not isinstance(step, dict):
            raise ValueError(f"Step {index} must be an object.")
        other = None
        if step.get("op") in {"append", "join"}:
            if resolve_dataset is None:
                raise ValueError(f"Step {index} needs a second input.")
            try:
                other = resolve_dataset(step)
            except InterruptedError:
                raise
            except (OSError, ValueError, TypeError, KeyError) as error:
                raise PipelineInputError(index, error) from error
        try:
            if before_step is not None:
                before_step(index, step, result, ensure_running)
            result, report = transform(result, step, other, check_cancel=ensure_running)
        except ProcessingLimit as error:
            raise ProcessingLimit(f"Step {index}: {error}") from error
        except (ValueError, TypeError, KeyError) as error:
            raise ValueError(f"Step {index}: {error}") from error
        reports.append(report)
        checkpoint(index, f"step {index}/{len(steps)} complete")
    details = {
        "report": {
            "before": frame.height, "after": result.height,
            "affected": sum(report["affected"] for report in reports),
            "warnings": [warning for report in reports for warning in report.get("warnings", [])],
            "steps": reports,
        },
    }
    if config.get("output") is not None:
        details["output_policy"] = config["output"]
    ensure_running()
    if config.get("rules") is not None:
        details["quality"] = validate(result, config["rules"], config.get("weights"))
    ensure_running()
    if config.get("profile"):
        details["profile"] = profile(result)
    if config.get("minimum_score") is not None:
        minimum = config["minimum_score"]
        if isinstance(minimum, bool) or not isinstance(minimum, (int, float)) or not 0 <= minimum <= 100:
            raise ValueError("The minimum quality score must be between 0 and 100.")
        quality = details.get("quality")
        score = quality.get("score") if isinstance(quality, dict) else None
        details["quality_gate"] = {
            "minimum_score": minimum,
            "score": score,
            "passed": score is not None and score >= minimum,
        }
    checkpoint(total, "complete")
    return result, details
