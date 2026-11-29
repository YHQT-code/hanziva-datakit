"""Local processing budgets and input size checks."""

from contextlib import closing

import pyarrow.parquet as pq

MAX_PROCESSING_BYTES = 512 * 1024 * 1024
MAX_REPORT_BYTES = 512 * 1024 * 1024
MAX_REPORT_ROWS = 1_000_000
MAX_COMPARISON_RECEIPT_BYTES = 1024 * 1024


class ProcessingLimit(ValueError):
    """A requested transformation exceeds the local processing budget."""


def parquet_uncompressed_bytes(path):
    """Sum the uncompressed storage sizes declared in the Parquet footer."""
    with closing(pq.ParquetFile(path)) as parquet:
        metadata = parquet.metadata
        return sum(metadata.row_group(index).total_byte_size for index in range(metadata.num_row_groups))
