import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.routes import router


logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    application = FastAPI(title="Check My Citation API", version="0.1.0", docs_url="/docs/")
    settings = get_settings()
    allowed_origins = [origin for origin in settings.cors_origins if origin != "*"]
    if len(allowed_origins) != len(settings.cors_origins):
        logger.warning("cors_wildcard_origin_ignored")
    if allowed_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=allowed_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type"],
            expose_headers=["Retry-After", "X-History-Saved"],
        )
    application.include_router(router)

    @application.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return application


app = create_app()
