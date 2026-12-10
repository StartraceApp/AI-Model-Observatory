import json
import sys

import pytest
from threadpoolctl import threadpool_limits

from amo.ml import novelty_eval as cli
from amo.ml.features import VERSION


def rows():
    for stage, n in (
        ("train", 10),
        ("validation", 5),
        ("calibration", 19),
        ("test", 6),
    ):
        for i in range(n):
            for j, label in enumerate("ABPU"):
                yield {
                    "client": "example",
                    "sample_id": f"secret-{stage}-{i}-{j}",
                    "conversation_id": f"conversation-{stage}-{i}",
                    "family_id": f"family-{stage}-{i}",
                    "label_source": "reported",
                    "label": label,
                    "split": stage,
                    "features": {
                        "version": VERSION,
                        "language": "en",
                        "task": "general",
                        "usable_tokens": 100 if i else 1,
                        "behavior": {"heading": i + j * 10},
                    },
                }


def test_roles_representatives_and_privacy():
    data = list(rows())
    data.extend(
        [
            dict(data[0], sample_id="repeat"),
            dict(data[0], prefix_tokens=64),
            dict(data[0], label_source="inferred"),
            dict(data[0], quarantined=True),
        ]
    )
    with threadpool_limits(limits=1):
        report = cli.evaluate(data, "example", ["P"], ["U"])
    assert report["status"] == "evaluated" and not report["published"]
    assert set(report["counts"]["train"]) == set("ABP")
    assert set(report["counts"]["calibration"]) == set("AB")
    assert set(report["by_source"]) == set("ABU")
    assert report["by_source"]["U"]["short_or_missing_length"] == 1
    assert report["discarded"]["same_group_and_label"] == 1
    assert report["discarded"]["untrusted_or_quarantined"] == 2
    assert report["minimum_p"] == 0.05
    assert "secret-" not in json.dumps(report)


def test_shortfall_overlap_and_leak_guards():
    with pytest.raises(ValueError, match="disjoint"):
        cli.evaluate(rows(), "example", ["P"], ["P"])
    report = cli.evaluate(rows(), "example", ["P"], ["U"], alpha=0.01)
    assert report["status"] == "insufficient"
    assert any("need 99" in reason for reason in report["reasons"])
    data = list(rows())
    data[-1]["conversation_id"] = data[0]["conversation_id"]
    report = cli.evaluate(data, "example", ["P"], ["U"])
    assert "spans multiple splits" in report["reasons"][0]


def test_cli_empty_report_and_no_overwrite(tmp_path, monkeypatch, capsys):
    source = tmp_path / "empty.jsonl"
    source.write_text("", encoding="utf8")
    output = tmp_path / "report.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "novelty_eval",
            str(source),
            "--client",
            "example",
            "--proxy",
            "P",
            "--unknown",
            "U",
            "--output",
            str(output),
        ],
    )
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    data = json.loads(output.read_text(encoding="utf8"))
    assert data["status"] == "insufficient" and len(data["reasons"]) >= 3
    assert json.loads(capsys.readouterr().out) == data
    output.write_text("keep", encoding="utf8")
    with pytest.raises(SystemExit):
        cli.main()
    assert output.read_text(encoding="utf8") == "keep"
