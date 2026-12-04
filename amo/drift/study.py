"""Offline comparison. Every time-series statistic is causal within a trial."""

import math

import numpy as np
from scipy.spatial.distance import cdist
from scipy.special import expit, logsumexp
from sklearn.covariance import LedoitWolf
from sklearn.ensemble import IsolationForest


def _bayesian(x):
    # Alternative is a persistent unknown normal mean with a N(0,1) prior.
    n = np.arange(1, x.shape[1] + 1)
    return 0.5 * (np.cumsum(x, axis=1) ** 2 / (1 + n) - np.log1p(n))


def _bocpd(x, hazard=1 / 32):
    # Exact run-length filtering for scalar unit-variance Gaussian observations.
    # Change occurs BEFORE observation. Each run mean starts with a N(0,1) prior.
    batch, length = x.shape
    log_mass = np.zeros((batch, 1))
    totals = x[:, :1].copy()
    scores = np.empty_like(x)
    scores[:, 0] = -1e6
    for t in range(1, length):
        sizes = np.arange(1, t + 1)
        prior_mean = totals / (1 + sizes)
        variance = 1 + 1 / (1 + sizes)
        value = x[:, t : t + 1]
        pred = -0.5 * (np.log(variance) + (value - prior_mean) ** 2 / variance)
        continuing = log_mass + np.log1p(-hazard) + pred
        reset = np.log(hazard) - 0.5 * (math.log(2) + value**2 / 2)
        log_mass = np.concatenate((reset, continuing), axis=1)
        log_mass -= logsumexp(log_mass, axis=1, keepdims=True)
        totals = np.concatenate((value, totals + value), axis=1)
        # Posterior mass on recent starts, excluding original run. Use log odds
        # to avoid saturation and allow a step change to accumulate evidence.
        recent = min(5, t)
        scores[:, t] = logsumexp(log_mass[:, :recent], axis=1) - logsumexp(
            log_mass[:, recent:], axis=1
        )
    return scores


def _adwin_first_crossing(x, minimum=4):
    # Exhaustive ADWIN1 cuts on bounded observations. Before its first crossing
    # no items are evicted, so all cuts of the growing window remain eligible.
    # Rank the inverse critical delta under a two-sided Hoeffding union bound.
    n = x.shape[1]
    sums = np.cumsum(expit(x), axis=1)
    scores = np.zeros_like(x)
    for end in range(2 * minimum, n + 1):
        cuts = np.arange(minimum, end - minimum + 1)
        left = sums[:, cuts - 1]
        right = sums[:, end - 1 : end] - left
        delta = left / cuts - right / (end - cuts)
        bound = 2 * delta**2 / (1 / cuts + 1 / (end - cuts)) - np.log(2 * len(cuts))
        scores[:, end - 1] = bound.max(axis=1) + math.log(2 * n)
    return scores


def _mmd(x, reference, width=8):
    # Biased squared Gaussian-kernel MMD. Median bandwidth fixed on training only.
    ref = reference[:128]
    d = cdist(ref, ref, "sqeuclidean")
    scale = max(1e-9, 2 * np.median(d))
    base = np.exp(-d / scale).mean()
    scores = np.zeros(x.shape[:2])
    for i, series in enumerate(x):
        cross = np.exp(-cdist(series, ref, "sqeuclidean") / scale).mean(axis=1)
        within = np.exp(-cdist(series, series, "sqeuclidean") / scale)
        for j in range(width, len(series) + 1):
            s = slice(j - width, j)
            scores[i, j - 1] = base + within[s, s].mean() - 2 * cross[s].mean()
    return scores


def statistics(x, reference, seed):
    """Compare change detectors and single-observation baselines on identical inputs."""
    center = reference.mean(axis=0)
    scale = np.maximum(reference.std(axis=0), 1e-8)
    x = (x - center) / scale
    ref = (reference - center) / scale
    flat = x.reshape(-1, x.shape[-1])
    # All scalar detectors receive the same first predeclared feature.
    signal = x[:, :, 0]
    ewma = np.zeros_like(signal)
    cusum = np.zeros_like(signal)
    hmm = np.zeros_like(signal)
    level = up = down = prob = 0.0
    for t, value in enumerate(signal.T):
        level = 0.25 * value + 0.75 * level
        ewma[:, t] = np.abs(level)
        up = np.maximum(0, up + value - 0.5)
        down = np.maximum(0, down - value - 0.5)
        cusum[:, t] = np.maximum(up, down)
        # Two-state Gaussian HMM, normal vs symmetric mixture at +/-1.5.
        prior = (1 - prob) * 0.03 + prob * 0.94
        odds = (
            np.log(prior)
            - np.log1p(-prior)
            + np.logaddexp(1.5 * value, -1.5 * value)
            - math.log(2)
            - 1.125
        )
        prob = expit(odds)
        hmm[:, t] = odds
    forest = IsolationForest(n_estimators=64, random_state=seed, n_jobs=1).fit(ref)
    return {
        "bayes_mean_log_bf": _bayesian(signal),
        "bocpd": _bocpd(signal),
        "cusum": cusum,
        "ewma": ewma,
        "adwin1_first_cut": _adwin_first_crossing(signal),
        "hmm": hmm,
        "isolation_forest": -forest.score_samples(flat).reshape(signal.shape),
        "shrinkage_mahalanobis": LedoitWolf()
        .fit(ref)
        .mahalanobis(flat)
        .reshape(signal.shape),
        "rbf_mmd": _mmd(x, ref),
    }


