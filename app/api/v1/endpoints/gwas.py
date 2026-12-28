from fastapi import APIRouter, HTTPException, UploadFile, Request, Form, Query
from fastapi.responses import Response
import re
import traceback
import uuid
import os
import shutil
# import hashlib

from app.config import get_settings
from app.db.studies_db import StudiesDBClient
from app.db.gwas_db import GwasDBClient
from app.db.redis import RedisClient
from app.logging_config import get_logger, time_endpoint
from app.services.email_service import EmailService
from app.models.schemas import (
    DeleteGwasRequest,
    ExtendedStudyExtraction,
    GwasUpload,
    ProcessGwasRequest,
    GwasStatus,
    UploadResultAssociation,
    UploadResultColocGroup,
    UploadResultColocPair,
    UploadResultRareResult,
    UploadResultStudyExtraction,
    UploadTraitResponse,
    UpdateGwasRequest,
    convert_duckdb_to_pydantic_model,
    convert_duckdb_tuples_to_dicts,
)
from app.rate_limiting import limiter, DEFAULT_RATE_LIMIT
from app.services.gwas_upload_service import GwasUploadService
from app.services.oci_service import OCIService
from app.db.utils import run_sync

settings = get_settings()
router = APIRouter()

logger = get_logger(__name__)

MAX_PROCESSING_UPLOADS_PER_USER = 5


