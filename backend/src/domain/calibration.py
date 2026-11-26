"""Freeze operational thresholds using unseen calibration parts only."""

from dataclasses import dataclass

import numpy as np

from .novelty import by_series

MIN_CALIBRATION = 10


@dataclass(frozen=True)
class Calibration:
    threshold: float
    scores: list


def calibrate_variant(series, samples, model, quantile):
    """Freeze one variant threshold; ``None`` means insufficient calibration evidence."""
    if model is None or len(samples) < MIN_CALIBRATION:
        return None, []
    scores = model.score(samples)
    cutoff = float(np.quantile(scores, quantile, method='higher'))
    calibration = Calibration(cutoff, [float(score) for score in scores])
    diagnostic = [{'part_id': row['part_id'], 'clip_variant': series,
                   'score': float(score), 'threshold': cutoff,
                   'above_threshold': bool(score > cutoff)}
                  for row, score in zip(samples, scores)]
    return calibration, diagnostic


def calibrate(rows, models, quantile, *, strict=True):
    thresholds, diagnostic = {}, []
    for series, samples in sorted(by_series(rows).items()):
        calibration, rows_diagnostic = calibrate_variant(
            series, samples, models.get(series), quantile)
        if calibration is None:
            continue
        thresholds[series] = calibration
        diagnostic.extend(rows_diagnostic)
    if strict and not thresholds:
        raise ValueError(f'至少一个已建模系列须有 {MIN_CALIBRATION} 条独立校准记录')
    return thresholds, diagnostic
