import asyncio
import os

import pytest
from PIL import Image

from imgmatch.demo import SimulatedCrash, World, evaluate, run_once
from imgmatch.state import State


@pytest.fixture()
def world(tmp_path):
    w = World(150, seed=3)
    catalog = str(tmp_path / "catalog.csv")
    w.write_catalog(catalog)
    out = str(tmp_path / "out")
    os.makedirs(out)
    return w, catalog, out


def run(w, catalog, out, **kw):
    return asyncio.run(run_once(w, catalog, out, **kw))


def test_crash_then_resume_never_pays_for_a_search_twice(world):
    w, catalog, out = world
    w.crash_at_serper_call = 30
    with pytest.raises(SimulatedCrash):
        run(w, catalog, out)
    state = State(os.path.join(out, "state.sqlite"))
    done_before = sum(v for k, v in state.counts().items() if k != "pending")
    assert 0 < done_before < 150 and state.counts()["pending"] > 0
    state.close()

    summary, _ = run(w, catalog, out)
    assert summary["pending"] == 0 and summary["error"] == 0
    assert all(n == 1 for n in w.stats["serper_ok"].values())
    assert summary["paid_calls"] == len(w.stats["serper_ok"])
    assert w.stats["injected_429"] > 0 and w.stats["injected_timeouts"] > 0


def test_second_run_sends_nothing(world):
    w, catalog, out = world
    run(w, catalog, out)
    before = dict(w.stats, serper_ok=None)
    summary, _ = run(w, catalog, out)
    assert dict(w.stats, serper_ok=None) == before
    assert summary["pending"] == 0


def test_free_source_is_used_before_the_paid_one(world):
    w, catalog, out = world
    summary, pipe = run(w, catalog, out)
    free = [r for _, _, r in pipe.state.results("matched") if r["source"] == "openfoodfacts"]
    assert len(free) > 20
    assert summary["paid_calls"] == 150 - len(free)


def test_paid_call_limit_stops_cleanly_and_the_next_run_continues(world):
    w, catalog, out = world
    summary, _ = run(w, catalog, out, max_paid_calls=20)
    assert summary["paid_calls"] <= 20 and summary["budget_reached"] and summary["pending"] > 0
    summary, _ = run(w, catalog, out)
    assert summary["pending"] == 0
    assert all(n == 1 for n in w.stats["serper_ok"].values())


def test_accuracy_on_the_answer_key_and_outputs(world):
    w, catalog, out = world
    _, pipe = run(w, catalog, out)
    summary = pipe.export()
    result = evaluate(w, pipe.state)
    assert result["accuracy_on_matched"] >= 0.97
    assert result["of_those_matched"] >= 0.9 * result["products_with_a_good_image_available"]
    for name in ("matched.csv", "uncertain.csv", "unmatched.csv", "metadata.jsonl", "summary.json"):
        assert os.path.getsize(os.path.join(out, name)) > 0
    files = os.listdir(os.path.join(out, "images"))
    assert len(files) == summary["matched"] and all(f.endswith(".webp") for f in files)
    with Image.open(os.path.join(out, "images", files[0])) as im:
        assert im.format == "WEBP" and max(im.size) <= 1000


def test_placeholder_shared_by_several_barcodes_is_not_kept_as_a_match(world):
    w, catalog, out = world
    _, pipe = run(w, catalog, out)
    pipe.export()
    for _, _, r in pipe.state.results("matched"):
        assert "placeholder" not in r["image_url"]


def test_api_key_is_never_written_to_disk(world):
    w, catalog, out = world
    _, pipe = run(w, catalog, out)
    pipe.export()
    pipe.state.close()
    for root, _, files in os.walk(out):
        for f in files:
            with open(os.path.join(root, f), "rb") as fh:
                assert b"demo-key" not in fh.read(), f


def test_verifier_is_asked_only_about_uncertain_candidates(world):
    w, catalog, out = world

    class Yes:
        calls = 0

        async def verify(self, product, candidate, image):
            Yes.calls += 1
            return "yes"

    summary, _ = run(w, catalog, out, verifier=Yes())
    assert 0 < Yes.calls < 40
    assert summary["verifier_calls"] == Yes.calls and summary["uncertain"] == 0
