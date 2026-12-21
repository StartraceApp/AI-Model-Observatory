"""Build the 34-way audit-only pack from synthetic DEVELOPMENT scores.

Input scores are (answer, label, channel), in catalog order, before mixing.
group is a whole task, never a turn or a model. Keep every answer to each
task on the same side of any split. Do not pass user data or evaluation rows.
The pack stores normalized training score vectors grouped by class, no text.
"""

import numpy as np


def _ridge(design, target):
    gram = design.T @ design
    return np.linalg.solve(gram + np.eye(len(gram)), design.T @ target)


def _domain(z, labels, length, tasks):
    index = np.unique(tasks, return_inverse=True)[1].ravel()
    indicators = np.eye(index.max() + 1)[index]

    def residual(v):
        return v - indicators @ ((indicators.T @ v) / indicators.sum(0)[:, None])

    centers = _ridge(residual(labels), residual(z))
    error = z - labels @ centers
    trend = _ridge(np.c_[np.ones(len(z)), np.log(length) - np.log(180)], error)
    return centers, np.cov(error.T), trend


def fit(scores, y, length, group, cli, names):
    """Learn controls by domain. At prediction time the domain is unknown."""
    if (
        len(set(names)) != 34
        or len(names) != 34
        or scores.shape != (len(y), 34, 2)
        or any(a.shape != (len(y),) for a in (length, group, cli, y))
        or cli.dtype.kind != "b"
        or y.dtype.kind not in "iu"
        or not np.isfinite(scores).all()
        or not np.isfinite(length).all()
        or (length < 32).any()
        or set(np.unique(y[~cli])) != set(range(34))
        or not set(np.unique(y[cli])) <= set(range(34))
        or len(np.unique(y[cli])) < 2
    ):
        raise ValueError("invalid synthetic development controls")
    centered = scores - scores.mean(1, keepdims=True)
    z = (centered / np.maximum(centered.std(1, keepdims=True), 0.25)).reshape(
        len(y), -1
    )
    labels = np.eye(34)[y]
    api, cli_domain = (
        _domain(z[m], labels[m], length[m], group[m]) for m in (~cli, cli)
    )
    api_mean, api_cov, api_trend = api
    cli_mean, cli_cov, cli_trend = cli_domain
    shared = labels[cli].sum(0) > 0
    # Align only on overlapping classes. Don't copy development class frequencies.
    for center, trend in ((api_mean, api_trend), (cli_mean, cli_trend)):
        offset = center[shared].mean(0)
        center -= offset
        trend[0] += offset
    api_mean[shared] = (api_mean[shared] + cli_mean[shared]) / 2
    covariance = (api_cov + cli_cov) / 2
    shrink = 0.9
    stabilized = (1 - shrink) * covariance + np.eye(68) * (
        np.trace(covariance) * shrink / 68
    )
    weights = np.linalg.solve(stabilized, api_mean.T)
    units = z / np.maximum(np.linalg.norm(z, axis=1, keepdims=True), 0.01)
    idx = np.argsort(y, kind="stable")
    return {
        "labels": np.array(names),
        "W": weights,
        "b": -0.5 * (api_mean * weights.T).sum(1),
        "trend": (api_trend + cli_trend) / 2,
        "units": units[idx],
        "length": length[idx],
        "counts": np.bincount(y, minlength=34),
    }
