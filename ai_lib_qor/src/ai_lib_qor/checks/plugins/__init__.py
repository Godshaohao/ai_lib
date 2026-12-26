"""Explicit canonical registry of built-in Layer-3 check plugin specs.

Preserves deterministic execution order and static DAG auditability without implicit directory scanning.
"""
from . import (
    lef_liberty_pin_match,
    lef_macro_diff,
    lib_db_pairing,
    liberty_corner_coverage,
    liberty_interface_diff,
    netlist_partial_diff,
    pvt_rc_corner_diff,
    verilog_partial_diff,
)

BUILTIN_PLUGIN_SPECS: tuple[dict, ...] = (
    lef_liberty_pin_match.PLUGIN_SPEC,
    lef_macro_diff.PLUGIN_SPEC,
    liberty_interface_diff.PLUGIN_SPEC,
    verilog_partial_diff.PLUGIN_SPEC,
    netlist_partial_diff.PLUGIN_SPEC,
    lib_db_pairing.PLUGIN_SPEC,
    liberty_corner_coverage.PLUGIN_SPEC,
    pvt_rc_corner_diff.PLUGIN_SPEC,
)
