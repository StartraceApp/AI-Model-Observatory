"""Synchronous NumPy port of Dubias shared/tokenizer-{posterior,probe}.ts.

Upstream copyright and MIT terms are in third_party/dubias/LICENSE.
This module never sends requests. Its only external input is a token counter.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from math import log

import numpy as np

KNOWN = ((0.02, 0.4), (0.06, 0.4), (0.15, 0.2))
RELATIVE = ((0.2, 0.3), (0.4, 0.4), (0.7, 0.3))
FLOOR = 1e-6
MINIMUM = 4


def _geometric(distance, rate):
    return (1 - rate) / (1 + rate) * np.power(rate, distance)


def _mixture(distance, rate):
    return (
        (1 - rate) * _geometric(distance, 0.02)
        + rate * _geometric(distance, 0.85)
        + FLOOR
    )


def _evidence(distance, baseline, grid):
    rates, weights = np.asarray(grid).T
    # Each hypothesis marginalizes its contamination rate over the full run,
    # not independently per probe. Both baselines have the same noise law.
    noise = np.where(baseline[:, None], 0.02, rates)
    loglike = np.log(_mixture(distance[..., None], noise)).sum(axis=2)
    return np.logaddexp.reduce(
        (loglike + np.log(weights / 7)).reshape(len(distance), -1), axis=1
    )


@dataclass(frozen=True)
class _Posterior:
    exact: np.ndarray
    related: np.ndarray
    alien: float
    order: np.ndarray

    @property
    def unknown(self):
        return float(self.related.sum() + self.alien)


class TokenizerBank:
    def __init__(self, bank):
        if bank.get("schema") != "tokenizer-bank-v1":
            raise ValueError("分词器库版本不匹配")
        self.classes = bank["classes"]
        self.ids = [item["id"] for item in self.classes]
        self.wrapper = bank["wrapper"]
        self.probes = bank["probes"]
        self.patterns = [
            (re.compile(row["pattern"], re.IGNORECASE), row["class"])
            for row in bank["api_models"]
        ]
        self.aliases = [
            [re.compile(p, re.IGNORECASE) for p in c["aliases"]] for c in self.classes
        ]
        raw = np.array([c["counts"] for c in self.classes], dtype=np.int64)
        if (
            len(self.ids) < 2
            or len(set(self.ids)) != len(self.ids)
            or raw.shape != (len(self.ids), len(self.probes))
            or any(c is not None and c not in self.ids for _, c in self.patterns)
        ):
            raise ValueError("分词器库结构不匹配")
        # Upper middle, including for an even number of classes.
        self.scale = np.exp(
            -1 / np.maximum(1.5, 0.15 * np.sort(raw, axis=0)[len(raw) // 2])
        )
        self.counts = raw.copy()
        self._overlaps = {}
        self.alternatives = {}
        for i, c in enumerate(self.classes):
            for key, choices in c.get("alternatives", {}).items():
                j = int(key)
                self.alternatives.setdefault(j, []).append((i, choices))
                self.counts[i, j] = choices[0]

    def prompt(self, j):
        text = self.probes[j]["text"] if j >= 0 else ""
        return self.wrapper["prefix"] + text + self.wrapper["suffix"]

    def posterior(self, rows):
        """Compare known classes, unlisted relatives, and an unrelated tokenizer."""
        size = len(self.ids)
        indices, tokens = np.array(rows, dtype=np.int64).T
        baseline = indices == -1
        delta = tokens[None, :] - (tokens[0] + np.arange(-3, 4)[:, None])
        expected = self.counts[:, indices].copy()
        expected[:, baseline] = 0
        distance = np.abs(delta[None, :, :] - expected[:, None, :])
        for k, j in enumerate(indices):
            for c, choices in self.alternatives.get(j, ()):
                distance[c, :, k] = np.min(np.abs(delta[:, k, None] - choices), axis=1)
        exact = _evidence(distance, baseline, KNOWN) + log(0.8 / size)
        related = _evidence(distance, baseline, RELATIVE) + log(0.1 / size)
        density = _geometric(distance, self.scale[indices]).mean(axis=0) + FLOOR
        density[:, baseline] = _mixture(np.abs(delta[:, baseline]), 0.02)
        alien = np.logaddexp.reduce(np.log(density).sum(axis=1)) + log(0.1 / 7)
        norm = np.logaddexp.reduce(np.r_[exact, related, alien])
        exact, related = np.exp(exact - norm), np.exp(related - norm)
        return _Posterior(
            exact,
            related,
            float(np.exp(alien - norm)),
            np.argsort(-(exact + related), kind="stable"),
        )

    def _coefficients(self, j):
        # Every known and related class plus the unrelated hypothesis. Cache
        # overlaps for repeat runs. The text strings and counters never enter it.
        if j in self._overlaps:
            return self._overlaps[j]
        counts = self.counts[:, j]
        delta = np.abs(
            np.arange(counts.min() - 24, counts.max() + 25) - counts[:, None]
        )
        raw = np.vstack(
            (
                _mixture(delta, 0.06),
                _mixture(delta, 0.4),
                _geometric(delta, self.scale[j]).sum(axis=0),
            )
        )
        roots = np.sqrt(raw / raw.sum(axis=1, keepdims=True))
        self._overlaps[j] = roots @ roots.T
        return self._overlaps[j]

    def select(self, posterior, asked, count):
        """Greedy batch selection using the upstream Bhattacharyya overlap."""
        size = len(self.ids)
        if posterior is None:
            atoms = np.arange(size)
            weight = np.ones(size)
        else:
            top = posterior.order[:24]
            atoms = np.r_[top, top + size, 2 * size]
            weight = np.r_[
                posterior.exact[top], posterior.related[top], posterior.alien
            ]
        # Unknown relatives of different classes belong to the same group.
        a, b = np.triu_indices(len(atoms), 1)
        use = (atoms[a] < size) | (atoms[b] < size)
        a, b = a[use], b[use]
        remaining = np.sqrt(weight[a] * weight[b]) / weight.sum()
        candidates = [j for j in range(len(self.probes)) if j not in asked]
        if not candidates:
            return []
        bc = np.array([self._coefficients(j)[atoms[a], atoms[b]] for j in candidates])
        chosen = []
        for _ in range(min(count, len(candidates))):
            gains = (1 - bc) @ remaining
            gains[chosen] = -1
            best = int(gains.argmax())
            if gains[best] < 1e-4:
                break
            chosen.append(best)
            remaining *= bc[best]
        return [candidates[a] for a in chosen]

    def _claim(self, name, p):
        key = name.strip().lower().rsplit("/", 1)[-1].split(":", 1)[0]
        if not key:
            return None
        for pattern, expected in self.patterns:
            if pattern.search(key):
                return (
                    p.unknown
                    if expected is None
                    else float(p.exact[self.ids.index(expected)])
                )
        matches = [
            c
            for c, aliases in enumerate(self.aliases)
            if any(rx.search(key) for rx in aliases)
        ]
        if matches:
            return float((p.exact[matches] + p.related[matches]).sum())
        return None

    def verdict(self, p, model):
        exact = int(p.order[p.exact[p.order].argmax()])
        relative = int(p.order[p.related[p.order].argmax()])
        if p.exact[exact] >= p.unknown:
            kind, i, share = "exact", exact, p.exact[exact]
        elif p.related[relative] >= p.alien:
            kind, i, share = "related", relative, p.related[relative]
        else:
            kind, i, share = "unknown", None, p.unknown
        claim = self._claim(model, p)
        match = None if claim is None or 0.1 < claim < 0.9 else claim >= 0.9
        # Small variations in hidden per-request context can make even an
        # authentic tokenizer look like an unlisted relative. Report its
        # posterior but withhold a mismatch verdict on such evidence.
        if kind != "exact" or share < 0.9:
            match = None
        return {
            "status": "unknown" if i is None else "ok",
            "kind": kind,
            "family": self.ids[i] if i is not None else None,
            "share": float(share),
            "unknown_share": p.unknown,
            "match": match,
            "claim_share": claim,
        }

    def probe(
        self, count_tokens: Callable[[str], int], model: str, *, max_calls: int = 12
    ):
        """Upstream batch policy with a hard budget including both baselines."""
        if type(max_calls) is not int or not 0 <= max_calls <= 22:
            raise ValueError("分词器探测调用预算应为 0 到 22")
        if not isinstance(model, str) or len(model) > 256:
            raise ValueError("请检查模型标识")
        empty = {
            "status": "insufficient",
            "family": None,
            "match": None,
            "share": None,
            "claim_share": None,
            "unknown_share": None,
            "kind": None,
            "calls": 0,
            "baseline_drift": False,
            "baseline_delta": None,
        }
        maximum = max_calls - 2
        if maximum < MINIMUM:
            return {**empty, "reason": "budget_too_small"}
        rows = []
        asked = set()

        def ask(j):
            value = count_tokens(self.prompt(j))
            if type(value) is not int or not 0 < value <= 2**31 - 1:
                return False
            rows.append((j, value))
            if j >= 0:
                asked.add(j)
            return True

        batch = [-1, *self.select(None, asked, min(3, maximum))]
        while batch:
            if not all(ask(j) for j in batch):
                return {**empty, "calls": len(rows) + 1, "reason": "invalid_count"}
            # A fixed usage value (or an output count) has no input signal.
            # All reference classes increase on the first three probes.
            if all(tokens <= rows[0][1] for _, tokens in rows[1:]):
                return {**empty, "calls": len(rows), "reason": "no_input_signal"}
            p = self.posterior(rows)
            if len(asked) >= maximum or (
                len(asked) >= MINIMUM and max(p.exact[p.order[0]], p.unknown) >= 0.99
            ):
                break
            batch = self.select(p, asked, min(4, maximum - len(asked)))
        if not ask(-1):
            return {**empty, "calls": len(rows) + 1, "reason": "invalid_count"}
        delta = rows[-1][1] - rows[0][1]
        if delta or len(asked) < MINIMUM:
            return {
                **empty,
                "calls": len(rows),
                "baseline_drift": bool(delta),
                "baseline_delta": delta,
                "reason": "baseline_drift" if delta else "too_few_probes",
            }
        result = self.verdict(self.posterior(rows), model)
        return {
            **result,
            "calls": len(rows),
            "baseline_drift": False,
            "baseline_delta": 0,
            "reason": None,
        }
