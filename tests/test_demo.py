import json
import shutil

import pytest

from overture_valhalla import demo
from overture_valhalla.loader import build


def test_demo_configs_are_reusable(tmp_path):
    roads = demo._inputs(tmp_path)
    assert roads["type"] == "FeatureCollection"
    assert {f["properties"]["id"] for f in roads["features"]} == {"north", "east", "south", "west"}
    assert all(f["geometry"]["type"] == "LineString" for f in roads["features"])
    before = build(tmp_path / "before.toml", tmp_path / "before")
    after = build(tmp_path / "after.toml", tmp_path / "after")
    assert before["rows"] == after["rows"] == [("block", 4)]
    assert after["changed by closure"] == 1


@pytest.mark.docker
@pytest.mark.skipif(not shutil.which("docker"), reason="needs docker")
def test_demo_routes(tmp_path, image):
    data = json.loads(json.dumps(demo.generate(tmp_path)))
    before, after = data["routes"]["before"], data["routes"]["after"]
    for result in [*before.values(), *after.values()]:
        assert result["line"][0] == data["start"]
        assert result["line"][-1] == data["end"]
        assert result["km"] > 0 and result["seconds"] > 0
    assert before["auto"]["segments"] == ["south", "west", "north"]
    assert after["auto"]["segments"] == ["south", "east", "north"]
    assert after["auto"]["km"] > before["auto"]["km"]
    assert after["pedestrian"] == before["pedestrian"]
    assert after["pedestrian"]["segments"] == ["south", "west", "north"]


def test_demo_html_embeds_the_data_without_external_resources():
    sample = {"version": "test", "roads": ["</script>"]}
    page = demo.render(sample)
    assert "__TRIPS__" not in page
    assert page.count("</script>") == 1
    assert "<script src=" not in page and "fetch(" not in page
    assert json.loads(page.split("const data = ")[1].split(";")[0]) == sample


def test_demo_refuses_to_replace_an_existing_folder(tmp_path, monkeypatch, capsys):
    from overture_valhalla import cli

    monkeypatch.setattr("sys.argv", ["x", "demo", "--out", str(tmp_path)])
    assert cli.main() == 1
    assert "already exists" in capsys.readouterr().err


def test_demo_command_keeps_the_inputs_alongside_the_page(tmp_path, monkeypatch):
    from overture_valhalla import cli

    out = tmp_path / "example"
    monkeypatch.setattr("sys.argv", ["x", "demo", "--out", str(out)])
    monkeypatch.setattr(demo, "build_image", lambda: None)
    monkeypatch.setattr(demo, "generate", demo._inputs)
    assert cli.main() == 0
    assert (out / "index.html").is_file()
    assert (out / "after.toml").is_file()
    assert (out / "closure.parquet").is_file()
