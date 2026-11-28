import traceback
from fastapi import APIRouter, HTTPException, Request, Path, Query
import json
import os

from app.config import get_settings
from app.db.gwas_db import GwasDBClient
from app.services.oci_service import OCIService
from app.models.schemas import convert_duckdb_to_pydantic_model, GwasUpload
from app.logging_config import get_logger, time_endpoint
from app.rate_limiting import limiter, DEFAULT_RATE_LIMIT
from app.services.studies_service import StudiesService
from app.services.associations_service import AssociationsService
from app.services.gwas_upload_service import GwasUploadService
from app.db.redis import RedisClient
from app.db.utils import run_sync

logger = get_logger(__name__)
router = APIRouter()

settings = get_settings()


@router.post(
    "/clear-cache/all",
    response_model=dict,
    include_in_schema=False,
    summary="Clear all Redis caches",
    description="Clears studies and associations Redis caches, including per-trait associations-full cache and table study ID cache.",
)
@time_endpoint
async def clear_cache(request: Request):
    def _run():
        try:
            studies_service = StudiesService()
            studies_service.clear_cache()
            associations_service = AssociationsService()
            associations_service.clear_cache()
            return {"message": "All caches cleared"}
        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error in clear_cache: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=str(e))

    return await run_sync(_run)


@router.post(
    "/clear-cache/studies",
    response_model=dict,
    include_in_schema=False,
    summary="Clear studies Redis cache",
    description="Clears Redis cache entries for studies, traits, genes, and search terms.",
)
@time_endpoint
async def clear_cache_studies(request: Request):
    def _run():
        try:
            studies_service = StudiesService()
            studies_service.clear_cache()
            return {"message": "Studies cache cleared"}
        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error in clear_cache_studies: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=str(e))

    return await run_sync(_run)


@router.get(
    "/rate-limiter",
    response_model=dict,
    include_in_schema=False,
    summary="Test rate limiter",
    description="Internal endpoint for testing rate limiting. Blocks after 3 calls per minute.",
)
@limiter.limit("3/minute")
async def rate_limiter(request: Request):
    """For testing rate limiting. Should block more than 2 calls per minute."""
    return {"success": True}


@router.get(
    "/gwas-dlq",
    response_model=dict,
    include_in_schema=False,
    summary="List GWAS dead letter queue entries",
    description="Returns all failed GWAS processing messages with error details from the dead letter queue.",
)
@time_endpoint
async def get_gwas_dlq(request: Request):
    """
    Get all entries in the GWAS dead letter queue.
    Returns the full list of failed messages with their error details.
    """

    def _run():
        try:
            redis_client = RedisClient()
            entries = redis_client.get_all_entries_from_dlq(redis_client.process_gwas_queue)
            return {"entries": entries}
        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error in get_gwas_dlq: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=str(e))

    return await run_sync(_run)


@router.post(
    "/gwas-dlq/{guid}/retry",
    response_model=dict,
    include_in_schema=False,
    summary="Retry a GWAS upload from DLQ",
    description="Moves a specific failed GWAS processing message from the dead letter queue back to the processing queue.",
)
@time_endpoint
async def retry_gwas_dlq_by_guid(
    request: Request, guid: str = Path(..., description="GUID of the GWAS upload to retry")
):
    """
    Reprocess a specific message from the GWAS dead letter queue by GUID.
    Moves the message back to the normal processing queue.
    """

    def _run():
        try:
            redis_client = RedisClient()
            success = redis_client.retry_guid_from_dlq(redis_client.process_gwas_queue, guid)

            if success:
                return {"message": f"Successfully moved message with GUID {guid} from DLQ to processing queue"}
            else:
                raise HTTPException(status_code=404, detail=f"Message with GUID {guid} not found in dead letter queue")
        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error in retry_gwas_dlq_by_guid: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=str(e))

    return await run_sync(_run)


@router.post(
    "/gwas-dlq/retry",
    response_model=dict,
    include_in_schema=False,
    summary="Retry all GWAS uploads from DLQ",
    description="Moves all failed GWAS processing messages from the dead letter queue back to the processing queue.",
)
@time_endpoint
async def retry_all_gwas_dlq(request: Request):
    """
    Reprocess all messages from the GWAS dead letter queue.
    Moves all messages back to the normal processing queue.
    """

    def _run():
        try:
            redis_client = RedisClient()
            guids = redis_client.get_all_guids_from_dlq(redis_client.process_gwas_queue)
            count = 0
            for guid in guids:
                if redis_client.retry_guid_from_dlq(redis_client.process_gwas_queue, guid):
                    count += 1

            return {"message": f"Successfully moved {count} message(s) from DLQ to processing queue", "count": count}
        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error in retry_all_gwas_dlq: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=str(e))

    return await run_sync(_run)


