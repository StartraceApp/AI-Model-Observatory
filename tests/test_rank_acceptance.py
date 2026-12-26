"""Every input here is synthetic, including the 7/9 versus 3/6 regression."""

import json

import pytest

from experiments.rank_acceptance import FOCUS, evaluate, main

LABELS = [*FOCUS, *(f"other-{i}" for i in range(31))]


def row(key, old, new, *, source="cli", truth=FOCUS[0], **fields):
    def ordering(hit):
        if hit is None:
            return None
        first = truth if hit else next(label for label in LABELS if label != truth)
        return [first, *(label for label in LABELS if label != first)]

    return {
        "id": str(key),
        "source": source,
        "truth": truth,
        "language": "zh",
        "tokens": 55,
        "old": ordering(old),
        "new": ordering(new),
        "old_weak": True,
        "new_weak": True,
        **fields,
    }


def base():
    api = [
        row(f"a{i}", False, False, source="api", truth=v) for i, v in enumerate(LABELS)
    ]
    return api + [row(f"c{i}", False, True, truth=v) for i, v in enumerate(FOCUS)]


def test_gate_accepts_real_gains_and_nulls_are_misses():
    rows = base() + [
        row("lo", None, True, tokens=32),
        row("hi", True, None, tokens=255),
        row("before", None, None, tokens=31),
        row("after", None, None, tokens=256),
        row("no", None, None, language="mixed"),
    ]
    report = evaluate(rows, LABELS)
    assert report["passed"] and not report["failures"]
    short = report["groups"]["cli_zh_short"]
    assert (short["n"], short["old"], short["new"]) == (5, 1, 4)
    assert short["new_unscored"] == short["old_unscored"] == 1
    assert report["groups"]["cli"]["n"] == 8


@pytest.mark.parametrize("absent", [True, False])
def test_complete_rankings_alone_do_not_establish_api_coverage(absent):
    data = base()
    if absent:
        data = [item for item in data if item["truth"] != LABELS[-1]]
    else:
        next(item for item in data if item["truth"] == LABELS[-1])["new"] = None
    report = evaluate(data, LABELS)
    assert "api:incomplete_coverage" in report["failures"]
    assert not report["passed"]


def test_missing_a_difficult_model_cannot_pass():
    data = [r for r in base() if r["truth"] != FOCUS[1]]
    report = evaluate(data, LABELS)
    assert not report["passed"]
    for panel in ("api", "cli", "cli_zh_short"):
        assert f"{panel}:{FOCUS[1]}:missing" in report["failures"]


def test_clear_subset_regression_despite_higher_total_hits():
    data = base() + [row(f"extra{i}", False, True) for i in range(5)]
    data += [row(i, i < 7, i < 3, old_weak=False, new_weak=i >= 6) for i in range(9)]
    report = evaluate(data, LABELS)
    short = report["groups"]["cli_zh_short"]
    assert short["new"] > short["old"]
    assert (short["old_clear_hits"], short["old_clear"]) == (7, 9)
    assert (short["new_clear_hits"], short["new_clear"]) == (3, 6)
    assert set(report["failures"]) == {
        "cli_zh_short:clear_hits_down",
        "cli_zh_short:clear_precision_down",
    }


def test_cannot_hide_losses_or_dilute_precision():
    data = base() + [row("ok", True, True, old_weak=False, new_weak=False)]
    dilute = evaluate(data + [row("miss", False, False, new_weak=False)], LABELS)
    assert dilute["failures"] == ["cli_zh_short:clear_precision_down"]
    hide = evaluate(data + [row("hide", True, True, old_weak=False)], LABELS)
    assert hide["failures"] == ["cli_zh_short:clear_hits_down"]
    gone = evaluate(base() + [row("drop", True, None, old_weak=False)], LABELS)
    assert "cli_zh_short:clear_precision_down" in gone["failures"]


@pytest.mark.parametrize("source", ["multi", "local"])
def test_long_or_english_gains_cannot_mask_short_zh_loss(source):
    data = base() + [
        row("short", True, False, source=source),
        row("long", False, True, source=source, tokens=256),
        row("english", False, True, source=source, language="en"),
    ]
    report = evaluate(data, LABELS)
    group = report["groups"][source]
    assert (group["gained"], group["lost"]) == (2, 1)
    assert f"{source}_zh_short:{FOCUS[0]}:hits_down" in report["failures"]
    assert not report["passed"]


def test_wrong_to_wrong_flip_cannot_hide_other_models_entering_the_trio():
    mistake = row("other", False, False, truth=LABELS[-1], source="multi")
    mistake["old"] = [LABELS[-2], *LABELS[:-2], LABELS[-1]]
    report = evaluate(base() + [mistake], LABELS)
    group = report["groups"]["multi_zh_short"]
    assert group["old"] == group["new"] == 0
    assert group["old_other_as_focus"] == 0 and group["new_other_as_focus"] == 1
    assert "multi_zh_short:other_as_focus_up" in report["failures"]
    assert not report["passed"]
    mistake["new"], mistake["old"] = mistake["old"], mistake["new"]
    assert evaluate(base() + [mistake], LABELS)["passed"]


@pytest.mark.parametrize("source", ["multi", "local", "api"])
@pytest.mark.parametrize("label", [*FOCUS, LABELS[-1]])
def test_other_gains_cannot_mask_a_regression(source, label):
    other = next(name for name in FOCUS if name != label)
    data = base() + [
        row("loss", True, False, source=source, truth=label),
        row("win", False, True, source=source, truth=other),
    ]
    report = evaluate(data, LABELS)
    key = label if label in FOCUS else "other31"
    assert source + ":" + key + ":hits_down" in report["failures"]
    assert not report["passed"]


@pytest.mark.parametrize(
    "bad",
    [
        LABELS[:-1],
        LABELS[:-1] + ["unknown"],
        LABELS[::-1] + LABELS[:1],
        [LABELS[0]] * 34,
        [],
    ],
)
def test_rank_requires_whole_catalog(bad):
    with pytest.raises(ValueError):
        evaluate([base()[0] | {"new": bad}], LABELS)


def test_invalid_unpaired_or_duplicate_observations_rejected():
    first = base()[0]
    for key in first:
        malformed = first.copy()
        del malformed[key]
        with pytest.raises(ValueError):
            evaluate([malformed], LABELS)
    with pytest.raises(ValueError):
        evaluate([first, first], LABELS)
    with pytest.raises(ValueError):
        evaluate([first], LABELS[:-1])
    assert not evaluate([], LABELS)["passed"]
    assert not evaluate([first], LABELS)["passed"]


def test_cli_exit_status_and_no_ids_in_report(tmp_path, capsys):
    path = tmp_path / "fixture.json"
    for change, code in [(True, 0), (False, 1)]:
        panel = base() + [row("synthetic-private-key", True, True)]
        if not change:
            for entry in panel:
                entry["new"] = entry["old"]
        path.write_text(json.dumps({"labels": LABELS, "rows": panel}), encoding="utf8")
        assert main([str(path)]) == code
        output = capsys.readouterr().out
        assert "synthetic-private-key" not in output
        assert json.loads(output)["passed"] == (not code)
    path.write_text("{}", encoding="utf8")
    with pytest.raises(SystemExit) as error:
        main([str(path)])
    assert error.value.code == 2
