"""Keep offline demo evidence linked to a reproducible, synthetic SHADOW run."""

import json
from hashlib import sha256

from scripts import build_demo_replay as demo


def test_demo_reproduces_both_modules_and_the_registered_review():
    replay = demo.build_replay()
    assert replay == json.loads(demo.OUTPUT.read_text("utf-8"))
    assert replay["mode"] == "SHADOW"
    assert replay["seed"] == 1701
    assert replay["model"] == "flow-risk-logistic-v1"
    assert replay["match"] == "OFFSET_LOW+DROP"
    assert [item["id"] for item in replay["checks"]] == [
        "meter",
        "supply",
        "load",
        "valve",
    ]
    assert [item["present"] for item in replay["checks"]] == [True, True, False, False]
    assert replay["series"][0]["values"] != replay["series"][1]["values"]
    assert replay["onset"] == 180
    assert replay["detected"] == 185
    records = replay["records"]
    assert all(0 <= item["score"] <= 1 for item in records)
    assert records[-1]["tick"] == 599
    assert records[-2]["tick"] == 598
    for item in records:
        assert item["payload"] == f"MOD02|F={item['value']:.3f}"
        assert sha256(item["payload"].encode("ascii")).hexdigest() == item["hash"]
    assert records[-1]["previousHash"] == records[-2]["hash"]
