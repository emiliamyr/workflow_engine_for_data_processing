"""Example workflow module for the command-line interface."""

from collections.abc import Iterable, Iterator

from workflow_engine import (
    CleanRecordsTransformer,
    InMemoryExtractor,
    ListLoader,
    Pipeline,
    SelectColumnsTransformer,
    task,
)
from workflow_engine.base import Batch, Record


@task(batch=True)
def extract() -> Iterator[Batch]:
    """Extract sample records in batches."""
    yield from InMemoryExtractor(
        [
            {"name": " Ada ", "role": " engineer "},
            {"name": "Grace", "role": " scientist "},
        ],
    ).extract(batch_size=1)


@task(batch=True, depends_on=("extract",))
def clean(batch: Batch) -> Batch:
    """Clean one batch of extracted records."""
    return CleanRecordsTransformer().transform(batch)


@task(batch=True, depends_on=("clean",))
def select(batch: Batch) -> Batch:
    """Select fields to include in the output."""
    return SelectColumnsTransformer(["name"]).transform(batch)


@task(depends_on=("select",))
def load(batches: Iterable[Batch]) -> list[Record]:
    """Collect all records into the final result."""
    return ListLoader().load(batches)


def build_pipeline() -> Pipeline:
    """Build the example extract-transform-load workflow."""
    pipeline = Pipeline()
    pipeline.add(load)
    pipeline.add(select)
    pipeline.add(clean)
    pipeline.add(extract)
    return pipeline
