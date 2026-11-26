"""Assemble reference, calibration, pending, and batch-drift steps for a worker run."""

from .calibration import calibrate
from .novelty import by_series, fit_models
from .fixtures import demo_rows
from .records import normalize_rows
from .reports import build_report
from .sensitivity import compute_variant_state, fingerprint_rows
from .settings import SPEC, parse_options

__all__ = ['SPEC', 'analyze', 'demo_rows', 'normalize_rows', 'reanalyze']


def _report_from_states(states, quantile, *, recomputed=None, reused=None):
    ordered_variants = sorted(states)
    items = [item for variant in ordered_variants for item in states[variant]['items']]
    action_rank = {'retest': 0, 'manual': 1, 'record': 2}
    items.sort(key=lambda row: (action_rank[row['action']], row['part_id']))

    diagnostic = [row for variant in ordered_variants for row in states[variant]['diagnostic']]
    series_rows = [states[variant]['series'] for variant in ordered_variants
                   if states[variant].get('series') is not None]
    sensitivity_rows = [row for variant in ordered_variants
                        for row in states[variant]['sensitivity_rows']]
    withdrawal_rows = [row for variant in ordered_variants
                       for row in states[variant]['withdrawal_rows']]
    basis = {variant: states[variant]['basis'] for variant in ordered_variants}
    report = build_report(
        items, diagnostic, quantile=quantile, series_rows=series_rows,
        sensitivity_rows=sensitivity_rows, withdrawal_rows=withdrawal_rows, basis=basis,
        recomputed_variants=sorted(recomputed or []), reused_variants=sorted(reused or []))
    # The state is deliberately JSON-safe; workers persist it to enable partial recomputation.
    report['variant_states'] = {variant: {
        'basis': states[variant]['basis'],
        'items': states[variant]['items'],
        'diagnostic': states[variant]['diagnostic'],
        'series': states[variant]['series'],
        'sensitivity_rows': states[variant]['sensitivity_rows'],
        'withdrawal_rows': states[variant]['withdrawal_rows'],
    } for variant in ordered_variants}
    report['basis_complete'] = True
    return report


def analyze(rows, settings):
    nu, quantile = parse_options(settings)
    resolved_settings = {'nu': nu, 'reference_quantile': quantile}
    validated = normalize_rows(rows)
    variants = sorted(by_series(validated))
    states = {variant: compute_variant_state(
        variant, [row for row in validated if row['clip_variant'] == variant], nu, quantile)
        for variant in variants}

    has_model = any(state['basis']['reference_complete'] for state in states.values())
    has_threshold = any(state['series'] is not None for state in states.values())
    has_pending = any(row['partition'] == 'pending' for row in validated)
    if not has_pending and not has_model:
        # Preserve the original fail-fast contract when there is no handoff to route manually.
        fit_models([row for row in validated if row['partition'] == 'reference'], nu)
    if not has_pending and not has_threshold:
        calibrate([row for row in validated if row['partition'] == 'calibration'],
                  fit_models([row for row in validated if row['partition'] == 'reference'], nu),
                  quantile)
    report = _report_from_states(states, quantile, recomputed=variants, reused=[])
    report['settings'] = resolved_settings
    return report


def changed_basis_variants(rows, previous_report):
    """Return variants whose reference/calibration basis differs from a prior result."""
    validated = normalize_rows(rows)
    current = {}
    for variant, group in by_series(validated).items():
        refs = [row for row in group if row['partition'] == 'reference']
        cals = [row for row in group if row['partition'] == 'calibration']
        current[variant] = (fingerprint_rows(refs), fingerprint_rows(cals))

    previous_basis = (previous_report or {}).get('basis', {})
    changed = set()
    for variant, (ref_hash, cal_hash) in current.items():
        old = previous_basis.get(variant)
        if old is None or old.get('reference_checksum') != ref_hash or \
                old.get('calibration_checksum') != cal_hash:
            changed.add(variant)
    for variant in previous_basis:
        if variant not in current:
            changed.add(variant)
    return sorted(changed)


def reanalyze(rows, settings, changed_variants=None, previous_report=None):
    """Recompute only named variants and reuse JSON-safe state for all other variants."""
    nu, quantile = parse_options(settings)
    resolved_settings = {'nu': nu, 'reference_quantile': quantile}
    validated = normalize_rows(rows)
    grouped = by_series(validated)
    current_variants = set(grouped)
    previous_states = (previous_report or {}).get('variant_states', {})

    if changed_variants is None:
        changed = set(current_variants)
    else:
        changed = set(changed_variants)
        if not changed:
            changed = set(changed_basis_variants(validated, previous_report))

    # A settings change affects every boundary/threshold.
    old_settings = (previous_report or {}).get('settings')
    if old_settings is not None and old_settings != resolved_settings:
        changed = set(current_variants)

    states, reused, recomputed = {}, [], []
    for variant in sorted(current_variants):
        previous = previous_states.get(variant)
        if variant not in changed and previous is not None:
            states[variant] = previous
            reused.append(variant)
        else:
            states[variant] = compute_variant_state(variant, grouped[variant], nu, quantile)
            recomputed.append(variant)

    missing_state = {variant for variant in current_variants if variant not in states}
    for variant in sorted(missing_state):
        states[variant] = compute_variant_state(variant, grouped[variant], nu, quantile)
        recomputed.append(variant)

    report = _report_from_states(states, quantile, recomputed=recomputed, reused=reused)
    report['settings'] = resolved_settings
    report['basis_complete'] = current_variants <= set(report['variant_states'])
    return report


def merge_reports(current_report, incoming_report, variants, settings=None):
    """Merge only selected variant states into the newest stored report."""
    if not variants or not isinstance(current_report, dict):
        return incoming_report
    current_states = dict(current_report.get('variant_states') or {})
    incoming_states = (incoming_report or {}).get('variant_states') or {}
    if not current_states or not incoming_states:
        return incoming_report

    merged_states = {key: dict(value) for key, value in current_states.items()}
    recomputed = []
    for variant in variants:
        if variant in incoming_states:
            merged_states[variant] = incoming_states[variant]
            recomputed.append(variant)
        elif variant in merged_states:
            # A correction may move the only row out of an old variant.
            del merged_states[variant]
            recomputed.append(variant)

    resolved_settings = incoming_report.get('settings') if incoming_report else None
    if settings is not None:
        nu, quantile = parse_options(settings)
        resolved_settings = {'nu': nu, 'reference_quantile': quantile}
    elif resolved_settings is None:
        resolved_settings = {'nu': 0.12, 'reference_quantile': 0.92}
        quantile = 0.92
    else:
        quantile = resolved_settings['reference_quantile']

    report = _report_from_states(
        merged_states, quantile, recomputed=recomputed,
        reused=[variant for variant in sorted(merged_states) if variant not in recomputed])
    report['settings'] = resolved_settings
    report['basis_complete'] = True
    return report


# Requirement-vocabulary aliases.
recompute_affected_variants = reanalyze
recompute_stale_result = reanalyze