@router.post(
    "/gwas/{guid}/rerun",
    response_model=dict,
    include_in_schema=False,
    summary="Rerun a GWAS upload",
    description="Re-queues a GWAS upload for processing using its stored upload metadata.",
)
@time_endpoint
async def rerun_gwas(request: Request, guid: str = Path(..., description="GUID of the GWAS upload to rerun")):
    """
    Rerun a GWAS upload by GUID.
    """

    def _run():
        try:
            gwas_db = GwasDBClient()
            redis_client = RedisClient()
            oci_service = OCIService()

            gwas = gwas_db.get_gwas_by_guid(guid)
            if gwas is None:
                raise HTTPException(status_code=404, detail="GWAS not found")

            gwas = convert_duckdb_to_pydantic_model(GwasUpload, gwas)

            metadata_object_name = f"gwas_upload/{guid}/study_metadata.json"
            try:
                study_metadata = json.loads(oci_service.get_file(metadata_object_name))
            except Exception:
                raise HTTPException(status_code=404, detail=f"study_metadata.json not found for GWAS with GUID {guid}")

            raw_file_location = study_metadata.get("file_location")
            if not raw_file_location:
                raise HTTPException(
                    status_code=404,
                    detail=f"No file_location found in study_metadata.json for GWAS with GUID {guid}",
                )

            filename = os.path.basename(raw_file_location)
            file_location = f"gwas_upload/{guid}/{filename}"
            upload_metadata = json.loads(gwas.upload_metadata)
            # Include uploads that were compared with this one, so re-running it doesn't drop their results
            expanded_guids, processing_guids = GwasUploadService().expand_compare_with_upload_guids(
                upload_metadata.get("compare_with_upload_guids") or [], own_guid=guid
            )
            if processing_guids:
                raise HTTPException(
                    status_code=409,
                    detail=f"Uploads linked to this one are still processing: {', '.join(processing_guids)}",
                )
            upload_metadata["compare_with_upload_guids"] = expanded_guids
            redis_client.add_gwas_to_queue(file_location, upload_metadata)

            return {"message": f"Successfully rerun GWAS upload with GUID {guid}"}
        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error in rerun_gwas: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=str(e))

    return await run_sync(_run)


@router.post(
    "/gwas/cleanup-failed",
    response_model=dict,
    include_in_schema=False,
    summary="Clean up old failed GWAS uploads",
    description=(
        "Deletes the files and results of uploads that failed more than older_than_days ago, keeping the gwas_upload "
        "row (marked deleted). Uploads that are in the dead letter queue, the queue, or in progress are skipped."
    ),
)
@time_endpoint
@limiter.limit(DEFAULT_RATE_LIMIT)
async def cleanup_failed_gwas(
    request: Request,
    older_than_days: int = Query(
        30, ge=1, description="Only clean up uploads that failed more than this many days ago"
    ),
    dry_run: bool = Query(False, description="Only report what would be deleted"),
):
    def _run():
        try:
            redis_client = RedisClient()
            # Fail rather than treat an unreadable queue as empty, which would make everything in it look deletable
            redis_client.redis.ping()
            guids_to_keep = (
                set(redis_client.get_all_guids_from_dlq(redis_client.process_gwas_queue))
                | set(redis_client.get_guids_from_queue(redis_client.process_gwas_queue))
                | set(redis_client.get_guids_from_queue(redis_client.process_gwas_in_progress))
            )

            failed_guids = GwasDBClient().get_failed_gwas_guids_older_than(older_than_days)
            skipped = [guid for guid in failed_guids if guid in guids_to_keep]
            candidates = [guid for guid in failed_guids if guid not in guids_to_keep]
            result = {"dry_run": dry_run, "candidates": candidates, "skipped": skipped, "deleted": [], "errors": {}}
            if dry_run:
                return result

            gwas_upload_service = GwasUploadService()
            for guid in candidates:
                try:
                    gwas_upload_service.delete_gwas_upload(guid)
                    result["deleted"].append(guid)
                except Exception as e:
                    logger.error(f"Error cleaning up failed GWAS upload {guid}: {e}\n{traceback.format_exc()}")
                    result["errors"][guid] = str(e)
            logger.info(
                f"Cleaned up {len(result['deleted'])} failed GWAS uploads, "
                f"skipped {len(skipped)}, {len(result['errors'])} errors"
            )
            return result
        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error in cleanup_failed_gwas: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=str(e))

    return await run_sync(_run)


@router.delete(
    "/gwas-dlq",
    response_model=dict,
    include_in_schema=False,
    summary="Clear GWAS dead letter queue",
    description="Permanently removes all messages from the GWAS dead letter queue.",
)
@time_endpoint
@limiter.limit(DEFAULT_RATE_LIMIT)
async def clear_gwas_dlq(request: Request):
    """
    Delete all messages from the GWAS dead letter queue.
    This permanently removes all failed messages from the DLQ.
    """

    def _run():
        try:
            redis_client = RedisClient()
            success = redis_client.clear_dlq(redis_client.process_gwas_queue)

            if success:
                return {"message": "Successfully cleared all messages from dead letter queue"}
            else:
                raise HTTPException(status_code=500, detail="Failed to clear dead letter queue")
        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error in clear_gwas_dlq: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=str(e))

    return await run_sync(_run)


@router.delete(
    "/gwas/{guid}",
    response_model=dict,
    include_in_schema=False,
    summary="Delete a GWAS upload",
    description="Deletes a GWAS upload by GUID, including OCI files, database records, and queue entries.",
)
@time_endpoint
@limiter.limit(DEFAULT_RATE_LIMIT)
async def delete_gwas(request: Request, guid: str = Path(..., description="GUID of the GWAS upload to delete")):
    """
    Delete a GWAS upload by GUID.
    Deletes associated files from OCI and entries from the database.
    """

    def _run():
        try:
            GwasUploadService().delete_gwas_upload(guid)

            return {"message": f"Successfully deleted GWAS upload with GUID {guid} and all associated data"}
        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error in delete_gwas: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=str(e))

    return await run_sync(_run)
