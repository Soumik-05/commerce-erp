from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import out

from . import service as imports

router = APIRouter(prefix="/imports", tags=["import"], route_class=AuthFirstRoute)
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
# Request body limit under /imports/ (app/main.py): the 5 MB file plus multipart overhead, so a file just over
# 5 MB still gets this module's "File is larger than 5 MB" instead of the app-wide limit.
BODY_LIMIT = imports.MAX_BYTES + 1024 * 1024


async def _read(file: UploadFile) -> bytes:
    data = await file.read(imports.MAX_BYTES + 1)   # never buffer more than the limit
    return data


@router.get("/template")
def template(ctx: Ctx = Depends(require("import.write"))):
    return Response(imports.template_bytes(), media_type=XLSX,
                    headers={"Content-Disposition": 'attachment; filename="erp_import_template.xlsx"'})


@router.post("/preview")
async def preview(file: UploadFile = File(...), ctx: Ctx = Depends(require("import.write")), db: Session = Depends(get_db)):
    """Validates only. Nothing is written."""
    r = imports.run_import(db, ctx, await _read(file), commit=False)
    db.rollback()
    return out(r)


@router.post("/commit")
async def commit(file: UploadFile = File(...), ctx: Ctx = Depends(require("import.write")), db: Session = Depends(get_db)):
    """All-or-nothing: if any row is invalid nothing is saved and the report lists every problem."""
    r = imports.run_import(db, ctx, await _read(file), commit=True)
    if not r["ok"]:
        db.rollback()
    return out(r)