def _fit_threshold(values, target):
    maxima = np.max(values, axis=1)
    rank = math.ceil((len(maxima) + 1) * (1 - target))
    if rank > len(maxima):
        raise ValueError("too few independent calibration episodes for target")
    return float(np.sort(maxima)[rank - 1])


def _summarize(scores, threshold, onset):
    alarms = scores > threshold
    any_alarm = alarms.any(axis=1)
    first = np.where(any_alarm, np.argmax(alarms, axis=1), scores.shape[1])
    if onset is None:
        return {
            "trials": len(first),
            "false_alarms": int(any_alarm.sum()),
            "fpr": float(any_alarm.mean()),
            "mean_capped_first_alarm": float(
                np.minimum(first + 1, scores.shape[1]).mean()
            ),
        }
    valid = (first >= onset) & any_alarm
    delays = first[valid] - onset
    return {
        "trials": len(first),
        "premature_rate": float((first < onset).mean()),
        "detected_rate": float(valid.mean()),
        "missed_rate": float((~any_alarm).mean()),
        "median_delay": float(np.median(delays)) if len(delays) else None,
        "p90_delay": float(np.quantile(delays, 0.9)) if len(delays) else None,
    }


def compare(reference, calibration, scenarios, seed=42, target=0.05):
    arrays = [calibration] + [x for x, _ in scenarios.values()]
    sizes = np.cumsum([len(x) for x in arrays])[:-1]
    output = {}
    for method, scores in statistics(np.concatenate(arrays), reference, seed).items():
        cal, *test = np.split(scores, sizes)
        threshold = _fit_threshold(cal, target)
        output[method] = {
            "threshold": threshold,
            "results": {
                name: _summarize(s, threshold, onset)
                for (name, (_, onset)), s in zip(scenarios.items(), test, strict=True)
            },
        }
    return output


def simulate(seed=42, trials=160, target=0.05):
    """Controlled feature-level streams, never labelled as actual model responses."""
    rng = np.random.default_rng(seed)
    length, onset = 64, 24

    def draw(n, mix=0.3):
        noise = rng.normal(size=(n, length, 3))
        for t in range(1, length):
            noise[:, t] = 0.25 * noise[:, t - 1] + math.sqrt(1 - 0.25**2) * noise[:, t]
        task = rng.binomial(1, mix, size=(n, length, 1))
        latency = rng.lognormal(size=task.shape)
        observed = noise + task * np.array([2.0, -0.75, 0.6])
        return observed, task, latency

    observed, task, _ = draw(12)
    slope = observed[task[:, :, 0] == 1].mean(0) - observed[task[:, :, 0] == 0].mean(0)
    reference = (observed - task * slope).reshape(-1, 3)

    def matched(n, mix=0.3):
        x, task, latency = draw(n, mix)
        return x - task * slope, latency

    calibration, _ = matched(max(200, trials))
    stable, latency = matched(trials)
    switch = stable.copy()
    switch[:, onset:, :] += [1.7, -0.8, 0.7]
    gradual = stable.copy()
    gradual[:, onset:, 0] += np.linspace(0, 1.7, length - onset)
    variance = stable.copy()
    variance[:, onset:, 1] *= 3
    mix, _ = matched(trials, 0.85)
    # Deliberately isolate network timing from all behavioral scores.
    impaired = latency.copy()
    impaired[:, onset:] *= 8
    scenarios = {
        "stable": (stable, None),
        "mean_step": (switch, onset),
        "gradual": (gradual, onset),
        "variance_only": (variance, onset),
        "task_mix_adjusted": (mix, None),
        "latency_only_paired": (stable.copy(), None),
    }
    return {
        "source": "synthetic_feature_streams",
        "seed": seed,
        "target_block_fpr": target,
        "horizon": length,
        "change_index": onset,
        "calibration_trials": len(calibration),
        "latency_multiplier": float(
            np.median(impaired[:, onset:] / latency[:, onset:])
        ),
        "methods": compare(reference, calibration, scenarios, seed, target),
    }
