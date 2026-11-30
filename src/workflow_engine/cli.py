"""Command-line interface for running workflow pipelines."""

import argparse
import asyncio
import importlib.util
import logging
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

from workflow_engine import Pipeline

logger = logging.getLogger(__name__)


def _load_workflow_module(
    workflow_path: Path,
) -> tuple[ModuleType, str, str]:
    """Load a workflow module from a Python file.

    Args:
        workflow_path: Resolved Python file to load.

    Returns:
        The loaded module, its containing directory, and temporary module name.

    Raises:
        FileNotFoundError: If the workflow file does not exist.
        ImportError: If the module specification cannot be created or loaded.
    """
    if not workflow_path.is_file():
        raise FileNotFoundError(f"workflow file does not exist: {workflow_path}")

    module_name = f"_workflow_engine_workflow_{workflow_path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, workflow_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load workflow file: {workflow_path}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module, str(workflow_path.parent), module_name


def _build_pipeline(module: ModuleType, workflow_path: Path) -> Pipeline:
    """Build and validate a pipeline from a workflow module.

    Args:
        module: Loaded workflow module.
        workflow_path: Workflow file used in error messages.

    Returns:
        The pipeline returned by the workflow module.

    Raises:
        AttributeError: If the module has no callable ``build_pipeline``.
        TypeError: If the builder result is not a Pipeline.
    """
    build_pipeline = getattr(module, "build_pipeline", None)
    if not callable(build_pipeline):
        raise AttributeError(
            f"workflow module must define build_pipeline(): {workflow_path}",
        )

    pipeline = build_pipeline()
    if not isinstance(pipeline, Pipeline):
        raise TypeError("build_pipeline() must return a Pipeline")
    return pipeline


@contextmanager
def _loaded_pipeline(path: Path) -> Iterator[Pipeline]:
    """Load a pipeline returned by a workflow module's ``build_pipeline``.

    The workflow module stays importable, and its directory stays on
    ``sys.path``, until the context exits. This lets ``build_pipeline()`` and
    running tasks import sibling modules or pickle module-level objects.

    Args:
        path: Python file containing a ``build_pipeline()`` function.

    Yields:
        The pipeline built by the workflow module.

    Raises:
        FileNotFoundError: If the workflow file does not exist.
        ImportError: If the workflow module cannot be loaded.
        AttributeError: If the module does not define ``build_pipeline()``.
        TypeError: If ``build_pipeline()`` does not return a Pipeline.
    """
    workflow_path = path.resolve()
    workflow_directory = str(workflow_path.parent)
    module_name = f"_workflow_engine_workflow_{workflow_path.stem}"
    sys.path.insert(0, workflow_directory)
    try:
        module, _, _ = _load_workflow_module(workflow_path)
        yield _build_pipeline(module, workflow_path)
    finally:
        # The workflow may have changed sys.path, so remove our entry by value.
        if workflow_directory in sys.path:
            sys.path.remove(workflow_directory)
        sys.modules.pop(module_name, None)


def _print_graph(pipeline: Pipeline) -> None:
    """Print the tasks and their direct prerequisite edges.

    Args:
        pipeline: Pipeline whose dependency graph should be displayed.
    """
    print("Dependency graph:")
    for task_name, dependencies in pipeline.dependency_graph().items():
        if dependencies:
            print(f"  {', '.join(dependencies)} -> {task_name}")
        else:
            print(f"  {task_name} (start)")


def _print_report(pipeline: Pipeline) -> None:
    """Print the last run's status and per-task execution times.

    Args:
        pipeline: Pipeline whose last execution report should be displayed.

    Raises:
        RuntimeError: If the pipeline has no execution report.
    """
    report = pipeline.last_report
    if report is None:
        raise RuntimeError("pipeline has no execution report")

    print(
        f"Pipeline {report.status} in {report.duration_seconds:.3f} seconds",
    )
    for task in report.tasks:
        duration = (
            "not run"
            if task.duration_seconds is None
            else f"{task.duration_seconds:.3f} seconds"
        )
        print(f"  {task.status}: {task.name} ({duration})")
        if task.error:
            print(f"    {task.error}")


def _run_pipeline(pipeline: Pipeline) -> int:
    """Run a pipeline and print its final report.

    Args:
        pipeline: Pipeline to execute asynchronously.

    Returns:
        The process exit code: 0 on success, 1 on execution failure or
        cancellation, and 130 when execution is interrupted.
    """
    try:
        asyncio.run(pipeline.run_async())
    except KeyboardInterrupt:
        logger.error("Workflow execution was interrupted")
        exit_code = 130
    except asyncio.CancelledError:
        logger.error("Workflow execution was cancelled")
        exit_code = 1
    except Exception:
        logger.exception("Workflow execution failed")
        exit_code = 1
    else:
        exit_code = 0

    # There is no report if the pipeline was interrupted before it started.
    if pipeline.last_report is not None:
        _print_report(pipeline)
    return exit_code


def _create_argument_parser() -> argparse.ArgumentParser:
    """Create the workflow engine command-line parser.

    Returns:
        Configured argument parser.
    """
    parser = argparse.ArgumentParser(prog="workflow-engine")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("graph", "run"):
        command_parser = commands.add_parser(
            command,
            help=(
                f"{'show the dependency graph for' if command == 'graph' else 'run'} "
                "a workflow"
            ),
        )
        command_parser.add_argument(
            "workflow",
            type=Path,
            help="Python file defining build_pipeline()",
        )
    return parser


def _execute_command(args: argparse.Namespace) -> int:
    """Execute a parsed CLI command.

    Args:
        args: Parsed command-line arguments.

    Returns:
        The process exit code.
    """
    try:
        with _loaded_pipeline(args.workflow) as pipeline:
            _print_graph(pipeline)
            if args.command == "graph":
                return 0
            return _run_pipeline(pipeline)
    except Exception:
        logger.exception("Could not prepare workflow")
        return 2


def main(argv: Sequence[str] | None = None) -> int:
    """Run a workflow CLI command.

    Args:
        argv: Optional command-line arguments, primarily for testing.

    Returns:
        The process exit code.
    """
    args = _create_argument_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(message)s",
        stream=sys.stdout,
    )
    return _execute_command(args)


if __name__ == "__main__":
    raise SystemExit(main())
