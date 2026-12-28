"""Stage 3: look for copied work. Start reading at ``pipeline.compare``."""

from .pipeline import compare, store_comparison_summary
from .same_score import compare_same_score

__all__ = ["compare", "compare_same_score", "store_comparison_summary"]
