from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.routers import activity, admin, batches, drive, entries, me, notebooks, pages, people, projects, scans, settings
from app.services.page_image import OriginalMissingError

# No auto-generated docs pages (/docs, /redoc, /openapi.json): the API is
# reachable without the front gate's login check (it checks every request
# itself -- see nginx.conf.template), and those pages would list every
# route to anyone. tests/test_every_route_requires_login.py keeps it that way.
app = FastAPI(title="Journal Transcription", docs_url=None, redoc_url=None, openapi_url=None)

app.include_router(me.router)
app.include_router(settings.router)
app.include_router(projects.router)
app.include_router(notebooks.router)
app.include_router(scans.router)
app.include_router(pages.router)
app.include_router(batches.router)
app.include_router(entries.router)
app.include_router(people.router)
app.include_router(admin.router)
app.include_router(activity.router)
app.include_router(drive.router)


@app.exception_handler(OriginalMissingError)
def original_missing(request: Request, exc: OriginalMissingError):
    """Any route that needed a scan's original and found it gone: a clear
    message (and a header the frontend can check) instead of a bare 500."""
    name = Path(exc.path).name
    return JSONResponse(
        status_code=404,
        content={
            "detail": f"The original scan file {name} is missing, so this can't be shown or changed. "
            "The admin banner lists missing originals; Drive scans are re-downloaded automatically when Drive still has the same file."
        },
        headers={"X-Original-Missing": name},
    )


@app.get("/health")
def health():
    return {"status": "ok"}
