# Workflow Engine

A lightweight Python workflow engine for building and executing data-processing
pipelines.

The project currently provides tested base pipeline components, task metadata,
retry and latency utilities, and a dependency-aware pipeline.

## Features

- Extract, transform, and load components.
- Dependency-aware directed acyclic graph (DAG) execution.
- Batch processing with generators.
- Parallel execution of independent tasks with `asyncio`.
- Abstract base classes and reusable component interfaces.
- Retry and latency-tracking decorators.
- Execution metrics and workflow monitoring.
- Command-line interface for running workflows and viewing results.

## Technology Stack

- Python 3.14+
- [uv](https://docs.astral.sh/uv/) for dependency and environment management.
- `asyncio` for asynchronous execution.
- `networkx` for dependency graphs.
- `pytest` for testing.
- `pandas`, `numpy`, and `polars` as an optional extra for future data
  processing.

## Project Structure

```text
.
├── .gitignore                # Ignored local and generated files
├── .python-version           # Project Python version
├── examples/
│   ├── basic_pipeline.py    # Manual pipeline example
│   ├── basic_tasks.py       # Task decorator example
│   ├── cli_workflow.py      # CLI workflow example
│   ├── csv_pipeline.py      # CSV pipeline example
│   ├── pipeline.py          # Dependency-aware pipeline example
│   ├── sqlite_pipeline.py   # SQLite pipeline example
│   ├── utilities.py         # Retry and latency decorators example
│   └── workflow_engine_tutorial_en.ipynb  # Package tutorial notebook
├── src/
│   └── workflow_engine/
│       ├── __init__.py       # Package entry point
│       ├── __main__.py       # python -m workflow_engine entry point
│       ├── base/             # Base extractor, transformer, and loader interfaces
│       ├── data/             # Extractors, transformers, and loaders
│       ├── cli.py            # Workflow runner and dependency-graph CLI
│       ├── decorators.py     # Retry and latency decorators
│       ├── pipeline.py       # Dependency-aware pipeline execution
│       └── tasks.py          # Basic task decorator and metadata
├── tests/
│   ├── test_structure.py     # Project structure test
│   ├── test_base.py          # Base component tests
│   ├── test_components.py    # In-memory pipeline tests
│   ├── test_data.py          # Data component tests
│   ├── test_decorators.py    # Retry and latency decorator tests
│   ├── test_pipeline.py      # Pipeline graph and execution tests
│   ├── test_cli.py           # CLI workflow and graph tests
│   └── test_tasks.py         # Task decorator tests
├── justfile                  # Common development commands
├── pyproject.toml            # Project metadata and dependencies
├── uv.lock                   # Locked dependency versions
└── README.md                 # Project documentation
```

## Setup

The project requires Git, [uv](https://docs.astral.sh/uv/) for Python and
dependency management, and optionally [Just](https://just.systems/) for the
common development commands. Install these tools using the package manager for
your operating system. Verify that they are available from a new terminal:

```bash
git --version
uv --version
just --version
```

The project uses Python 3.14, selected through `.python-version`. A system
Python 3.14 installation is not required: `uv` downloads the required version
automatically when it is missing. Node.js is not required either; the Pyright
Python package provides the required tooling.

Clone and set up the project:

```bash
git clone https://github.com/emiliamyr/workflow_engine_for_data_processing.git
cd workflow_engine_for_data_processing
uv sync --all-groups
```

If Just is installed, the equivalent setup and validation commands are:

```bash
just install
just check
```

The `uv sync --all-groups` command creates or updates the virtual environment
and installs the locked dependencies. To refresh the dependency lockfile:

```bash
uv lock
```

When using Just, run `just lock` instead. The optional `data` extra (`numpy`,
`pandas`, `polars`) is not used by the current code and is not installed by
`uv sync --all-groups` or `just install`.

## Development Commands

The project uses [Just](https://just.systems/) as a command runner:

```bash
just install
just lock
just lint
just typecheck
just test
just check
just clean
```

Run an example file with:

```bash
just example basic_tasks.py
```

The file path is required. The command is equivalent to:

```bash
uv run python examples/basic_tasks.py
```

The `basic_pipeline.py` example demonstrates the current manual pipeline.
The `pipeline.py` example demonstrates dependency-aware task execution.

Run the CLI example and display its dependency graph with:

```bash
uv run workflow-engine run examples/cli_workflow.py
uv run workflow-engine graph examples/cli_workflow.py
```

A workflow file provides a `build_pipeline()` function returning a `Pipeline`.
The `run` command prints the task graph, logs task execution, and reports
pipeline and per-task status and duration. Independent tasks run concurrently;
dependent tasks wait for their prerequisites. The `graph` command prints
dependencies without running the workflow.

The exit code is `0` on success, `1` when execution fails or is cancelled, `2`
when the workflow cannot be loaded or its graph is invalid, and `130` after
Ctrl+C. Ctrl+C takes effect at the next `await`, so a long synchronous task is
not stopped by the first key press.

The tutorial notebook, `examples/workflow_engine_tutorial_en.ipynb`, needs
Jupyter, which is not a project dependency:

```bash
uv run --with jupyter jupyter lab examples
```

The CI checks can be run locally with:

```bash
just check
```

GitHub Actions runs `uv sync --all-groups`, `just install`, and `just check`
in a fresh Ubuntu container and on Windows and macOS runners on pushes and
pull requests. The separate SonarCloud workflow runs tests with coverage and a
scan on pushes to `main` or `master` and on non-draft pull requests.

## Base Pipeline Components

The first pipeline building blocks are independent abstract base classes:

Import the interfaces from `workflow_engine.base`:

```python
from workflow_engine.base import BaseExtractor, BaseLoader, BaseTransformer
```

```text
BaseExtractor
BaseTransformer
BaseLoader
```

## Simplest Analogy

- `BaseExtractor` — where do we get the data from?
- `BaseTransformer` — what do we change in the data?
- `BaseLoader` — where do we save the data?

The base classes define the expected interface. Concrete CSV, SQL, cleaning,
and JSON components will implement these interfaces in later stages.

The first concrete components are intentionally simple and live under
`workflow_engine.data`:

- `InMemoryExtractor` reads records supplied as a Python iterable.
- `SelectColumnsTransformer` keeps selected fields in each record.
- `ListLoader` collects transformed records in a Python list.

They demonstrate the first manual pipeline without a graph:

```python
from workflow_engine import (
    InMemoryExtractor,
    ListLoader,
    SelectColumnsTransformer,
)

extractor = InMemoryExtractor(
    [{"name": "Ada", "active": True}],
)
transformer = SelectColumnsTransformer(["name"])
loader = ListLoader()

batches = extractor.extract(batch_size=100)
transformed = (transformer.transform(batch) for batch in batches)
result = loader.load(transformed)
```

Run the example with:

```bash
just example basic_pipeline.py
```

## Utilities

The package exports two reusable decorators:

- `@track_latency` measures the last execution time in seconds.
- `@retry` repeats a function for selected exceptions.

Run the utilities example with:

```bash
just example utilities.py
```

## Dependency-Aware Pipelines

Tasks are declared with `@task`, added to a `Pipeline`, and connected through
their `depends_on` metadata. The pipeline builds a directed acyclic graph and
executes tasks in topological order. A task receives the results of its
dependencies as positional arguments.

`Pipeline.run()` executes synchronously and rejects async tasks. `await
Pipeline.run_async()` runs independent async tasks concurrently while preserving
dependency order. Synchronous task functions run inline on the event loop, so
they should not perform blocking work. After either method finishes,
`pipeline.last_report` contains the pipeline status and each task's status,
duration, and error (if any). If the graph is invalid, no task runs and
`last_report` is `None`. `pipeline.dependency_graph()` returns each task's
direct prerequisites.

When a task fails, `run()` stops immediately. `run_async()` skips only the tasks
that depend on the failed one; independent tasks still run to completion. It
then raises the error of the first failed task in dependency order.

```python
from collections.abc import Iterable, Iterator

from workflow_engine import Pipeline, task
from workflow_engine.base import Batch


@task(batch=True)
def extract() -> Iterator[Batch]:
    for value in (1, 2, 3):
        yield [{"value": value}]


@task(batch=True, depends_on=("extract",))
def transform(batch: Batch) -> Batch:
    return [{"value": int(record["value"]) * 2} for record in batch]


@task(depends_on=("transform",))
def load(batches: Iterable[Batch]) -> list[int]:
    return [int(batch[0]["value"]) for batch in batches]


pipeline = Pipeline()
pipeline.add(load)
pipeline.add(transform)
pipeline.add(extract)
results = pipeline.run()
```

`results` contains the result of every job by name. The pipeline rejects
unknown dependencies, duplicate job names, and cyclic dependencies.

Batch tasks are explicit. A source declared with `@task(batch=True)` and no
dependencies returns an iterable of `Batch` values. A dependent batch task takes
one `Batch` and returns one `Batch`; the pipeline applies it lazily to each
input batch. A regular downstream task can consume the resulting
`Iterable[Batch]` as a sink. Batch streams must have one downstream consumer and
must be fully consumed during the run, preventing implicit fan-out or
materialization. Batch task functions are synchronous and can be used with
either `run()` or `run_async()`.

Keep these limitations in mind:

- The result of a batch task in `results` is an already consumed stream. Use the
  result of the downstream sink instead.
- A sink that combines two streams should use `zip(left, right, strict=True)`.
  Plain `zip()` stops without exhausting the second stream, even when both have
  the same length, and the run fails.
- An incomplete stream is detected after the tasks have run. Files or database
  rows already written by a sink are not rolled back.
- Durations of batch tasks and sinks include time spent in upstream stages, so
  they must not be summed.

Run the example with:

```bash
just example pipeline.py
```

## Development Plan

### 1. Base Architecture and Data Streaming — Complete

Create `BaseExtractor`, `BaseTransformer`, and `BaseLoader` using abstract base
classes. Add batch-oriented processing based on generators and `yield`.

The current implementation includes in-memory components and a tested manual
pipeline.

### 2. Dependency-Aware Pipeline — Complete

Add `@task`, `Pipeline.add()`, dependency graph construction, DAG validation,
topological execution, and result passing between dependent jobs.

### 3. Data Components — Complete

Add reusable CSV and SQL extractors, data-cleaning and filtering transformers,
and JSON or database loaders. These components are available from the
`workflow_engine.data` package and the top-level package exports.

The CSV extractor and JSON loader default to UTF-8; pass `encoding` to either
component when a different encoding is needed.

### 4. Workflow Engine — Complete

Integrate the existing extract-transform-load components into task
workflows, expose the dependency graph, run independent tasks concurrently
through `asyncio`, and report per-task and pipeline execution metrics.

### 5. Testing and CLI Demo — Complete

Test graph execution, concurrency, failures, metrics, and CLI behavior
with `pytest`. The CLI runs Python workflow modules and displays the dependency
graph, task logs, execution times, and pipeline status.

## License

This project is currently intended for educational and demonstration purposes.
