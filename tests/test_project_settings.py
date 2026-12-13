"""Settings > Project settings works on any registered paper, not only the active one."""

from pathlib import Path

from fastapi.testclient import TestClient

from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


def test_another_project_than_the_active_one(tmp_path: Path, config_dir: Path) -> None:
    registry = ProjectRegistry(config_dir)
    for name in ("first", "second"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "main.tex").write_text("x", encoding="utf-8")
        registry.add_project(name, folder, "")
    registry.set_active("first")
    client = TestClient(create_app(config_dir=config_dir))

    saved = client.put("/api/project/language?project=second", json={"language": "vi"})
    assert saved.json()["project"] == "second" and saved.json()["language"] == "vi"
    assert client.get("/api/project/language?project=second").json()["language"] == "vi"
    assert client.get("/api/project/language").json() == {
        "project": "first",
        "language": "en",
        "main_tex": "main.tex",
        "packages": False,
    }
    assert client.get("/api/project/language?project=ghost").status_code == 404
