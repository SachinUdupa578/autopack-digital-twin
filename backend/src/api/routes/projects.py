"""Project File (.autopack) API routes."""
from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ...security import require_roles
from ...projects.manager import get_project_manager

router = APIRouter(prefix="/projects", tags=["projects"])


class SaveProjectRequest(BaseModel):
    name: str = "autopack_factory_run"


@router.get("")
async def list_projects(
    user: dict = Depends(require_roles("viewer", "operator", "admin")),
) -> list[dict]:
    mgr = get_project_manager()
    return mgr.list_saved_projects()


@router.post("/save")
async def save_project(
    req: SaveProjectRequest,
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    mgr = get_project_manager()
    try:
        path = mgr.save_project_file(req.name)
        return {"status": "ok", "saved_path": path, "project_name": req.name}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/load/{project_name}")
async def load_project(
    project_name: str,
    user: dict = Depends(require_roles("operator", "admin")),
) -> dict:
    mgr = get_project_manager()
    try:
        data = mgr.load_project_file(project_name)
        return {"status": "ok", "project": data}
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project file not found")
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