@router.post(
    "",
    response_model=GwasUpload,
    summary="Upload a GWAS summary statistics file",
    description=(
        "Submits a GWAS file for colocalisation analysis. Returns a GUID to track processing status. "
        "Sends confirmation email and queues the file for background processing."
    ),
)
@time_endpoint
@limiter.limit(DEFAULT_RATE_LIMIT)
async def upload_gwas(request: Request, request_body_str: str = Form(..., alias="request"), file: UploadFile = None):
    file_directory = None
    try:

        def _validate_and_save_file():
            redis = RedisClient()

            request_body = ProcessGwasRequest.model_validate(request_body_str)
            processing_guids = redis.get_processing_guids_for_user(request_body.email)

            if len(processing_guids) >= MAX_PROCESSING_UPLOADS_PER_USER:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"You already have {len(processing_guids)} uploads processing "
                        f"(GUIDs: {', '.join(processing_guids)}). Please wait until one finishes."
                    ),
                )

            if request_body.compare_with_upload_guids:
                db = GwasDBClient()
                invalid_guids = []
                if len(request_body.compare_with_upload_guids) > 10:
                    raise HTTPException(
                        status_code=400,
                        detail="You can only compare with up to 10 uploads at a time.  If you wish to compare with more, please get in touch directly.",
                    )
                for guid in request_body.compare_with_upload_guids:
                    gwas = db.get_gwas_by_guid(guid)
                    if gwas is None:
                        invalid_guids.append(guid)
                    else:
                        gwas_model = convert_duckdb_to_pydantic_model(GwasUpload, gwas)
                        if gwas_model.status != GwasStatus.COMPLETED:
                            invalid_guids.append(f"{guid} (not completed)")
                if invalid_guids:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Invalid or incomplete upload GUIDs to compare with: {', '.join(invalid_guids)}. GUIDs must exist and be completed.",
                    )

                # Compare with everything linked to the requested uploads, so their existing comparisons stay symmetric
                expanded_guids, processing_guids = GwasUploadService().expand_compare_with_upload_guids(
                    request_body.compare_with_upload_guids
                )
                if processing_guids:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "Uploads linked to the ones you are comparing with are still processing: "
                            f"{', '.join(processing_guids)}. Please wait until they finish."
                        ),
                    )
                request_body.compare_with_upload_guids = expanded_guids

            # We might want to use a hash of the file contents to generate a GUID,
            # but for now we'll just use a random UUID.
            # sha256_hash = hashlib.sha256()
            file_path = os.path.join(settings.GWAS_DIR, f"{file.filename}")
            os.makedirs(os.path.dirname(file_path), exist_ok=True)

            with open(file_path, "wb") as buffer:
                while chunk := file.file.read(8192):
                    buffer.write(chunk)
                    # sha256_hash.update(chunk)

            # hash_bytes = sha256_hash.digest()[:16]
            # file_guid = str(uuid.UUID(bytes=hash_bytes))
            file_guid = str(uuid.uuid4())

            file_directory = os.path.join(settings.GWAS_DIR, file_guid)
            os.makedirs(file_directory, exist_ok=True)
            file_location = os.path.join(file_directory, file.filename)

            bucket_file_location = os.path.join("gwas_upload", file_guid, file.filename)
            os.rename(file_path, file_location)

            oci_service = OCIService()
            oci_service.upload_file(file_location, bucket_file_location)

            return redis, request_body, file_guid, file_directory, bucket_file_location

        redis, request_body, file_guid, file_directory, bucket_file_location = await run_sync(_validate_and_save_file)

        request_body.guid = file_guid
        request_body.status = GwasStatus.PROCESSING

        def _create_and_queue():
            db = GwasDBClient()
            gwas = db.create_gwas_upload(request_body)
            gwas = convert_duckdb_to_pydantic_model(GwasUpload, gwas)

            redis.add_gwas_to_queue(bucket_file_location, request_body.model_dump(mode="json"))
            queue_position = redis.get_queue_position(redis.process_gwas_queue, file_guid)
            return gwas, queue_position

        gwas, queue_position = await run_sync(_create_and_queue)

        email_service = EmailService()
        await email_service.send_submission_email(request_body.email, file_guid, queue_position)

        if os.path.exists(file_directory):
            shutil.rmtree(file_directory)

        return gwas
    except HTTPException as e:
        raise e
    except Exception as e:
        # Clean up file directory if there's an error
        if file_directory and os.path.exists(file_directory):
            shutil.rmtree(file_directory)

        logger.error(f"Error: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail=str(e))


@router.put(
    "/{guid}",
    summary="Update GWAS upload processing status",
    description=(
        "Called by the GWAS processing pipeline to report success or failure. "
        "On success, stores coloc results and sends a results email. On failure, sends a failure email."
    ),
)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def update_gwas(
    request: Request,
    guid: str,
    update_gwas_request: UpdateGwasRequest,
):
    try:

        def _load_and_process():
            gwas_upload_db = GwasDBClient()
            gwas_upload_service = GwasUploadService()

            gwas = gwas_upload_db.get_gwas_by_guid(guid)
            if gwas is None:
                raise HTTPException(status_code=404, detail=f"Uploaded GWAS with GUID {guid} not found")
            gwas = convert_duckdb_to_pydantic_model(GwasUpload, gwas)

            if not update_gwas_request.success:
                updated_gwas = gwas_upload_service.update_gwas_failure(gwas, update_gwas_request)
                return gwas, updated_gwas, False

            updated_gwas = gwas_upload_service.update_gwas_success(gwas, update_gwas_request)
            return gwas, updated_gwas, True

        gwas, updated_gwas, succeeded = await run_sync(_load_and_process)

        email_service = EmailService()
        if not succeeded:
            await email_service.send_failure_email(gwas.email, guid)
        else:
            await email_service.send_results_email(gwas.email, guid)

        return updated_gwas
    except HTTPException as e:
        raise e
    except Exception as e:
        error_traceback = traceback.format_exc()
        logger.error("Error: {error}\n{traceback}", error=str(e), traceback=error_traceback)
        raise HTTPException(status_code=500, detail=f"{str(e)}\n\n{error_traceback}")


@router.delete(
    "/{guid}",
    response_model=dict,
    summary="Delete a GWAS upload",
    description=(
        "Permanently deletes a GWAS upload and all of its results and files. "
        "Requires the email address used for the upload. Uploads that are still processing cannot be deleted."
    ),
)
@time_endpoint
@limiter.limit(DEFAULT_RATE_LIMIT)
async def delete_gwas(request: Request, guid: str, delete_gwas_request: DeleteGwasRequest):
    def _run():
        try:
            gwas = GwasDBClient().get_gwas_by_guid(guid)
            if gwas is None:
                raise HTTPException(status_code=404, detail=f"Uploaded GWAS with GUID {guid} not found")
            gwas = convert_duckdb_to_pydantic_model(GwasUpload, gwas)

            if gwas.email.strip().lower() != delete_gwas_request.email.strip().lower():
                raise HTTPException(status_code=403, detail="Email does not match the one used for this upload")

            if gwas.status == GwasStatus.PROCESSING:
                raise HTTPException(
                    status_code=409, detail="This upload is still processing and can't be deleted until it finishes"
                )

            GwasUploadService().delete_gwas_upload(guid)
            logger.info(f"Deleted GWAS upload with GUID {guid}")

            return {"message": f"Successfully deleted GWAS upload with GUID {guid}"}
        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=str(e))

    return await run_sync(_run)


