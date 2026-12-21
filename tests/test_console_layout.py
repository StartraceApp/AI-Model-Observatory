"""Emulate console transport of synthetic captions, with no snapshot lookup."""

import re

import pytest

from amo.reply_snapshot import _console_label


def conpty(text, columns):
    """Model the trailing blank when only one cell remains for a CJK glyph."""
    used = 0
    output = []
    for char in text:
        if char == "\n":
            output.append("\r\n")
            used = 0
            continue
        cells = 1 if char.isascii() or char == "·" else 2
        if used + cells > columns:
            output.append(" " * (columns - used) + "\r\n")
            used = 0
        output.append(char)
        used += cells
    return re.sub(r"[\r\n]", "", "".join(output))


def test_conpty_reproduces_space_in_difficulty_marker():
    original = "x" * 77 + "难以区分"
    assert conpty(original, 80) == "x" * 77 + "难 以区分"
    assert conpty(_console_label(original, 80), 80) == original


@pytest.mark.parametrize("columns", [24, 63, 80, 120, 240])
def test_console_join_preserves_markdown_gray_models_scores_and_spaces(columns):
    for size in range(1, 129):
        label = (
            "[选择 demo · 步骤回报 demo · 指纹 "
            + "m" * size
            + "（16.8%）【灰测】 · 另一款（15%） · 难以区分 · ⚠ 回报不符]"
            + "(http://127.0.0.1:18765/#reply/"
            + "a" * 32
            + ")"
        )
        wrapped = _console_label(label, columns)
        assert conpty(wrapped, columns) == label
        assert all(line == line.strip() for line in wrapped.splitlines())


def test_short_or_empty_console_output_is_unchanged():
    assert _console_label("", 80) == ""
    assert _console_label("短内容", 80) == "短内容"
