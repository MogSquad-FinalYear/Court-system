"""Indian Family Court Management System — FastAPI entrypoint."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.config import CORS_ORIGINS, ENABLE_PRISON_ROLE, HOST, PORT
from app.db import init_db
from app.routers import (
    auth,
    cases,
    documents,
    evidence,
    family,
    filing,
    integrations,
    orders,
    scheduling,
    tasks,
    users,
)
from app.services import extraction


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Indian Family Court Management System",
    version="0.2.0",
    lifespan=lifespan,
)

# Strictly enforce explicit CORS_ORIGINS when credentials are enabled.
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=_STATIC), name="static")

app.include_router(auth.router)
app.include_router(users.router)
app.include_router(cases.router)
app.include_router(filing.router)
app.include_router(documents.router)
app.include_router(evidence.router)
app.include_router(scheduling.router)
app.include_router(orders.router)
app.include_router(family.router)
app.include_router(tasks.router)
app.include_router(integrations.router)


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/ui", include_in_schema=False)
def ui() -> FileResponse:
    """Legacy static console. Production clients authenticate with RS256 Bearer tokens."""
    return FileResponse(_STATIC / "index.html")


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse("/ui")


@app.get("/health", tags=["meta"])
def health() -> dict:
    return {
        "status": "healthy",
        "domain": "indian_family_court",
        "features": {
            "document_management": "implemented",
            "evidence_management": "implemented",
            "case_filing": "implemented (placeholder fee schedule)",
            "scheduling": "implemented (reminders queued, not delivered)",
            "orders_and_judgments": "implemented (HMAC tamper-evidence, not PKI)",
            "family_court_modules": "implemented",
            "integration_hub": "implemented (mock adapters)",
        },
        "prison_role_enabled": ENABLE_PRISON_ROLE,
        "document_extraction_configured": extraction.is_configured(),
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=HOST, port=PORT, reload=True)