@router.get(
    "/{guid}",
    response_model=UploadTraitResponse,
    summary="Get GWAS upload results",
    description=(
        "Returns processing status and, when complete, coloc groups, coloc pairs, rare results, and study extractions."
    ),
)
@time_endpoint
@limiter.limit(DEFAULT_RATE_LIMIT)
async def get_gwas(
    request: Request,
    guid: str,
    include_associations: bool = Query(False, description="Whether to include associations for SNPs"),
) -> UploadTraitResponse:
    def _run():
        try:
            studies_db = StudiesDBClient()
            gwas_upload_db = GwasDBClient()

            gwas = gwas_upload_db.get_gwas_by_guid(guid)
            if gwas is None:
                raise HTTPException(status_code=404, detail="GWAS not found")

            gwas = convert_duckdb_to_pydantic_model(GwasUpload, gwas)
            gwas.email = None

            if gwas.status != GwasStatus.COMPLETED:
                queue_status = None
                queue_position = None
                if gwas.status == GwasStatus.PROCESSING:
                    redis_client = RedisClient()
                    queue_status, queue_position = redis_client.get_gwas_queue_status(guid)

                return UploadTraitResponse(trait=gwas, queue_status=queue_status, queue_position=queue_position)

            coloc_group_rows, coloc_group_columns = gwas_upload_db.get_coloc_groups_by_gwas_upload_id(gwas.id)
            coloc_groups = [
                UploadResultColocGroup(**row)
                for row in convert_duckdb_tuples_to_dicts(coloc_group_rows, coloc_group_columns)
            ]
            coloc_pair_rows, coloc_pair_columns = gwas_upload_db.get_coloc_pairs_by_gwas_upload_id(gwas.id)
            coloc_pairs = [
                UploadResultColocPair(**row)
                for row in convert_duckdb_tuples_to_dicts(coloc_pair_rows, coloc_pair_columns)
            ]
            rare_result_rows, rare_result_columns = gwas_upload_db.get_rare_results_by_gwas_upload_id(gwas.id)
            rare_results = [
                UploadResultRareResult(**row)
                for row in convert_duckdb_tuples_to_dicts(rare_result_rows, rare_result_columns)
            ]

            # Collect study_extraction ids referenced by coloc_groups, coloc_pairs and rare_results, split by
            # source (covers the current upload, any compare_with uploads, and existing studies)
            upload_extraction_ids = list(
                {c.study_extraction_id for c in coloc_groups if c.source == "upload"}
                | {p.study_extraction_a_id for p in coloc_pairs if p.source_a == "upload"}
                | {p.study_extraction_b_id for p in coloc_pairs if p.source_b == "upload"}
                | {r.study_extraction_id for r in rare_results if r.source == "upload"}
            )
            # Existing rare rows have no study extraction when the GP map study had no rare group partner
            existing_extraction_ids = list(
                {c.study_extraction_id for c in coloc_groups if c.source == "existing"}
                | {p.study_extraction_a_id for p in coloc_pairs if p.source_a == "existing"}
                | {p.study_extraction_b_id for p in coloc_pairs if p.source_b == "existing"}
                | {r.study_extraction_id for r in rare_results if r.source == "existing" and r.study_extraction_id}
            )

            existing_extractions = convert_duckdb_to_pydantic_model(
                ExtendedStudyExtraction, studies_db.get_study_extractions_by_id(existing_extraction_ids)
            )
            existing_extractions = [
                UploadResultStudyExtraction(**e.model_dump(), source="existing", gwas_upload_id=None)
                for e in existing_extractions
                if e is not None
            ]

            upload_rows, upload_columns = gwas_upload_db.get_upload_study_extractions_for_response(
                upload_extraction_ids
            )
            upload_extractions = [
                UploadResultStudyExtraction(**row)
                for row in convert_duckdb_tuples_to_dicts(upload_rows, upload_columns)
            ]

            associations = None
            if include_associations:
                assoc_rows, assoc_columns = gwas_upload_db.get_associations_by_gwas_upload_id(gwas.id)
                associations = [
                    UploadResultAssociation(**row) for row in convert_duckdb_tuples_to_dicts(assoc_rows, assoc_columns)
                ]

            return UploadTraitResponse(
                trait=gwas,
                study_extractions=existing_extractions + upload_extractions,
                coloc_groups=coloc_groups,
                coloc_pairs=coloc_pairs,
                rare_results=rare_results,
                associations=associations,
            )

        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error in get_gwas: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=str(e))

    return await run_sync(_run)


@router.get(
    "/{guid}/summary-stats",
    summary="Download GWAS summary statistics",
    description="Downloads the processed GWAS summary statistics file, named gpmap_{upload name}_gwas_with_lbfs.tsv.gz.",
)
@time_endpoint
@limiter.limit(DEFAULT_RATE_LIMIT)
async def get_gwas_summary_stats(
    request: Request,
    guid: str,
):
    def _run():
        try:
            gwas_upload_db = GwasDBClient()
            gwas = gwas_upload_db.get_gwas_by_guid(guid)
            if gwas is None:
                raise HTTPException(status_code=404, detail="GWAS not found")
            gwas = convert_duckdb_to_pydantic_model(GwasUpload, gwas)

            oci_service = OCIService()
            file_content = oci_service.get_file(f"gwas_upload/{guid}/gwas_with_lbfs.tsv.gz")

            sanitized_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", gwas.name).strip("_")
            filename = f"gpmap_{sanitized_name}_gwas_with_lbfs.tsv.gz"

            return Response(
                content=file_content,
                media_type="application/gzip",
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )
        except HTTPException as e:
            raise e
        except Exception as e:
            logger.error(f"Error in get_gwas_summary_stats: {e}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=str(e))

    return await run_sync(_run)
