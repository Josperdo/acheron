import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router
from app.config import settings



class _StripQueryString(logging.Filter):
    """Drop query strings from uvicorn access-log lines.

    GET /query?q=... carries the user's question, which can name tenant
    users; it must not land in logs. Path and status are kept.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            record.args = (*args[:2], args[2].split("?", 1)[0], *args[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(_StripQueryString())

app = FastAPI(title="Acheron", description="Entra ID attack path visualizer (read-only)")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_methods=["GET"],
    allow_headers=["*"],
)

app.include_router(router)
