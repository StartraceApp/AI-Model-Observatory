"""READER, answer only. No access to prompts, receipts, accounts, or history.

The frozen decoder is deliberately optional. This file also runs in the base
installation so enrollment, evaluation and score replay need no GPU or torch.
See docs/reader.md and arXiv:2606.10794, equations 3–7 and Appendix B.1.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from scipy.special import softmax

METHOD = "reader-r-qwen3-0.6b-dc-ac-v1"
HIDDEN = 1024
WIDTH = 2 * HIDDEN
LAYERS = 28
MAX_TOKENS = 512
MAX_CHARS = 4096
CATALOG_SIZE = 34
MAX_HEAD_BYTES = 2_000_000


def clean_reply(text: str) -> str:
    """Apply the same local redaction and model-name removal as style scoring."""
    from .ml.features import sanitize
    from .schema import reply_body

    if not isinstance(text, str) or not text or len(text) > MAX_CHARS:
        raise ValueError("invalid response length")
    clean = sanitize(reply_body(text)).strip()
    if not clean:
        raise ValueError("no usable response")
    return clean


def spectral_weights(length: int) -> np.ndarray:
    """First two length-normalized DCT-II rows (no padding or special tokens)."""
    if type(length) is not int or not 1 <= length <= MAX_TOKENS:
        raise ValueError("invalid token length")
    w = np.full((2, length), 1.0 / length, dtype=np.float32)
    if length == 1:
        w[1, 0] = 0
    else:
        angles = math.pi * (np.arange(length, dtype=np.float64) + 0.5) / length
        w[1] = math.sqrt(2) / length * np.cos(angles)
    return w


def _real_array(value, shape):
    a = np.asarray(value)
    if a.shape != shape or a.dtype.kind not in "iuf" or not np.isfinite(a).all():
        raise ValueError("invalid reader array")
    return a


@dataclass(frozen=True)
class Probe:
    """Frozen enrollment. The scoring interface receives only one feature matrix."""

    labels: tuple[str, ...]
    center: np.ndarray
    scale: np.ndarray
    coef: np.ndarray
    intercept: np.ndarray

    def __post_init__(self):
        size = len(self.labels)
        if (
            not 2 <= size <= 512
            or len(set(self.labels)) != size
            or not all(type(k) is str and 1 <= len(k) <= 128 for k in self.labels)
        ):
            raise ValueError("invalid reader labels")
        width = len(self.center)
        if not width or width > 16384:
            raise ValueError("invalid width")
        _real_array(self.center, (width,))
        _real_array(self.scale, (width,))
        if (self.scale < 1e-6).any():
            raise ValueError("invalid scale")
        _real_array(self.coef, (width, size))
        _real_array(self.intercept, (size,))

    def logits(self, values):
        x = np.asarray(values)
        if x.ndim not in (1, 2) or x.shape[-1] != len(self.center):
            raise ValueError("input width mismatch")
        z = (
            (_real_array(x, x.shape) - self.center) / self.scale
        ) @ self.coef + self.intercept
        if not np.isfinite(z).all():
            raise ValueError("invalid reader scores")
        return z


def fit_probe(values, targets, labels):
    """Full-batch Adam. Fit only on the enrollment fold, never on held-out data."""
    x = np.asarray(values, dtype=np.float32)
    y = np.asarray(targets)
    classes = tuple(labels)
    k = len(classes)
    if (
        x.ndim != 2
        or not x.size
        or not np.isfinite(x).all()
        or y.shape != (len(x),)
        or y.dtype.kind not in "iu"
        or set(y.tolist()) != set(range(k))
        or not 2 <= k <= 512
    ):
        raise ValueError("incomplete or invalid enrollment")
    mean = x.mean(axis=0)
    scale = x.std(axis=0).clip(min=1e-6)
    a = np.column_stack(((x - mean) / scale, np.ones(len(x), dtype=np.float32)))
    w = np.zeros((a.shape[1], k), dtype=np.float32)
    m = np.zeros_like(w)
    v = np.zeros_like(w)
    row = np.arange(len(a))
    for step in range(40):
        residual = softmax(a @ w, axis=1)
        residual[row, y] -= 1
        grad = a.T @ residual
        grad[:-1] += w[:-1]
        grad /= len(a)
        m *= 0.9
        m += 0.1 * grad
        v *= 0.999
        v += 0.001 * np.square(grad)
        rate = 0.001 * (0.01 + 0.495 * (1 + math.cos(math.pi * step / 100)))
        w -= (
            (rate / (1 - 0.9 ** (step + 1)))
            * m
            / (np.sqrt(v / (1 - 0.999 ** (step + 1))) + 1e-8)
        )
    return Probe(classes, mean, scale, w[:-1].copy(), w[-1].copy())


def split_prompts(group_ids, folds=5):
    """Stable split independent of row order, labels and answer length."""
    if type(folds) is not int or folds < 2:
        raise ValueError("invalid fold count")
    ids = list(group_ids)
    if not all(type(g) is str and g for g in ids) or len(set(ids)) < folds:
        raise ValueError("not enough distinct prompts")
    ordered = sorted(
        set(ids), key=lambda g: sha256(("reader-v1/" + g).encode()).digest()
    )
    assigned = {g: i % folds for i, g in enumerate(ordered)}
    return np.array([assigned[g] for g in ids], dtype=int)


def select_layer(candidates, targets, labels, groups):
    """Choose a single depth using enrollment prompts only. Tie goes to lower cost."""
    folds = split_prompts(groups)
    y = np.asarray(targets)
    losses = {}
    for layer in sorted(candidates):
        if type(layer) is not int or not 1 <= layer <= LAYERS:
            raise ValueError("invalid decoder depth")
        x = np.asarray(candidates[layer])
        if len(x) != len(folds) or len(y) != len(folds):
            raise ValueError("misaligned training arrays")
        fold_loss = []
        for i in range(5):
            train = folds != i
            probe = fit_probe(x[train], y[train], labels)
            hits = probe.logits(x[~train]).argmax(axis=1) == y[~train]
            fold_loss.append(float(1 - hits.mean()))
        losses[layer] = fold_loss
    if not losses:
        raise ValueError("no layer candidates")
    return min(losses, key=lambda l: (sum(losses[l]), l)), losses


def _check_catalog(probe, layer, catalog):
    if (
        len(probe.labels) != CATALOG_SIZE
        or len(probe.center) != WIDTH
        or type(layer) is not int
        or not 1 <= layer <= LAYERS
        or not isinstance(catalog, str)
        or not re.fullmatch("[0-9a-f]{64}", catalog)
    ):
        raise ValueError("reader head must be bound to the full catalogue")


def export_head(file: Path, probe: Probe, layer: int, catalog: str):
    """Write aggregates only. A head cannot be enabled by its mere presence."""
    _check_catalog(probe, layer, catalog)
    with file.open("xb") as out:
        np.savez(
            out,
            method=METHOD,
            catalog=catalog,
            layer=layer,
            labels=probe.labels,
            center=probe.center,
            scale=probe.scale,
            coef=probe.coef,
            intercept=probe.intercept,
        )
    return sha256(file.read_bytes()).hexdigest()


def load_head(file: Path, digest: str, labels, catalog):
    """Require explicit digest, reference identity, dimensions and exact label order."""
    import io

    with file.open("rb") as fh:
        data = fh.read(MAX_HEAD_BYTES + 1)
    if len(data) > MAX_HEAD_BYTES or sha256(data).hexdigest() != digest:
        raise ValueError("reader head mismatch")
    expected = {
        "method",
        "catalog",
        "layer",
        "labels",
        "center",
        "scale",
        "coef",
        "intercept",
    }
    with ZipFile(io.BytesIO(data)) as z:
        if (
            len(z.infolist()) != len(expected)
            or set(z.namelist()) != {key + ".npy" for key in expected}
            or sum(f.file_size for f in z.infolist()) > MAX_HEAD_BYTES
        ):
            raise ValueError("invalid reader archive")
    with np.load(io.BytesIO(data), allow_pickle=False) as src:
        if (
            src["method"].item() != METHOD
            or src["catalog"].item() != catalog
            or src["labels"].tolist() != list(labels)
        ):
            raise ValueError("incompatible reader reference")
        probe = Probe(
            tuple(labels), src["center"], src["scale"], src["coef"], src["intercept"]
        )
        layer = src["layer"].item()
    _check_catalog(probe, layer, catalog)
    return probe, layer
