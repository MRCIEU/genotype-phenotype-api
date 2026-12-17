import traceback
from fastapi import APIRouter, HTTPException, Request

from app.db.studies_db import StudiesDBClient, get_map_version
from app.models.schemas import (
    ContactRequest,
    GPMapMetadata,
    GetStudySourcesResponse,
    StudySource,
    convert_duckdb_to_pydantic_model,
)
from app.rate_limiting import limiter, DEFAULT_RATE_LIMIT

from app.services.studies_service import StudiesService
from app.logging_config import get_logger, time_endpoint
from app.services.email_service import EmailService
from app.config import get_settings
from app.db.utils import run_sync

settings = get_settings()
logger = get_logger(__name__)
router = APIRouter()


@router.get(
    "/version",
    summary="Get API version",
    description=(
        "Returns the API version, the map version of the data it serves (null for data built before map "
        "versions were recorded) and the git SHA of the API build."
    ),
)
@time_endpoint
@limiter.limit(DEFAULT_RATE_LIMIT)
async def get_version(request: Request):
    map_version = await run_sync(get_map_version)
    return {"version": settings.VERSION, "map_version": map_version, "git_sha": settings.GIT_SHA or None}


@router.get(
    "/study_sources",
    response_model=GetStudySourcesResponse,
    summary="List GWAS study sources",
    description="Returns metadata about data sources (catalogues) included in the GP Map database.",
)
@time_endpoint
@limiter.limit(DEFAULT_RATE_LIMIT)
async def get_study_sources(request: Request) -> GetStudySourcesResponse:
    def _run():
        try:
            studies_db = StudiesDBClient()
            sources = studies_db.get_study_sources()
            sources = convert_duckdb_to_pydantic_model(StudySource, sources)
            return GetStudySourcesResponse(sources=sources)
        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error in get_study_sources: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=traceback.format_exc())

    return await run_sync(_run)


@router.get(
    "/gpmap_metadata",
    response_model=GPMapMetadata,
    summary="Get GP Map database metadata",
    description="Returns summary statistics about the GP Map database, including counts of traits, genes, and variants.",
)
@time_endpoint
@limiter.limit(DEFAULT_RATE_LIMIT)
async def get_gpmap_metadata(request: Request):
    def _run():
        try:
            studies_service = StudiesService()
            metadata = studies_service.get_gpmap_metadata()
            return metadata
        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error in get_study_metadata: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=str(e))

    return await run_sync(_run)


@router.post(
    "/contact",
    summary="Send a contact message",
    description="Sends a contact form submission to the GP Map team via email.",
)
@time_endpoint
@limiter.limit(DEFAULT_RATE_LIMIT)
async def contact(request: Request, request_body: ContactRequest):
    try:
        email_service = EmailService()
        await email_service.send_contact_email(
            request_body.email, request_body.reason, request_body.message, request_body.upload_id
        )
    except HTTPException as e:
        logger.error(f"Error in contact: {e}\n{traceback.format_exc()}")
        raise e
    except Exception as e:
        logger.error(f"Error in contact: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail=str(e))
