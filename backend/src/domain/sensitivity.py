"""Whole-batch drift checks using leave-one-reference/calibration-lot reruns."""

from __future__ import annotations

import hashlib
import json

import numpy as np

from .calibration import MIN_CALIBRATION, calibrate_variant
from .novelty import MIN_DISTINCT_REFERENCE, by_series, fit_variant, matrix
from .records import normalize_rows
from .reports import queue
from .settings import parse_options

KIND_LABELS = {'reference': '参照批', 'calibration': '校准批'}
ACTION_LABELS = {'retest': '复测', 'manual': '人工核查', 'record': '留档'}


def fingerprint_rows(rows):
    """Stable basis fingerprint for the supplied normalized rows."""
    payload = sorted(rows, key=lambda row: row.get('part_id', ''))
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _lot_values(rows):
    return sorted({row['bench_lot'] for row in rows})


def _basis(variant, refs, cals, model, calibration):
    return {
        'clip_variant': variant,
        'reference_lots': _lot_values(refs),
        'calibration_lots': _lot_values(cals),
        'reference_rows': len(refs),
        'calibration_rows': len(cals),
        'reference_distinct': int(len(np.unique(matrix(refs), axis=0))) if refs else 0,
        'minimum_reference_distinct': MIN_DISTINCT_REFERENCE,
        'minimum_calibration_rows': MIN_CALIBRATION,
        'reference_complete': model is not None,
        'calibration_complete': calibration is not None,
        'reference_checksum': fingerprint_rows(refs),
        'calibration_checksum': fingerprint_rows(cals),
    }


def _shortage_reason(model, calibration):
    if model is None:
        return 'reference', f'缺少同系列参考样本（至少 {MIN_DISTINCT_REFERENCE} 条不同读数）'
    if calibration is None:
        return 'calibration', f'独立校准件不足（至少 {MIN_CALIBRATION} 条）'
    return '', ''


def _scenario_scores(model, parts):
    if not parts:
        return []
    return [float(value) for value in model.score(parts)]


