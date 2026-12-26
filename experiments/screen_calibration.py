"""Export the small, development-only reference for requesting a digital check.

No task, answer, observation-level score, user history, or switch label is
included. Pass task-disjoint synthetic controls, with API coverage of every
candidate. The score weights are independent of the text ranking.
"""

from pathlib import Path

import numpy as np

from .conditional_shift import fit


def export(destination, labels, logits, truth, from_codex):
    """Build the production reference without overwriting a previous one."""
    ref = fit(labels, logits, truth, from_codex)
    # Use the same stable order and precision for offline and installed runs.
    with Path(destination).open("xb") as output:
        np.savez_compressed(
            output,
            labels=np.array(ref.labels),
            offset=ref.offset,
            scale=ref.scale,
            log_weight=ref.log_weight,
        )
