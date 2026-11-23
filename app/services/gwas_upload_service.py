import os
import shutil
from app.config import get_settings
from app.db.gwas_db import GwasDBClient
from app.db.redis import RedisClient
from app.services.oci_service import OCIService
from app.models.schemas import (
    GwasUpload,
    UpdateGwasRequest,
    UploadAssociation,
    UploadStudyExtraction,
    UploadColocGroup,
    UploadColocPair,
    StudyExtraction,
    GwasStatus,
    LdBlock,
    Variant,
    convert_duckdb_to_pydantic_model,
)
from app.db.studies_db import StudiesDBClient
from app.logging_config import get_logger

logger = get_logger(__name__)
settings = get_settings()


class GwasUploadService:
    def __init__(self):
        self.gwas_upload_db = GwasDBClient()
        self.studies_db = StudiesDBClient()

    def update_gwas_success(self, gwas: GwasUpload, update_gwas_request: UpdateGwasRequest):
        # First, delete any existing uploaded data for the gwas upload
        self.gwas_upload_db.delete_uploaded_data_for_gwas_upload_id(gwas.id)

        gwas.status = GwasStatus.COMPLETED.value
        ld_blocks = (
            [study.ld_block for study in update_gwas_request.study_extractions]
            + [coloc.ld_block for coloc in update_gwas_request.coloc_groups or []]
            + [pair.ld_block for pair in update_gwas_request.coloc_pairs or []]
        )
        ld_blocks = list(dict.fromkeys(ld_blocks))

        existing_ld_blocks = self.studies_db.get_ld_blocks_by_ld_block(ld_blocks)
        existing_ld_blocks = convert_duckdb_to_pydantic_model(LdBlock, existing_ld_blocks)
        ld_block_map = {ld_block.ld_block: ld_block.id for ld_block in existing_ld_blocks if ld_block}

        known_snps = [coloc.snp for coloc in update_gwas_request.coloc_groups] + [
            study.snp for study in update_gwas_request.study_extractions
        ]
        known_snps = list(set(known_snps))
        known_snps = self.studies_db.get_variants_by_snp_strings(known_snps)
        known_snps = convert_duckdb_to_pydantic_model(Variant, known_snps)

        study_extractions_snps = [study_extractions.snp for study_extractions in update_gwas_request.study_extractions]
        study_extractions_snps = self.studies_db.get_variants_by_snp_strings(study_extractions_snps)
        study_extractions_snps = convert_duckdb_to_pydantic_model(Variant, study_extractions_snps)

        upload_study_extractions = []
        for i, study in enumerate(update_gwas_request.study_extractions):
            upload_study_extractions.append(
                UploadStudyExtraction(
                    gwas_upload_id=gwas.id,
                    snp=study.snp,
                    unique_study_id=study.unique_study_id,
                    study=study.study,
                    file=study.file,
                    chr=study.chr,
                    bp=study.bp,
                    min_p=study.min_p,
                    ld_block=study.ld_block,
                    variant_id=study_extractions_snps[i].id if study_extractions_snps[i] else None,
                    ld_block_id=ld_block_map.get(study.ld_block),
                )
            )

        inserted_study_extractions = self.gwas_upload_db.populate_study_extractions(upload_study_extractions)
        upload_study_extractions = convert_duckdb_to_pydantic_model(UploadStudyExtraction, inserted_study_extractions)

        unique_study_ids = (
            [coloc.unique_study_id for coloc in update_gwas_request.coloc_groups or []]
            + [coloc_pair.unique_study_id_a for coloc_pair in update_gwas_request.coloc_pairs]
            + [coloc_pair.unique_study_id_b for coloc_pair in update_gwas_request.coloc_pairs]
        )
        unique_study_ids = list(set(unique_study_ids))

        # Studies from main studies DB (published/canonical)
        studies_study_extractions = self.studies_db.get_study_extractions_by_unique_study_id(unique_study_ids)
        studies_study_extractions = convert_duckdb_to_pydantic_model(StudyExtraction, studies_study_extractions)
        studies_study_extractions = [s for s in studies_study_extractions if s is not None]

        # Studies from other gwas uploads (compare_with)
        gwas_upload_study_extractions = self.gwas_upload_db.get_study_extractions_by_unique_study_id(
            unique_study_ids, exclude_gwas_upload_id=gwas.id
        )
        gwas_upload_study_extractions = convert_duckdb_to_pydantic_model(
            UploadStudyExtraction, gwas_upload_study_extractions
        )
        gwas_upload_study_extractions = [s for s in gwas_upload_study_extractions if s is not None]

        upload_study_id_map = {study.unique_study_id: study for study in upload_study_extractions}
        gwas_upload_study_id_map = {s.unique_study_id: s for s in gwas_upload_study_extractions}
        existing_study_id_map = {study.unique_study_id: study for study in studies_study_extractions}
        snp_map = {snp.snp: snp for snp in known_snps}

        upload_coloc_groups = []
        for i, coloc in enumerate(update_gwas_request.coloc_groups):
            upload_coloc_group = UploadColocGroup(
                gwas_upload_id=gwas.id,
                coloc_group_id=coloc.coloc_group_id,
                variant_id=snp_map.get(coloc.snp).id if snp_map.get(coloc.snp) else None,
                ld_block_id=ld_block_map.get(coloc.ld_block) if ld_block_map.get(coloc.ld_block) else None,
                h4_connectedness=coloc.h4_connectedness,
                h3_connectedness=coloc.h3_connectedness,
            )

            mapped_study_extraction = None

            if coloc.unique_study_id in upload_study_id_map:
                mapped_study_extraction = upload_study_id_map.get(coloc.unique_study_id)
                upload_coloc_group.upload_study_extraction_id = mapped_study_extraction.id
            elif coloc.unique_study_id in gwas_upload_study_id_map:
                mapped_study_extraction = gwas_upload_study_id_map.get(coloc.unique_study_id)
                upload_coloc_group.upload_study_extraction_id = mapped_study_extraction.id
            elif coloc.unique_study_id in existing_study_id_map:
                mapped_study_extraction = existing_study_id_map.get(coloc.unique_study_id)
                upload_coloc_group.existing_study_extraction_id = mapped_study_extraction.id
            else:
                raise ValueError(f"Study extraction not found for unique study id: {coloc.unique_study_id}")

            upload_coloc_group.ld_block_id = (
                ld_block_map.get(mapped_study_extraction.ld_block)
                if ld_block_map.get(mapped_study_extraction.ld_block)
                else None
            )
            upload_coloc_groups.append(upload_coloc_group)

        upload_coloc_pairs = []
        for i, coloc_pair in enumerate(update_gwas_request.coloc_pairs):
            upload_coloc_pair = UploadColocPair(
                gwas_upload_id=gwas.id,
                ld_block_id=ld_block_map.get(coloc_pair.ld_block) if ld_block_map.get(coloc_pair.ld_block) else None,
                h3=coloc_pair.h3,
                h4=coloc_pair.h4,
                false_positive=coloc_pair.false_positive,
                false_negative=coloc_pair.false_negative,
                ignore=coloc_pair.ignore,
            )

            if coloc_pair.unique_study_id_a in upload_study_id_map:
                upload_coloc_pair.upload_study_extraction_a_id = upload_study_id_map.get(
                    coloc_pair.unique_study_id_a
                ).id
            elif coloc_pair.unique_study_id_a in gwas_upload_study_id_map:
                upload_coloc_pair.upload_study_extraction_a_id = gwas_upload_study_id_map.get(
                    coloc_pair.unique_study_id_a
                ).id
            elif coloc_pair.unique_study_id_a in existing_study_id_map:
                upload_coloc_pair.existing_study_extraction_a_id = existing_study_id_map.get(
                    coloc_pair.unique_study_id_a
                ).id
            else:
                raise ValueError(f"Study extraction A not found for unique study id: {coloc_pair.unique_study_id_a}")

            if coloc_pair.unique_study_id_b in upload_study_id_map:
                upload_coloc_pair.upload_study_extraction_b_id = upload_study_id_map.get(
                    coloc_pair.unique_study_id_b
                ).id
            elif coloc_pair.unique_study_id_b in gwas_upload_study_id_map:
                upload_coloc_pair.upload_study_extraction_b_id = gwas_upload_study_id_map.get(
                    coloc_pair.unique_study_id_b
                ).id
            elif coloc_pair.unique_study_id_b in existing_study_id_map:
                upload_coloc_pair.existing_study_extraction_b_id = existing_study_id_map.get(
                    coloc_pair.unique_study_id_b
                ).id
            else:
                raise ValueError(f"Study extraction B not found for unique study id: {coloc_pair.unique_study_id_b}")

            upload_coloc_pairs.append(upload_coloc_pair)

        self.gwas_upload_db.populate_coloc_groups(upload_coloc_groups)
        self.gwas_upload_db.populate_coloc_pairs(upload_coloc_pairs)

        if update_gwas_request.associations:
            upload_associations = []
            # Many associations share a study_name, so resolve each one once: the lookup below would otherwise
            # query the studies DB and open a new gwas_upload.db connection (which can fail on a lock) per association
            study_ids_by_study_name = {}
            for assoc in update_gwas_request.associations:
                snp = snp_map.get(assoc.snp)
                if snp is None:
                    raise ValueError(f"SNP not found for SNP: {assoc.snp}")
                # existing_study_id = studies.db study id (when association is from a published study)
                # study_id = gwas_upload_id (when association is from current gwas or another gwas upload)
                if assoc.study_name not in study_ids_by_study_name:
                    existing_study_id = self.studies_db.get_study_id_by_study_name(assoc.study_name)
                    study_id = None
                    if existing_study_id is not None:
                        pass  # Association from studies.db - use existing_study_id
                    elif assoc.study_name == gwas.guid:
                        study_id = gwas.id  # Association from current gwas upload
                    else:
                        # Check if study_name is another gwas upload (compare_with)
                        other_gwas_row = self.gwas_upload_db.get_gwas_by_guid(assoc.study_name)
                        if other_gwas_row is not None:
                            other_gwas = convert_duckdb_to_pydantic_model(GwasUpload, other_gwas_row)
                            study_id = other_gwas.id  # Association from another gwas upload
                        else:
                            raise ValueError(f"Study not found for study name: {assoc.study_name}")
                    study_ids_by_study_name[assoc.study_name] = (existing_study_id, study_id)
                existing_study_id, study_id = study_ids_by_study_name[assoc.study_name]
                upload_associations.append(
                    UploadAssociation(
                        gwas_upload_id=gwas.id,
                        variant_id=snp.id,
                        study_id=study_id,
                        existing_study_id=existing_study_id,
                        beta=assoc.beta,
                        se=assoc.se,
                        p=assoc.p,
                        eaf=assoc.eaf,
                        imputed=assoc.imputed,
                    )
                )
            if upload_associations:
                self.gwas_upload_db.populate_associations(upload_associations)

        updated_gwas = self.gwas_upload_db.update_gwas_status(
            gwas.guid, GwasStatus.COMPLETED, message=update_gwas_request.message
        )
        updated_gwas = convert_duckdb_to_pydantic_model(GwasUpload, updated_gwas)
        return updated_gwas

    def update_gwas_failure(self, gwas: GwasUpload, update_gwas_request: UpdateGwasRequest):
        error_context = {
            "guid": gwas.guid,
            "failure_reason": update_gwas_request.failure_reason,
            "user_email": gwas.email if hasattr(gwas, "email") else "unknown",
        }

        failure_reason = update_gwas_request.failure_reason or ""
        is_expected_error = "Caught error" in failure_reason

        if is_expected_error:
            logger.warning(
                "GWAS processing failed for {guid}: {reason}",
                guid=gwas.guid,
                reason=failure_reason,
                extra=error_context,
            )
        else:
            logger.error(
                "GWAS processing failed for {guid}: {reason}",
                guid=gwas.guid,
                reason=failure_reason,
                extra=error_context,
            )

        gwas.status = GwasStatus.FAILED.value
        gwas.failure_reason = update_gwas_request.failure_reason
        gwas.message = update_gwas_request.message
        updated_gwas = self.gwas_upload_db.update_gwas_status(
            gwas.guid,
            GwasStatus.FAILED,
            failure_reason=update_gwas_request.failure_reason,
            message=update_gwas_request.message,
        )
        updated_gwas = convert_duckdb_to_pydantic_model(GwasUpload, updated_gwas)

        return updated_gwas

    def delete_gwas_upload(self, guid: str):
        if os.path.exists(f"{settings.GWAS_DIR}/{guid}/"):
            shutil.rmtree(f"{settings.GWAS_DIR}/{guid}/")

        oci_service = OCIService()
        oci_service.delete_prefix(f"gwas_upload/{guid}/")

        # The pipeline worker consumes the delete queue and removes the guid's files from the upload server
        redis_client = RedisClient()
        redis_client.add_delete_gwas_to_queue(guid)
        redis_client.remove_from_queue(redis_client.process_gwas_queue, guid)

        self.gwas_upload_db.delete_gwas_upload(guid)
