from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.import_process.api import file_import_service


@pytest.fixture
def upload_client(monkeypatch, tmp_path):
    graph = Mock()
    monkeypatch.setattr(file_import_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(file_import_service, "run_graph_task", graph)
    with TestClient(file_import_service.app) as client:
        yield SimpleNamespace(client=client, graph=graph, root=tmp_path)


def test_markdown_images_are_present_when_the_graph_starts(upload_client):
    markdown = b"# Panel\n\n![Panel](images/panel.png)\n\n![Cover](cover.JPEG)"
    image_contents = {"panel.png": b"panel bytes", "cover.JPEG": b"cover bytes"}

    def check_inputs(task_id, local_dir, markdown_path):
        assert Path(local_dir).name == task_id
        assert Path(markdown_path).read_bytes() == markdown
        image_dir = Path(local_dir) / "images"
        assert image_dir.is_dir()
        assert {file.name: file.read_bytes() for file in image_dir.iterdir()} == image_contents

    upload_client.graph.side_effect = check_inputs
    response = upload_client.client.post("/upload", files=[
        ("files", ("manual.md", markdown, "text/markdown")),
        ("images", ("panel.png", image_contents["panel.png"], "image/png")),
        ("images", ("cover.JPEG", image_contents["cover.JPEG"], "image/jpeg")),
    ])

    assert response.status_code == 200
    payload = response.json()
    assert payload["code"] == 200
    assert payload["message"] == "Files uploaded successfully, total: 1"
    assert len(payload["task_ids"]) == 1
    assert upload_client.graph.call_count == 1
    assert upload_client.graph.call_args.args[0] == payload["task_ids"][0]


def test_ordinary_batch_retains_one_task_and_directory_per_document(upload_client):
    documents = {"manual.md": b"# text only", "manual.pdf": b"%PDF-sample"}
    response = upload_client.client.post("/upload", files=[
        ("files", (name, content)) for name, content in documents.items()
    ])

    assert response.status_code == 200
    payload = response.json()
    tasks = upload_client.graph.call_args_list
    assert payload["task_ids"] == [task.args[0] for task in tasks]
    assert len(set(payload["task_ids"])) == len(documents)
    assert {Path(task.args[2]).name: Path(task.args[2]).read_bytes() for task in tasks} == documents
    assert all(not (Path(task.args[1]) / "images").exists() for task in tasks)


def test_uppercase_markdown_suffix_reaches_image_processing(monkeypatch, tmp_path):
    monkeypatch.setattr(file_import_service, "PROJECT_ROOT", tmp_path)
    with TestClient(file_import_service.app) as client:
        upload = client.post("/upload", files=[
            ("files", ("manual.MD", b"![Panel](missing.png)")),
            ("images", ("other.png", b"image bytes")),
        ])
        assert upload.status_code == 200
        status = client.get(f"/status/{upload.json()['task_ids'][0]}").json()

    assert status["status"] == "failed"
    assert "images/missing.png" in status["error"]


def test_failed_image_write_leaves_no_partial_task(upload_client, monkeypatch):
    copy_file = file_import_service.shutil.copyfileobj

    def fail_on_image(source, destination):
        if Path(destination.name).name == "panel.png":
            raise OSError("image write failed")
        copy_file(source, destination)

    monkeypatch.setattr(file_import_service.shutil, "copyfileobj", fail_on_image)
    with pytest.raises(OSError, match="image write failed"):
        upload_client.client.post("/upload", files=[
            ("files", ("manual.md", b"![Panel](panel.png)")),
            ("images", ("panel.png", b"panel bytes")),
        ])

    upload_client.graph.assert_not_called()
    assert not list((upload_client.root / "output").glob("*/*"))


def test_status_surfaces_missing_markdown_image(monkeypatch, tmp_path):
    monkeypatch.setattr(file_import_service, "PROJECT_ROOT", tmp_path)
    with TestClient(file_import_service.app) as client:
        upload = client.post("/upload", files={"files": ("manual.md", b"![Panel](panel.png)")})
        assert upload.status_code == 200
        task_id = upload.json()["task_ids"][0]
        status = client.get(f"/status/{task_id}").json()

    assert status["status"] == "failed"
    assert "缺少配图 images/panel.png" in status["error"]


def test_status_omits_internal_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(file_import_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(file_import_service.kb_import_app, "stream", Mock(side_effect=RuntimeError("internal failure")))
    with TestClient(file_import_service.app) as client:
        upload = client.post("/upload", files={"files": ("manual.md", b"![Panel](panel.png)")})
        assert upload.status_code == 200
        task_id = upload.json()["task_ids"][0]
        status = client.get(f"/status/{task_id}").json()

    assert status["status"] == "failed"
    assert "error" not in status


@pytest.mark.parametrize(("document_names", "image_names"), [
    (["manual.pdf"], ["panel.png"]),
    (["manual.md", "other.md"], ["panel.png"]),
    (["manual.md", "manual.pdf"], ["panel.png"]),
    (["manual.md"], ["first.png", "../panel.png"]),
    (["manual.md"], ["nested\\panel.png"]),
    (["manual.md"], ["C:panel.png"]),
    (["manual.md"], ["C:\\nested\\panel.png"]),
    (["manual.md"], ["\\\\server\\share\\panel.png"]),
    (["manual.md"], ["CON.panel.png"]),
    (["manual.md"], ["panel.png."]),
    (["manual.md"], [" panel.png"]),
    (["manual.md"], ["panel.png", "PANEL.PNG"]),
    (["manual.md"], ["panel.svg"]),
    (["valid.pdf", "../manual.md"], []),
    (["valid.pdf", "notes.txt"], []),
    (["AUX.pdf"], []),
])
def test_invalid_file_combinations_are_rejected_before_writing(upload_client, document_names, image_names):
    # Send the filenames unmodified so the HTTP client cannot strip Windows drive paths.
    parts = [("files", name) for name in document_names] + [("images", name) for name in image_names]
    body = "".join(
        f'--test-boundary\r\nContent-Disposition: form-data; name="{field}"; filename="{name}"\r\n\r\ndata\r\n'
        for field, name in parts
    ) + "--test-boundary--\r\n"
    response = upload_client.client.post(
        "/upload",
        content=body.encode("ascii"),
        headers={"Content-Type": "multipart/form-data; boundary=test-boundary"},
    )

    assert response.status_code == 400
    assert response.json()["detail"]
    assert not (upload_client.root / "output").exists()
    upload_client.graph.assert_not_called()
