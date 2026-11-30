"""Dependency-aware execution of decorated workflow jobs."""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Literal

import networkx as nx

from workflow_engine.tasks import Task

logger = logging.getLogger(__name__)

TaskStatus = Literal["pending", "running", "succeeded", "failed", "skipped"]
PipelineStatus = Literal["succeeded", "failed"]


@dataclass(frozen=True, slots=True)
class TaskReport:
    """Execution status and timing for one workflow task.

    For batch tasks and for tasks consuming a batch stream, the duration is
    inclusive: it contains the time spent pulling batches from upstream stages.
    Task durations therefore must not be summed.
    """

    name: str
    status: TaskStatus
    duration_seconds: float | None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class PipelineReport:
    """Overall status, timing, and task reports for one pipeline run."""

    status: PipelineStatus
    duration_seconds: float
    tasks: tuple[TaskReport, ...]


@dataclass(slots=True)
class _TaskState:
    status: TaskStatus = "pending"
    duration_seconds: float | None = None
    error: str | None = None


class Pipeline:
    """Build and execute a directed acyclic graph of jobs."""

    def __init__(self) -> None:
        """Initialize an empty pipeline."""
        self._jobs: dict[str, Task] = {}
        self.last_report: PipelineReport | None = None

    def add(self, job: Task) -> None:
        """Add a uniquely named job to the pipeline.

        Args:
            job: Task to add.
        """
        name = job.task_spec.name
        if name in self._jobs:
            raise ValueError(f"job already added: {name}")
        self._jobs[name] = job

    def dependency_graph(self) -> dict[str, tuple[str, ...]]:
        """Return each task's direct dependencies after validating the graph.

        Returns:
            A mapping from task names to their prerequisite task names.
        """
        execution_order = self._execution_order()
        return {
            name: self._jobs[name].task_spec.dependencies for name in execution_order
        }

    def batch_jobs(self) -> tuple[str, ...]:
        """Return the names of tasks that produce or transform batch streams.

        Returns:
            Names of tasks configured for batch processing.
        """
        return tuple(name for name, job in self._jobs.items() if job.task_spec.batch)

    def run(self) -> dict[str, object]:
        """Execute jobs sequentially in dependency order.

        Returns:
            Results keyed by job name. The result of a batch job is its stream,
            which has already been consumed when this method returns.
        """
        self.last_report = None
        execution_order = self._execution_order()
        states = {name: _TaskState() for name in execution_order}
        results: dict[str, object] = {}
        started_at = time.perf_counter()
        status: PipelineStatus = "failed"

        try:
            self._execute_sync_jobs(execution_order, states, results)
            self._ensure_batch_streams_consumed(states)
            status = "succeeded"
            return results
        finally:
            if status == "failed":
                self._close_batch_streams(results)
                self._skip_unfinished(states)
            self.last_report = self._make_report(
                status,
                time.perf_counter() - started_at,
                states,
            )

    async def run_async(self) -> dict[str, object]:
        """Execute independent jobs concurrently while awaiting dependencies.

        Asynchronous task functions can run concurrently. Synchronous task
        functions run inline on the event loop.

        Returns:
            Results keyed by job name. The result of a batch job is its stream,
            which has already been consumed when this method returns.
        """
        self.last_report = None
        execution_order = self._execution_order()
        states = {name: _TaskState() for name in execution_order}
        results: dict[str, object] = {}
        started_at = time.perf_counter()
        status: PipelineStatus = "failed"
        interruption_error: str | None = None
        executions: dict[str, asyncio.Task[object]] = {}

        try:
            outcomes = await self._execute_async_jobs(
                execution_order,
                executions,
                states,
                results,
            )
            self._raise_async_failures(execution_order, states, outcomes)
            self._ensure_batch_streams_consumed(states)
            status = "succeeded"
            return results
        except asyncio.CancelledError:
            interruption_error = "Pipeline execution was cancelled."
            raise
        finally:
            self._finish_async_run(
                status,
                started_at,
                states,
                results,
                interruption_error,
            )

    def _finish_async_run(
        self,
        status: PipelineStatus,
        started_at: float,
        states: dict[str, _TaskState],
        results: dict[str, object],
        interruption_error: str | None,
    ) -> None:
        """Close streams and record the final asynchronous pipeline report.

        Args:
            status: Final pipeline status.
            started_at: Monotonic start time.
            states: Final state of each task.
            results: Results retained when execution stopped.
            interruption_error: Optional cancellation or interruption description.
        """
        if status == "failed":
            self._close_batch_streams(results)
            self._skip_unfinished(states, interruption_error)
        self.last_report = self._make_report(
            status,
            time.perf_counter() - started_at,
            states,
        )

    def _execute_sync_jobs(
        self,
        execution_order: list[str],
        states: dict[str, _TaskState],
        results: dict[str, object],
    ) -> None:
        """Execute all synchronous jobs in dependency order.

        Args:
            execution_order: Task names in dependency order.
            states: Mutable execution states keyed by task name.
            results: Shared results keyed by task name.
        """
        for name in execution_order:
            job = self._jobs[name]
            dependency_results = [
                results[dependency] for dependency in job.task_spec.dependencies
            ]
            state = states[name]
            if job.task_spec.batch:
                results[name] = self._batch_task_result(
                    job,
                    dependency_results,
                    state,
                )
                continue
            results[name] = self._run_sync_job(job, dependency_results, state)

    def _run_sync_job(
        self,
        job: Task,
        dependency_results: list[object],
        state: _TaskState,
    ) -> object:
        """Execute one synchronous task and record its timing and status.

        Args:
            job: Task to execute.
            dependency_results: Results from prerequisite tasks.
            state: Mutable execution state for the task.

        Returns:
            The task result.

        Raises:
            TypeError: If the task is asynchronous.
            Exception: If the task function raises.
        """
        name = job.task_spec.name
        state.status = "running"
        logger.info("Starting task %s", name)
        started_at = time.perf_counter()
        try:
            result = job(*dependency_results)
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise TypeError(f"task '{name}' is asynchronous; use run_async()")
            state.status = "succeeded"
            logger.info(
                "Finished task %s in %.3f seconds",
                name,
                time.perf_counter() - started_at,
            )
            return result
        except Exception as error:
            state.status = "failed"
            state.error = f"{type(error).__name__}: {error}"
            logger.exception("Task %s failed", name)
            raise
        finally:
            state.duration_seconds = time.perf_counter() - started_at

    async def _execute_async_jobs(
        self,
        execution_order: list[str],
        executions: dict[str, asyncio.Task[object]],
        states: dict[str, _TaskState],
        results: dict[str, object],
    ) -> tuple[object, ...]:
        """Start and gather independent asynchronous task executions.

        Args:
            execution_order: Task names in dependency order.
            executions: Destination mapping for running task executions.
            states: Mutable execution states keyed by task name.
            results: Shared results keyed by task name.

        Returns:
            Outcomes gathered for each task.
        """
        for name in execution_order:
            executions[name] = asyncio.create_task(
                self._execute_async_task(name, executions, states, results),
                name=name,
            )
        outcomes = await asyncio.gather(
            *executions.values(),
            return_exceptions=True,
        )
        return tuple(outcomes)

    async def _execute_async_task(
        self,
        name: str,
        executions: dict[str, asyncio.Task[object]],
        states: dict[str, _TaskState],
        results: dict[str, object],
    ) -> object:
        """Execute one task after all of its dependencies complete.

        Args:
            name: Name of the task to execute.
            executions: Dependency tasks keyed by task name.
            states: Mutable execution states keyed by task name.
            results: Results collected from completed tasks.

        Returns:
            The task result or batch stream.
        """
        job = self._jobs[name]
        state = states[name]
        dependency_results = await self._await_dependencies(
            job,
            executions,
            state,
        )
        if job.task_spec.batch:
            result = self._batch_task_result(job, dependency_results, state)
            results[name] = result
            return result
        return await self._run_async_job(job, dependency_results, state, results)

    @staticmethod
    async def _await_dependencies(
        job: Task,
        executions: dict[str, asyncio.Task[object]],
        state: _TaskState,
    ) -> list[object]:
        """Await a task's dependencies and record dependency failures.

        Args:
            job: Task whose dependencies should be awaited.
            executions: Running task executions keyed by name.
            state: Mutable execution state for the dependent task.

        Returns:
            Dependency results in declaration order.

        Raises:
            asyncio.CancelledError: If the dependency wait is cancelled.
            Exception: If a dependency fails.
        """
        try:
            return list(
                await asyncio.gather(
                    *(
                        executions[dependency]
                        for dependency in job.task_spec.dependencies
                    ),
                )
            )
        except asyncio.CancelledError:
            state.status = "skipped"
            state.error = "A dependency was cancelled."
            raise
        except Exception as error:
            state.status = "skipped"
            state.error = f"Dependency failed: {type(error).__name__}: {error}"
            logger.warning(
                "Skipping task %s because a dependency failed",
                job.task_spec.name,
            )
            raise

    async def _run_async_job(
        self,
        job: Task,
        dependency_results: list[object],
        state: _TaskState,
        results: dict[str, object],
    ) -> object:
        """Execute one non-batch task asynchronously and record it.

        Args:
            job: Task to execute.
            dependency_results: Results from prerequisite tasks.
            state: Mutable execution state for the task.
            results: Results collected for the pipeline.

        Returns:
            The task result.
        """
        name = job.task_spec.name
        state.status = "running"
        logger.info("Starting task %s", name)
        started_at = time.perf_counter()
        try:
            result = await self._execute_async_job(job, *dependency_results)
        except asyncio.CancelledError:
            state.status = "skipped"
            state.error = "Task execution was cancelled."
            raise
        except Exception as error:
            state.status = "failed"
            state.error = f"{type(error).__name__}: {error}"
            logger.exception("Task %s failed", name)
            raise
        else:
            results[name] = result
            state.status = "succeeded"
            logger.info(
                "Finished task %s in %.3f seconds",
                name,
                time.perf_counter() - started_at,
            )
            return result
        finally:
            state.duration_seconds = time.perf_counter() - started_at

    @staticmethod
    def _raise_async_failures(
        execution_order: list[str],
        states: dict[str, _TaskState],
        outcomes: tuple[object, ...] | list[object],
    ) -> None:
        """Raise the first failed or cancelled asynchronous task.

        Args:
            execution_order: Dependency-ordered task names.
            states: Final state of each task.
            outcomes: Gathered task outcomes.

        Raises:
            BaseException: A task failure or cancellation.
        """
        for name, outcome in zip(execution_order, outcomes, strict=True):
            if states[name].status == "failed" and isinstance(outcome, BaseException):
                raise outcome
            if isinstance(outcome, asyncio.CancelledError):
                raise outcome

    @staticmethod
    def _skip_unfinished(
        states: dict[str, _TaskState],
        error: str | None = None,
    ) -> None:
        """Mark tasks without a final status as skipped.

        Args:
            states: Current execution state for every pipeline task.
            error: Optional interruption or cancellation description to record.
        """
        for state in states.values():
            if state.status in ("pending", "running"):
                state.status = "skipped"
                state.error = error

    @staticmethod
    async def _execute_async_job(job: Task, *args: object) -> object:
        """Call a task and await it when it returns an awaitable.

        Args:
            job: Task to execute.
            *args: Results of the task's dependencies.

        Returns:
            The task's synchronous or awaited result.
        """
        result = job(*args)
        if inspect.isawaitable(result):
            return await result
        return result

    @staticmethod
    def _make_report(
        status: PipelineStatus,
        duration_seconds: float,
        states: dict[str, _TaskState],
    ) -> PipelineReport:
        """Build an immutable report from the pipeline execution state.

        Args:
            status: Final pipeline status.
            duration_seconds: Total pipeline execution time.
            states: Final state of each task.

        Returns:
            The pipeline report for the completed execution.
        """
        return PipelineReport(
            status=status,
            duration_seconds=duration_seconds,
            tasks=tuple(
                TaskReport(
                    name=name,
                    status=state.status,
                    duration_seconds=state.duration_seconds,
                    error=state.error,
                )
                for name, state in states.items()
            ),
        )

    def _batch_task_result(
        self,
        job: Task,
        dependency_results: list[object],
        state: _TaskState,
    ) -> Iterator[object]:
        """Create a tracked batch stream for a batch task.

        Args:
            job: Batch task to execute.
            dependency_results: Results from the task's dependencies.
            state: Mutable execution state for the task.

        Returns:
            A tracked iterator over the task's result batches.
        """
        name = job.task_spec.name
        if dependency_results:
            batches = self._map_batches(job, dependency_results[0])
        else:
            batches = self._source_batches(job)
        return self._track_batch_stream(name, batches, state)

    def _source_batches(self, job: Task) -> Iterator[object]:
        """Execute a source batch task and validate its batch stream.

        Args:
            job: Batch task that has no dependencies.

        Yields:
            Validated result batches.

        Raises:
            TypeError: If the task is asynchronous or returns invalid batches.
        """
        name = job.task_spec.name
        source = self._require_synchronous(job(), name)
        yield from self._iter_batches(source, name)

    def _map_batches(self, job: Task, batches: object) -> Iterator[object]:
        """Apply a batch task to each batch in an upstream stream.

        Args:
            job: Batch task to execute.
            batches: Upstream batch stream.

        Yields:
            The task's result for each input batch.

        Raises:
            TypeError: If an input or result is not a valid batch.
        """
        name = job.task_spec.name
        for batch in self._iter_batches(batches, name):
            result = self._require_synchronous(job(batch), name)
            if not isinstance(result, list):
                raise TypeError(f"batch task '{name}' must return a batch")
            yield result

    @staticmethod
    def _iter_batches(batches: object, name: str) -> Iterator[list[object]]:
        """Validate and yield batches from an iterable.

        Args:
            batches: Candidate batch stream.
            name: Name of the task producing the stream.

        Yields:
            Validated lists of batch records.

        Raises:
            TypeError: If the stream or one of its batches is invalid.
        """
        if not isinstance(batches, Iterable) or isinstance(batches, (str, bytes)):
            raise TypeError(f"batch task '{name}' requires an iterable of batches")
        for batch in batches:
            if not isinstance(batch, list):
                raise TypeError(
                    f"batch task '{name}' received a value that is not a batch"
                )
            yield batch

    @staticmethod
    def _require_synchronous(result: object, name: str) -> object:
        """Reject asynchronous results for synchronous batch tasks.

        Args:
            result: Value returned by a batch task.
            name: Name of the batch task.

        Returns:
            The original synchronous result.

        Raises:
            TypeError: If the result is awaitable.
        """
        if inspect.isawaitable(result):
            if inspect.iscoroutine(result):
                result.close()
            raise TypeError(f"batch task '{name}' must return synchronously")
        return result

    @staticmethod
    def _track_batch_stream(
        name: str,
        batches: Iterable[object],
        state: _TaskState,
    ) -> Iterator[object]:
        """Wrap a batch stream with task execution tracking.

        Args:
            name: Name of the batch task.
            batches: Batch iterator to wrap.
            state: Mutable execution state for the task.

        Returns:
            A tracked batch-stream iterator.
        """

        def track() -> Iterator[object]:
            """Yield a tracked batch stream."""
            yield from Pipeline._consume_tracked_batches(name, batches, state)

        return track()

    @staticmethod
    def _consume_tracked_batches(
        name: str,
        batches: Iterable[object],
        state: _TaskState,
    ) -> Iterator[object]:
        """Consume a batch stream while recording timing and status.

        Args:
            name: Name of the batch task.
            batches: Batch iterator to consume.
            state: Mutable execution state for the task.

        Yields:
            Validated batches produced by the task.
        """
        state.status = "running"
        logger.info("Starting task %s", name)
        completed = False
        active_seconds = 0.0
        iterator = iter(batches)
        try:
            while True:
                step_started_at = time.perf_counter()
                try:
                    batch = next(iterator)
                except StopIteration:
                    active_seconds += time.perf_counter() - step_started_at
                    break
                active_seconds += time.perf_counter() - step_started_at
                yield batch

            completed = True
            state.status = "succeeded"
            logger.info("Finished task %s in %.3f seconds", name, active_seconds)
        except Exception as error:
            state.status = "failed"
            state.error = f"{type(error).__name__}: {error}"
            logger.exception("Task %s failed", name)
            raise
        finally:
            state.duration_seconds = active_seconds
            if not completed and state.status == "running":
                state.status = "failed"
                state.error = "Batch stream was not fully consumed."

    def _ensure_batch_streams_consumed(
        self,
        states: dict[str, _TaskState],
    ) -> None:
        """Fail if a batch stream was left unconsumed.

        Args:
            states: Final state of each task.

        Raises:
            RuntimeError: If one or more batch streams were not consumed.
        """
        unconsumed = [
            name
            for name, job in self._jobs.items()
            if job.task_spec.batch and states[name].status != "succeeded"
        ]
        if not unconsumed:
            return

        for name in unconsumed:
            state = states[name]
            if state.status in ("pending", "running"):
                state.status = "failed"
                state.error = "Batch stream was not fully consumed."
        names = ", ".join(
            f"{name} ({states[name].error})"
            if states[name].error != "Batch stream was not fully consumed."
            else name
            for name in unconsumed
        )
        raise RuntimeError(f"batch task streams were not fully consumed: {names}")

    def _close_batch_streams(self, results: dict[str, object]) -> None:
        """Close any batch streams retained in pipeline results.

        Args:
            results: Task results produced before execution stopped.
        """
        for name, result in results.items():
            if not self._jobs[name].task_spec.batch:
                continue
            close = getattr(result, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    # Cleanup must not hide the original error or stop the report.
                    logger.exception("Could not close batch stream %s", name)

    def _execution_order(self) -> list[str]:
        """Validate the job graph and return a valid execution order.

        Returns:
            Task names in dependency order.

        Raises:
            ValueError: If the graph is cyclic or batch-stream constraints fail.
        """
        graph = self._build_graph()
        try:
            execution_order = list(nx.topological_sort(graph))
        except nx.NetworkXUnfeasible:
            raise ValueError("pipeline dependencies must be acyclic") from None
        for name in execution_order:
            downstream_is_batch = any(
                self._jobs[child].task_spec.batch for child in graph.successors(name)
            )
            job = self._jobs[name]
            if job.task_spec.batch and job.task_spec.dependencies:
                dependency = job.task_spec.dependencies[0]
                if not self._jobs[dependency].task_spec.batch:
                    raise ValueError(
                        f"batch task '{name}' must depend on a batch task",
                    )
            if (job.task_spec.batch or downstream_is_batch) and graph.out_degree(
                name
            ) != 1:
                raise ValueError(
                    f"batch stream from job '{name}' must have exactly one "
                    "downstream consumer",
                )
        return execution_order

    def _build_graph(self) -> nx.DiGraph[str]:
        """Build the dependency graph for registered jobs.

        Returns:
            A directed graph of job dependencies.
        """
        graph: nx.DiGraph[str] = nx.DiGraph()
        graph.add_nodes_from(self._jobs)

        for name, job in self._jobs.items():
            for dependency in job.task_spec.dependencies:
                if dependency not in self._jobs:
                    raise ValueError(
                        f"job '{name}' depends on unknown job '{dependency}'",
                    )
                graph.add_edge(dependency, name)

        return graph
