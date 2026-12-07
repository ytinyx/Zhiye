from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles


def mount_workspace_assets(app: FastAPI) -> None:
    assets = Path(__file__).parent / "assets"
    app.mount("/assets", StaticFiles(directory=assets), name="workspace-assets")
