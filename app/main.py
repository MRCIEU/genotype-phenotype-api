import sentry_sdk

from slowapi.errors import RateLimitExceeded
from slowapi import _rate_limit_exceeded_handler

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.middleware.security import SecurityMiddleware

from app.middleware.analytics import AnalyticsMiddleware
from app.api.v1.router import api_router
from app.config import get_settings
from app.db.studies_db import StudiesDBClient
from app.db.gwas_db import GwasDBClient
from app.db.redis import RedisClient
from app.db.utils import run_sync
from app.logging_config import get_logger
from app.rate_limiting import limiter

settings = get_settings()
logger = get_logger("app.main")

UPLOAD_STUCK_THRESHOLD_SECONDS = 24 * 60 * 60


def create_app() -> FastAPI:
    if not settings.DEBUG:
        sentry_sdk.init(dsn=settings.SENTRY_DSN, send_default_pii=True)

    app = FastAPI(
        title="Genotype Phenotype API",
        description="API for accessing genotype-phenotype data",
        version=settings.VERSION,
        debug=settings.DEBUG,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        # nginx serves the API under /api and strips the prefix, so the docs need to call /api
        servers=[
            {"url": "/api", "description": "Production"},
            {"url": "/", "description": "Local dev on port 8000"},
        ],
    )

    app.add_middleware(SecurityMiddleware)

    # Add analytics middleware (after security, before CORS)
    app.add_middleware(AnalyticsMiddleware)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:80",
            "http://localhost",
            "http://localhost:5173",
            "http://127.0.0.1",
            "http://127.0.0.1:80",
            "http://127.0.0.1:5173",
            "http://gpmap.opengwas.io",
            "https://gpmap.opengwas.io/",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get(
        "/health",
        summary="Health check",
        description="Returns API health status and GWAS processing queue sizes.",
    )
    async def health_check(request: Request):
        redis_client = RedisClient()
        StudiesDBClient()

        peeked_queue = redis_client.peek_queue(redis_client.process_gwas_queue)
        dead_letter_queue = redis_client.peek_queue(redis_client.process_gwas_dlq)
        in_progress_queue = redis_client.peek_queue(redis_client.process_gwas_in_progress)

        return {
            "status": "healthy",
            "queue_size": len(peeked_queue),
            "queue": peeked_queue,
            "in_progress_queue_size": len(in_progress_queue),
            "dead_letter_queue": len(dead_letter_queue),
        }

    @app.get(
        "/upload-health",
        summary="GWAS upload health check",
        description=(
            "Returns counts of GWAS uploads by processing status, age of the oldest "
            "still-unprocessed upload, the timestamp of the most recently completed upload, "
            "and cross-checks those GUIDs against Redis queues. "
            "Returns 503 if a processing upload has been unprocessed for more than 24 hours."
        ),
    )
    async def upload_health_check(request: Request):
        def _run():
            upload_status_counts = GwasDBClient().get_upload_status_counts()
            redis_client = RedisClient()

            queued = redis_client.peek_queue(redis_client.process_gwas_queue)
            in_progress = redis_client.peek_queue(redis_client.process_gwas_in_progress)
            dlq = redis_client.peek_queue(redis_client.process_gwas_dlq)

            def _guids_from_messages(messages: list) -> list[str]:
                guids = []
                for message in messages:
                    if not isinstance(message, dict):
                        continue
                    guid = message.get("metadata", {}).get("guid")
                    if guid:
                        guids.append(guid)
                return guids

            redis_queue_guids = _guids_from_messages(queued)
            redis_in_progress_guids = _guids_from_messages(in_progress)
            redis_active_guids = set(redis_queue_guids) | set(redis_in_progress_guids)
            db_processing_guids = set(upload_status_counts.get("processing_guids") or [])

            payload = {
                "status": "healthy",
                **upload_status_counts,
                "redis_queue_size": len(queued),
                "redis_in_progress_size": len(in_progress),
                "redis_dlq_size": len(dlq),
                "redis_queue_guids": redis_queue_guids,
                "redis_in_progress_guids": redis_in_progress_guids,
                "processing_not_in_redis": sorted(db_processing_guids - redis_active_guids),
                "redis_not_in_db_processing": sorted(redis_active_guids - db_processing_guids),
            }

            age_seconds = payload.get("oldest_unprocessed_age_seconds")
            if (
                (payload.get("processing_uploads") or 0) > 0
                and age_seconds is not None
                and age_seconds > UPLOAD_STUCK_THRESHOLD_SECONDS
            ):
                guid = payload.get("oldest_unprocessed_guid")
                payload["status"] = "unhealthy"
                payload["unhealthy_reason"] = (
                    f"Oldest processing upload {guid} has been unprocessed for {age_seconds}s (>24h)"
                )
                return JSONResponse(status_code=503, content=payload)

            return payload

        return await run_sync(_run)

    app.include_router(api_router, prefix="/v1")
    return app


app = create_app()

# Rate limiting config
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
