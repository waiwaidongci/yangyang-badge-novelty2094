"""Build maintenance decisions with original readings and traceable nearest donors."""

from collections import Counter

from .novelty import by_series
from .settings import FIELDS


def queue(rows, models, thresholds):
    result = []
    for series, parts in by_series(rows).items():
        threshold = thresholds.get(series)
        if threshold is None:
            lack = '独立校准件不足' if series in models else '缺少同系列参考样本'
            result.extend(dict(part, score=None, threshold=None, nearest_part=None, nearest_distance=None,
                               neighbors=0, action='manual', reason=lack) for part in parts)
            continue
        model = models[series]
        for part, score, observed in zip(parts, model.score(parts), model.references(parts)):
            distance, nearest, support = observed
            action = 'retest' if score > threshold.threshold else 'record'
            result.append(dict(part, score=float(score), threshold=threshold.threshold, nearest_part=nearest,
                               nearest_distance=distance, neighbors=support, action=action,
                               reason='超过本系列复测分位' if action == 'retest' else '分数在校准范围'))
    return sorted(result, key=lambda row: ({'retest': 0, 'manual': 1, 'record': 2}[row['action']], row['part_id']))


def table(key, title, columns, rows):
    display_rows = []
    for row in rows:
        display = {}
        for column in columns:
            value = row.get(column, '')
            if isinstance(value, float):
                value = round(value, 8)
            display[column] = value
        display_rows.append(display)
    return {'key': key, 'title': title, 'columns': columns, 'rows': display_rows}


BADGE_COLUMNS = ['part_id', 'bench_lot', 'clip_variant', *FIELDS,
                 'score', 'threshold', 'nearest_part', 'nearest_distance', 'neighbors',
                 'action', 'reason', 'full_action', 'changed_from_full', 'decision_changed',
                 'batch_flags', 'batch_note', 'lot_flags', 'batch_review',
                 'flagged_batches', 'flagged_lots', 'alert_batches', 'attention_batches',
                 'sensitive_batches', 'sensitive_lots',
                 'reclassified_batches', 'reclassified_lots', 'changed_batches', 'changed_lots',
                 'drift_batches', 'drift_lots',
                 'insufficient_batches', 'insufficient_lots', 'missing_batches', 'missing_lots',
                 'manual_batches', 'breach_batches', 'breach_lots',
                 'sensitivity_scenarios', 'sensitivity_breaches', 'max_score',
                 'full_score', 'full_threshold', 'worst_lot', 'worst_score',
                 'worst_threshold', 'worst_margin']
SENSITIVITY_COLUMNS = ['part_id', 'clip_variant', 'scenario', 'lot_kind', 'omitted_lot',
                       'score', 'threshold', 'above_threshold', 'action',
                       'changed_from_full', 'basis_complete', 'shortage_partition', 'reason']
WITHDRAWAL_COLUMNS = ['clip_variant', 'lot_kind', 'omitted_lot', 'lot_kind_label',
                      'reference_rows_after', 'calibration_rows_after', 'basis_complete',
                      'shortage_partition', 'shortage_reason', 'scored_parts',
                      'breach_parts', 'changed_parts']


def build_report(items, diagnostic, models=None, thresholds=None, quantile=None, *,
                 series_rows=None, sensitivity_rows=None, withdrawal_rows=None, basis=None,
                 recomputed_variants=None, reused_variants=None):
    counts = Counter(row['action'] for row in items)
    if series_rows is None:
        series_rows = [{'clip_variant': name, 'reference_rows': len(models[name].ids),
                        'calibration_rows': len(calibration.scores), 'calibration_quantile': quantile,
                        'threshold': calibration.threshold,
                        'calibration_exceedances': sum(score > calibration.threshold for score in calibration.scores)}
                       for name, calibration in sorted((thresholds or {}).items())]
    tables = [
        table('badge_retest', '证件夹滑扣复测交接', BADGE_COLUMNS, items),
        table('series_calibration', '夹体版型校准', ['clip_variant', 'reference_rows', 'calibration_rows',
              'calibration_quantile', 'threshold', 'calibration_exceedances'], series_rows),
        table('calibration_parts', '独立校准测件分数', ['part_id', 'clip_variant', 'score', 'threshold',
              'above_threshold'], diagnostic),
    ]
    if sensitivity_rows is not None:
        tables.append(table('batch_sensitivity', '逐批撤去筛查明细', SENSITIVITY_COLUMNS, sensitivity_rows))
        # Compatibility aliases for integrations naming the same audit table differently.
        tables.append(table('lot_sensitivity', '逐批撤去筛查明细', SENSITIVITY_COLUMNS, sensitivity_rows))
    if withdrawal_rows is not None:
        tables.append(table('batch_withdrawal', '参照批/校准批撤去影响', WITHDRAWAL_COLUMNS, withdrawal_rows))
        tables.append(table('lot_withdrawal', '参照批/校准批撤去影响', WITHDRAWAL_COLUMNS, withdrawal_rows))
    report = {
        'summary': f'{len(items)} 件返回证件夹滑扣完成分流，{counts["retest"]} 件优先复测，'
                   f'{counts["manual"]} 件需人工查系列或校准覆盖。',
        'metrics': {'已校准夹体版型': len(series_rows), '需优先复测': counts['retest'],
                    '人工核对系列': counts['manual'], '范围内留档': counts['record']},
        'warnings': ['核边界新颖度用于安排人工复测。有偏差的参考件会影响复测阈值。',
                     '已对每版型执行全量及逐参照批、校准批撤去重算；缺样先转人工，任一次有效测算越线即复测。'],
        'tables': tables,
    }
    if basis is not None:
        report['basis'] = basis
    if recomputed_variants is not None:
        report['recomputed_variants'] = recomputed_variants
    if reused_variants is not None:
        report['reused_variants'] = reused_variants
    return report