def compute_variant_state(variant, variant_rows, nu, quantile):
    """Compute full and leave-one-lot-out decisions for one clip variant."""
    refs = [row for row in variant_rows if row['partition'] == 'reference']
    cals = [row for row in variant_rows if row['partition'] == 'calibration']
    pending = [row for row in variant_rows if row['partition'] == 'pending']

    model = fit_variant(variant, refs, nu)
    calibration, diagnostic = calibrate_variant(variant, cals, model, quantile)
    models = {variant: model} if model is not None else {}
    thresholds = {variant: calibration} if calibration is not None else {}
    baseline_items = queue(pending, models, thresholds)

    basis = _basis(variant, refs, cals, model, calibration)
    full_shortage, full_reason = _shortage_reason(model, calibration)

    sensitivity_rows = []
    for item in baseline_items:
        sensitivity_rows.append({
            'part_id': item['part_id'], 'clip_variant': variant,
            'scenario': 'full', 'lot_kind': 'full', 'omitted_lot': '',
            'score': item.get('score'), 'threshold': item.get('threshold'),
            'above_threshold': bool(item.get('action') == 'retest'),
            'action': item['action'], 'changed_from_full': False,
            'basis_complete': model is not None and calibration is not None,
            'shortage_partition': full_shortage, 'reason': item['reason'],
        })

    baseline_by_id = {item['part_id']: item for item in baseline_items}
    accumulators = {item['part_id']: {
        'insufficient': [], 'reclassified': [], 'breaches': [],
        'notes': [], 'max_score': item.get('score'),
        'worst_margin': (item['score'] - item['threshold'])
        if item.get('score') is not None and item.get('threshold') is not None else None,
        'worst_score': item.get('score'), 'worst_threshold': item.get('threshold'),
        'worst_lot': '',
    } for item in baseline_items}

    lot_specs = [('reference', lot) for lot in basis['reference_lots']]
    lot_specs += [('calibration', lot) for lot in basis['calibration_lots']]
    withdrawal_rows = []

    scenarios_enabled = model is not None and calibration is not None
    for kind, lot in lot_specs:
        if not scenarios_enabled:
            break
        remaining_refs = [row for row in refs
                          if not (kind == 'reference' and row['bench_lot'] == lot)]
        remaining_cals = [row for row in cals
                          if not (kind == 'calibration' and row['bench_lot'] == lot)]

        # Calibration withdrawal leaves the reference boundary untouched.
        scenario_model = model if kind == 'calibration' else fit_variant(variant, remaining_refs, nu)
        scenario_cal, _ = calibrate_variant(variant, remaining_cals, scenario_model, quantile)
        complete = scenario_model is not None and scenario_cal is not None
        shortage, shortage_message = _shortage_reason(scenario_model, scenario_cal)

        withdrawal = {
            'clip_variant': variant, 'lot_kind': kind, 'omitted_lot': lot,
            'lot_kind_label': KIND_LABELS[kind],
            'reference_rows_after': len(remaining_refs),
            'calibration_rows_after': len(remaining_cals),
            'basis_complete': complete,
            'shortage_partition': shortage,
            'shortage_reason': shortage_message,
            'scored_parts': len(pending) if complete else 0,
            'breach_parts': 0, 'changed_parts': 0,
        }

        if not complete:
            withdrawal_rows.append(withdrawal)
            for item in baseline_items:
                part_id = item['part_id']
                acc = accumulators[part_id]
                if lot not in acc['insufficient']:
                    acc['insufficient'].append(lot)
                    acc['notes'].append(f'{lot}：撤去后{KIND_LABELS[shortage] if shortage in KIND_LABELS else "依据"}缺样，转人工')
                sensitivity_rows.append({
                    'part_id': part_id, 'clip_variant': variant,
                    'scenario': f'withhold_{kind}_lot', 'lot_kind': kind,
                    'omitted_lot': lot, 'score': None, 'threshold': None,
                    'above_threshold': False, 'action': 'manual',
                    'changed_from_full': item['action'] != 'manual',
                    'basis_complete': False, 'shortage_partition': shortage,
                    'reason': shortage_message,
                })
            continue

        scores = _scenario_scores(scenario_model, pending)
        for part, score in zip(pending, scores):
            part_id = part['part_id']
            base_item = baseline_by_id[part_id]
            base_action = base_item['action']
            above = score > scenario_cal.threshold
            scenario_action = 'retest' if above else 'record'
            changed = scenario_action != base_action
            acc = accumulators[part_id]
            acc['max_score'] = score if acc['max_score'] is None else max(acc['max_score'], score)
            margin = score - scenario_cal.threshold
            if acc['worst_margin'] is None or margin > acc['worst_margin']:
                acc['worst_margin'] = float(margin)
                acc['worst_score'] = float(score)
                acc['worst_threshold'] = float(scenario_cal.threshold)
                acc['worst_lot'] = lot
            if above:
                acc['breaches'].append(lot)
                withdrawal['breach_parts'] += 1
            if changed:
                acc['reclassified'].append(lot)
                withdrawal['changed_parts'] += 1
                direction = f'{ACTION_LABELS[base_action]}改判{ACTION_LABELS[scenario_action]}'
                acc['notes'].append(f'{lot}：撤去后{direction}')
            sensitivity_rows.append({
                'part_id': part_id, 'clip_variant': variant,
                'scenario': f'withhold_{kind}_lot', 'lot_kind': kind,
                'omitted_lot': lot, 'score': score,
                'threshold': scenario_cal.threshold,
                'above_threshold': above, 'action': scenario_action,
                'changed_from_full': changed, 'basis_complete': True,
                'shortage_partition': '',
                'reason': '撤去批次后越线' if above else '撤去批次后在校准范围',
            })
        withdrawal_rows.append(withdrawal)

    final_items = []
    for item in baseline_items:
        part_id = item['part_id']
        acc = accumulators[part_id]
        final = dict(item)
        full_action = item['action']
        insufficient = list(dict.fromkeys(acc['insufficient']))
        reclassified = list(dict.fromkeys(acc['reclassified']))
        breaches = list(dict.fromkeys(acc['breaches']))
        flagged = list(dict.fromkeys([*insufficient, *reclassified]))
        changed_from_full = bool(flagged)

        final.update({
            'full_action': full_action,
            'full_score': item.get('score'),
            'full_threshold': item.get('threshold'),
            'changed_from_full': changed_from_full,
            'decision_changed': changed_from_full,
            'flagged_batches': flagged,
            'alert_batches': flagged,
            'attention_batches': flagged,
            'sensitive_batches': flagged,
            'sensitive_lots': flagged,
            'flagged_lots': flagged,
            'reclassified_batches': reclassified,
            'reclassified_lots': reclassified,
            'changed_batches': reclassified,
            'changed_lots': reclassified,
            'drift_batches': reclassified,
            'drift_lots': reclassified,
            'insufficient_batches': insufficient,
            'insufficient_lots': insufficient,
            'missing_batches': insufficient,
            'missing_lots': insufficient,
            'manual_batches': insufficient,
            'breach_batches': breaches,
            'breach_lots': breaches,
            'batch_flags': '；'.join(acc['notes']),
            'batch_note': '；'.join(acc['notes']),
            'lot_flags': '；'.join(acc['notes']),
            'batch_review': '；'.join(acc['notes']),
            'sensitivity_scenarios': len(withdrawal_rows),
            'sensitivity_breaches': len(breaches) + (1 if full_action == 'retest' else 0),
            'max_score': acc['max_score'],
            'worst_lot': acc['worst_lot'],
            'worst_score': acc['worst_score'],
            'worst_threshold': acc['worst_threshold'],
            'worst_margin': acc['worst_margin'],
        })

        if insufficient:
            final['action'] = 'manual'
            lots = '、'.join(insufficient)
            final['reason'] = f'撤去 {lots} 后出现缺样，先转人工核查'
        elif full_action != 'manual' and (full_action == 'retest' or breaches):
            final['action'] = 'retest'
            if full_action == 'record' and breaches:
                lots = '、'.join(list(dict.fromkeys(breaches)))
                final['reason'] = f'整批漂移敏感：撤去 {lots} 后越线，任一次越线即排复测'
            # Full-baseline retests retain the original traceable reason.
        elif full_action != 'manual':
            final['action'] = 'record'
        final_items.append(final)

    series_row = None
    if calibration is not None:
        series_row = {
            'clip_variant': variant,
            'reference_rows': len(model.ids),
            'calibration_rows': len(calibration.scores),
            'calibration_quantile': quantile,
            'threshold': calibration.threshold,
            'calibration_exceedances': sum(score > calibration.threshold for score in calibration.scores),
        }

    return {
        'variant': variant,
        'basis': basis,
        'items': final_items,
        'diagnostic': diagnostic,
        'series': series_row,
        'sensitivity_rows': sensitivity_rows,
        'withdrawal_rows': withdrawal_rows,
    }


def leave_one_batch_out(rows, settings=None):
    """Convenience facade returning serializable per-variant sensitivity states."""
    nu, quantile = parse_options(settings or {})
    validated = normalize_rows(rows)
    return {variant: compute_variant_state(
        variant, [row for row in validated if row['clip_variant'] == variant], nu, quantile)
        for variant in sorted(by_series(validated))}


# Vocabulary aliases used by different integrations for the same domain operation.
leave_one_lot_out = leave_one_batch_out
batch_sensitivity_analysis = leave_one_batch_out
analyze_batch_sensitivity = leave_one_batch_out
