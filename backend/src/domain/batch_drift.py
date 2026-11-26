"""Public vocabulary alias for whole-batch drift sensitivity checks."""

from .project import changed_basis_variants, merge_reports, reanalyze
from .sensitivity import (
    analyze_batch_sensitivity,
    batch_sensitivity_analysis,
    compute_variant_state,
    fingerprint_rows,
    leave_one_batch_out,
    leave_one_lot_out,
)

__all__ = [
    'analyze_batch_sensitivity',
    'batch_sensitivity_analysis',
    'changed_basis_variants',
    'compute_variant_state',
    'fingerprint_rows',
    'leave_one_batch_out',
    'leave_one_lot_out',
    'merge_reports',
    'reanalyze',
]
