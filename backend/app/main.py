from fastapi import FastAPI

from app.routers import activity, admin, batches, drive, entries, me, notebooks, pages, people, projects, scans, settings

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


@app.get("/health")
def health():
    return {"status": "ok"}
