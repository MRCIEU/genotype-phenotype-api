from dataclasses import dataclass
import json
import os
import shutil
from typing import Optional
from app.config import get_settings
from app.db.gwas_db import GwasDBClient
from app.db.redis import RedisClient
from app.services.oci_service import OCIService
from app.models.schemas import (
    GwasUpload,
    UpdateGwasCompareUpdate,
    UpdateGwasRequest,
    UploadAssociation,
    UploadStudyExtraction,
    UploadColocGroup,
    UploadColocPair,
    UploadRareResult,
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

# The worker names an upload's rare half (variants with a low EAF) `{guid}-rare`
RARE_SUFFIX = "-rare"


@dataclass
class StudyExtractionLookup:
    """Finds a study extraction by unique_study_id: first the ones this run created, then other uploads', then existing studies'."""

    upload: dict
    other_uploads: dict
    existing: dict

    def resolve(self, unique_study_id: str, side: str = ""):
        """Returns (existing_study_extraction_id, upload_study_extraction_id, study_extraction)."""
        if unique_study_id in self.upload:
            return None, self.upload[unique_study_id].id, self.upload[unique_study_id]
        if unique_study_id in self.other_uploads:
            return None, self.other_uploads[unique_study_id].id, self.other_uploads[unique_study_id]
        if unique_study_id in self.existing:
            return self.existing[unique_study_id].id, None, self.existing[unique_study_id]
        raise ValueError(f"Study extraction{side} not found for unique study id: {unique_study_id}")


class GwasUploadService:
    def __init__(self):
        self.gwas_upload_db = GwasDBClient()
        self.studies_db = StudiesDBClient()

    def expand_compare_with_upload_guids(
        self, compare_with_upload_guids: list[str], own_guid: Optional[str] = None
    ) -> tuple[list[str], list[str]]:
        """
        Expand a compare list to the transitive closure of comparison links over completed and processing uploads.
        Links are undirected: if A was compared with B they are linked, whichever of them was uploaded first.
        Without this, comparing C with A would replace A's results in their shared LD blocks with a view
        that has no B in it, silently losing the A-B comparison.
        `own_guid` is the upload being (re-)run: uploads that were compared with it are included as well.
        Returns (completed guids, guids still processing). Callers should refuse to queue while any are processing,
        since the queued upload would have to be compared with results that don't exist yet.
        """
        uploads = convert_duckdb_to_pydantic_model(GwasUpload, self.gwas_upload_db.get_gwases())
        linkable_statuses = (GwasStatus.COMPLETED, GwasStatus.PROCESSING)
        linkable = {upload.guid: upload for upload in uploads if upload and upload.status in linkable_statuses}

        links = {guid: set() for guid in linkable}
        for guid, upload in linkable.items():
            for linked_guid in self._get_compare_with_upload_guids(upload):
                if linked_guid in linkable:
                    links[guid].add(linked_guid)
                    links[linked_guid].add(guid)

        seeds = list(compare_with_upload_guids)
        if own_guid:
            seeds += sorted(
                guid for guid, upload in linkable.items() if own_guid in self._get_compare_with_upload_guids(upload)
            )
        expanded = []
        to_visit = [guid for guid in seeds if guid in linkable]
        while to_visit:
            guid = to_visit.pop(0)
            if guid in expanded or guid == own_guid:
                continue
            expanded.append(guid)
            to_visit.extend(sorted(links[guid]))
        completed_guids = [guid for guid in expanded if linkable[guid].status == GwasStatus.COMPLETED]
        processing_guids = [guid for guid in expanded if linkable[guid].status == GwasStatus.PROCESSING]
        return completed_guids, processing_guids

    @staticmethod
    def _get_compare_with_upload_guids(upload: GwasUpload) -> list[str]:
        try:
            return json.loads(upload.upload_metadata or "{}").get("compare_with_upload_guids") or []
        except ValueError:
            return []

    def _get_valid_compare_updates(self, gwas: GwasUpload, compare_updates: list[UpdateGwasCompareUpdate]) -> dict:
        """Maps guid -> (compared upload, its update) for the updates that can be applied; skips and logs the rest."""
        valid_compare_updates = {}
        for compare_update in compare_updates:
            compare_gwas_row = self.gwas_upload_db.get_gwas_by_guid(compare_update.guid)
            compare_gwas = convert_duckdb_to_pydantic_model(GwasUpload, compare_gwas_row) if compare_gwas_row else None
            if compare_update.guid == gwas.guid or compare_gwas is None or compare_gwas.status != GwasStatus.COMPLETED:
                logger.warning(
                    f"Skipping compare_update for {compare_update.guid} while updating {gwas.guid}: "
                    "upload is this upload, unknown, deleted or not completed"
                )
                continue
            valid_compare_updates[compare_update.guid] = (compare_gwas, compare_update)
        return valid_compare_updates

    def _resolve_association_study_ids(self, gwas: GwasUpload, associations: list) -> dict:
        """
        Maps each association study_name to (existing_study_id, study_id), resolved once per study_name rather
        than per association, which would query the studies DB and open a gwas_upload.db connection each time.
        existing_study_id = studies.db study id (when the association is from a published study)
        study_id = gwas_upload_id (when the association is from this gwas or another gwas upload)
        """
        study_ids_by_study_name = {}
        for study_name in {assoc.study_name for assoc in associations}:
            existing_study_id = self.studies_db.get_study_id_by_study_name(study_name)
            study_id = None
            if existing_study_id is not None:
                pass  # Association from studies.db - use existing_study_id
            elif study_name in (gwas.guid, f"{gwas.guid}{RARE_SUFFIX}"):
                study_id = gwas.id  # Association from current gwas upload (or its rare half)
            else:
                # Check if study_name is another gwas upload (compare_with), or its rare half
                other_gwas_row = self.gwas_upload_db.get_gwas_by_guid(study_name.removesuffix(RARE_SUFFIX))
                if other_gwas_row is None:
                    raise ValueError(f"Study not found for study name: {study_name}")
                study_id = convert_duckdb_to_pydantic_model(GwasUpload, other_gwas_row).id  # Another gwas upload
            study_ids_by_study_name[study_name] = (existing_study_id, study_id)
        return study_ids_by_study_name

    @staticmethod
    def _build_upload_coloc_groups(gwas_upload_id, coloc_groups, lookup, ld_block_map, snp_map, group_id_offset=0):
        upload_coloc_groups = []
        for coloc in coloc_groups:
            existing_study_extraction_id, upload_study_extraction_id, extraction = lookup.resolve(coloc.unique_study_id)
            snp = snp_map.get(coloc.snp)
            upload_coloc_groups.append(
                UploadColocGroup(
                    gwas_upload_id=gwas_upload_id,
                    coloc_group_id=coloc.coloc_group_id + group_id_offset,
                    existing_study_extraction_id=existing_study_extraction_id,
                    upload_study_extraction_id=upload_study_extraction_id,
                    variant_id=snp.id if snp else None,
                    ld_block_id=ld_block_map.get(extraction.ld_block),
                    h4_connectedness=coloc.h4_connectedness,
                    h3_connectedness=coloc.h3_connectedness,
                )
            )
        return upload_coloc_groups

    @staticmethod
    def _build_upload_coloc_pairs(gwas_upload_id, coloc_pairs, lookup, ld_block_map):
        upload_coloc_pairs = []
        for coloc_pair in coloc_pairs:
            existing_a_id, upload_a_id, _ = lookup.resolve(coloc_pair.unique_study_id_a, " A")
            existing_b_id, upload_b_id, _ = lookup.resolve(coloc_pair.unique_study_id_b, " B")
            upload_coloc_pairs.append(
                UploadColocPair(
                    gwas_upload_id=gwas_upload_id,
                    existing_study_extraction_a_id=existing_a_id,
                    upload_study_extraction_a_id=upload_a_id,
                    existing_study_extraction_b_id=existing_b_id,
                    upload_study_extraction_b_id=upload_b_id,
                    ld_block_id=ld_block_map.get(coloc_pair.ld_block),
                    h3=coloc_pair.h3,
                    h4=coloc_pair.h4,
                    false_positive=coloc_pair.false_positive,
                    false_negative=coloc_pair.false_negative,
                    ignore=coloc_pair.ignore,
                )
            )
        return upload_coloc_pairs

    @staticmethod
    def _build_upload_associations(gwas_upload_id, associations, snp_map, study_ids_by_study_name):
        upload_associations = []
        for assoc in associations:
            snp = snp_map.get(assoc.snp)
            if snp is None:
                raise ValueError(f"SNP not found for SNP: {assoc.snp}")
            existing_study_id, study_id = study_ids_by_study_name[assoc.study_name]
            upload_associations.append(
                UploadAssociation(
                    gwas_upload_id=gwas_upload_id,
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
        return upload_associations

    @staticmethod
    def _build_upload_rare_results(
        gwas_upload_id, rare_results, lookup, existing_study_ids, ld_block_map, snp_map, gene_map
    ):
        """
        Rare result rows for an upload. Group ids are only unique within an LD block, so each distinct
        (ld_block, rare_result_group_id) pair is renumbered from 1. A row is a GP map study's
        when its study name is in the studies DB, otherwise an upload's rare half. Like coloc groups, a row that
        resolves to neither, or whose variant isn't in the studies DB, raises.
        """
        group_ids = {}
        upload_rare_results = []
        for rare in rare_results:
            snp = snp_map.get(rare.snp)
            if snp is None:
                raise ValueError(f"SNP not found for rare result SNP: {rare.snp}")
            existing_study_id = existing_study_ids.get(rare.study)
            existing_study_extraction_id = None
            upload_study_extraction_id = None
            if existing_study_id is not None:
                # A GP map rare study only has a study extraction if it had a rare group partner in the last pipeline run
                existing_extraction = lookup.existing.get(rare.unique_study_id)
                existing_study_extraction_id = existing_extraction.id if existing_extraction else None
            else:
                upload_extraction = lookup.upload.get(rare.unique_study_id) or lookup.other_uploads.get(
                    rare.unique_study_id
                )
                if upload_extraction is None:
                    raise ValueError(
                        f"Study not found for rare result study {rare.study} (unique study id: {rare.unique_study_id})"
                    )
                upload_study_extraction_id = upload_extraction.id

            group_key = (rare.ld_block, rare.rare_result_group_id)
            if group_key not in group_ids:
                group_ids[group_key] = len(group_ids) + 1
            upload_rare_results.append(
                UploadRareResult(
                    gwas_upload_id=gwas_upload_id,
                    rare_result_group_id=group_ids[group_key],
                    existing_study_id=existing_study_id,
                    existing_study_extraction_id=existing_study_extraction_id,
                    upload_study_extraction_id=upload_study_extraction_id,
                    variant_id=snp.id,
                    ld_block_id=ld_block_map.get(rare.ld_block),
                    gene_id=gene_map.get(rare.gene) if rare.gene else None,
                    min_p=rare.min_p,
                )
            )
        return upload_rare_results

    def update_gwas_success(self, gwas: GwasUpload, update_gwas_request: UpdateGwasRequest):
        """
        Stores a successful run's results for the upload, and applies the compare_updates to the uploads it was
        compared with, all in one transaction: any error rolls back all of it, including this upload's own results.
        """
        gwas.status = GwasStatus.COMPLETED.value
        coloc_groups = update_gwas_request.coloc_groups or []
        coloc_pairs = update_gwas_request.coloc_pairs or []
        associations = update_gwas_request.associations or []
        study_extractions = update_gwas_request.study_extractions or []
        rare_results = update_gwas_request.rare_results or []
        compare_updates = self._get_valid_compare_updates(gwas, update_gwas_request.compare_updates or [])
        all_compare_updates = [compare_update for _, compare_update in compare_updates.values()]

        # Everything that only reads is done before the write transaction, so the write connection to
        # gwas_upload.db (which blocks other readers and writers) is held for as short a time as possible
        compare_rare_results = [
            rare for compare_update in all_compare_updates for rare in compare_update.rare_results or []
        ]
        compare_study_extractions = [
            study for compare_update in all_compare_updates for study in compare_update.study_extractions or []
        ]
        ld_blocks = (
            [study.ld_block for study in study_extractions + compare_study_extractions]
            + [coloc.ld_block for coloc in coloc_groups]
            + [pair.ld_block for pair in coloc_pairs]
            + [rare.ld_block for rare in rare_results + compare_rare_results]
        )
        for compare_update in all_compare_updates:
            ld_blocks += (
                compare_update.ld_blocks
                + [coloc.ld_block for coloc in compare_update.coloc_groups or []]
                + [pair.ld_block for pair in compare_update.coloc_pairs or []]
            )
        ld_blocks = list(dict.fromkeys(ld_blocks))

        existing_ld_blocks = self.studies_db.get_ld_blocks_by_ld_block(ld_blocks)
        existing_ld_blocks = convert_duckdb_to_pydantic_model(LdBlock, existing_ld_blocks)
        ld_block_map = {ld_block.ld_block: ld_block.id for ld_block in existing_ld_blocks if ld_block}

        compare_groups = [
            coloc for compare_update in all_compare_updates for coloc in compare_update.coloc_groups or []
        ]
        compare_associations = [
            assoc for compare_update in all_compare_updates for assoc in compare_update.associations or []
        ]
        known_snps = list(
            {coloc.snp for coloc in coloc_groups}
            | {study.snp for study in study_extractions + compare_study_extractions}
            | {coloc.snp for coloc in compare_groups}
            | {assoc.snp for assoc in compare_associations}
            | {rare.snp for rare in rare_results + compare_rare_results}
        )
        known_snps = self.studies_db.get_variants_by_snp_strings(known_snps)
        known_snps = convert_duckdb_to_pydantic_model(Variant, known_snps)
        snp_map = {snp.snp: snp for snp in known_snps if snp}

        study_extractions_snps = [study.snp for study in study_extractions]
        study_extractions_snps = self.studies_db.get_variants_by_snp_strings(study_extractions_snps)
        study_extractions_snps = convert_duckdb_to_pydantic_model(Variant, study_extractions_snps)

        unique_study_ids = list(
            {coloc.unique_study_id for coloc in coloc_groups + compare_groups}
            | {pair.unique_study_id_a for pair in coloc_pairs}
            | {pair.unique_study_id_b for pair in coloc_pairs}
            | {
                unique_study_id
                for compare_update in all_compare_updates
                for pair in compare_update.coloc_pairs or []
                for unique_study_id in (pair.unique_study_id_a, pair.unique_study_id_b)
            }
            | {rare.unique_study_id for rare in rare_results + compare_rare_results}
            | {study.unique_study_id for study in compare_study_extractions}
        )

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

        existing_study_ids = {
            study: self.studies_db.get_study_id_by_study_name(study)
            for study in {rare.study for rare in rare_results + compare_rare_results}
        }
        rare_genes = list({rare.gene for rare in rare_results + compare_rare_results if rare.gene})
        gene_map = dict(self.studies_db.get_gene_ids_by_symbols(rare_genes))

        study_ids_by_study_name = self._resolve_association_study_ids(gwas, associations + compare_associations)
        # Associations are by far the largest part of the payload and don't depend on the new study extraction ids
        upload_associations = self._build_upload_associations(gwas.id, associations, snp_map, study_ids_by_study_name)
        compare_upload_associations = {
            guid: self._build_upload_associations(
                compare_gwas.id, compare_update.associations or [], snp_map, study_ids_by_study_name
            )
            for guid, (compare_gwas, compare_update) in compare_updates.items()
        }

        upload_study_extractions = [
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
            for i, study in enumerate(study_extractions)
        ]

        with self.gwas_upload_db.transaction() as conn:
            # Delete any existing uploaded data for the gwas upload first, so that repeating a PUT gives the same result
            self.gwas_upload_db.delete_uploaded_data_for_gwas_upload_id(gwas.id, conn=conn)

            inserted_study_extractions = self.gwas_upload_db.populate_study_extractions(
                upload_study_extractions, conn=conn
            )
            upload_study_extractions = convert_duckdb_to_pydantic_model(
                UploadStudyExtraction, inserted_study_extractions
            )

            # A compared upload has no stored extraction for a rare variant that formed no group in its own run.
            # Added before any rare results are built, as this upload's own rare results can include them too.
            stored_unique_study_ids = {s.unique_study_id for s in gwas_upload_study_extractions}
            new_compare_extractions = []
            for compare_gwas, compare_update in compare_updates.values():
                for study in compare_update.study_extractions or []:
                    if study.study != f"{compare_gwas.guid}{RARE_SUFFIX}":
                        raise ValueError(
                            f"compare_update for {compare_gwas.guid} has a study extraction of another study: "
                            f"{study.study}"
                        )
                    if study.unique_study_id in stored_unique_study_ids:
                        continue
                    stored_unique_study_ids.add(study.unique_study_id)
                    new_compare_extractions.append(
                        UploadStudyExtraction(
                            gwas_upload_id=compare_gwas.id,
                            snp=study.snp,
                            unique_study_id=study.unique_study_id,
                            study=study.study,
                            file=study.file,
                            chr=study.chr,
                            bp=study.bp,
                            min_p=study.min_p,
                            ld_block=study.ld_block,
                            variant_id=snp_map[study.snp].id if study.snp in snp_map else None,
                            ld_block_id=ld_block_map.get(study.ld_block),
                        )
                    )
            if new_compare_extractions:
                inserted_compare_extractions = self.gwas_upload_db.populate_study_extractions(
                    new_compare_extractions, conn=conn
                )
                gwas_upload_study_extractions += convert_duckdb_to_pydantic_model(
                    UploadStudyExtraction, inserted_compare_extractions
                )

            lookup = StudyExtractionLookup(
                upload={study.unique_study_id: study for study in upload_study_extractions},
                other_uploads={s.unique_study_id: s for s in gwas_upload_study_extractions},
                existing={study.unique_study_id: study for study in studies_study_extractions},
            )

            self.gwas_upload_db.populate_coloc_groups(
                self._build_upload_coloc_groups(gwas.id, coloc_groups, lookup, ld_block_map, snp_map), conn=conn
            )
            self.gwas_upload_db.populate_coloc_pairs(
                self._build_upload_coloc_pairs(gwas.id, coloc_pairs, lookup, ld_block_map), conn=conn
            )
            if upload_associations:
                self.gwas_upload_db.populate_associations(upload_associations, conn=conn)

            if rare_results or compare_rare_results:
                self.gwas_upload_db.populate_rare_results(
                    self._build_upload_rare_results(
                        gwas.id, rare_results, lookup, existing_study_ids, ld_block_map, snp_map, gene_map
                    ),
                    conn=conn,
                )

            for guid, (compare_gwas, compare_update) in compare_updates.items():
                self._apply_compare_update(
                    conn,
                    compare_gwas,
                    compare_update,
                    compare_upload_associations[guid],
                    lookup,
                    ld_block_map,
                    snp_map,
                )
                if compare_update.rare_results:
                    self._apply_compare_rare_results(
                        conn, compare_gwas, compare_update, lookup, existing_study_ids, ld_block_map, snp_map, gene_map
                    )

            updated_gwas = self.gwas_upload_db.update_gwas_status(
                gwas.guid, GwasStatus.COMPLETED, message=update_gwas_request.message, conn=conn
            )
        updated_gwas = convert_duckdb_to_pydantic_model(GwasUpload, updated_gwas)
        return updated_gwas

    def _apply_compare_update(self, conn, compare_gwas, compare_update, associations, lookup, ld_block_map, snp_map):
        """Replace a compared-with upload's results in the LD blocks the run covered with the run's view of them."""
        unknown_ld_blocks = [ld_block for ld_block in compare_update.ld_blocks if ld_block not in ld_block_map]
        if unknown_ld_blocks:
            logger.warning(f"compare_update for {compare_gwas.guid} has unknown LD blocks: {unknown_ld_blocks}")
        ld_block_ids = [ld_block_map[ld_block] for ld_block in compare_update.ld_blocks if ld_block in ld_block_map]

        db = self.gwas_upload_db
        replaced_variant_ids = db.delete_coloc_in_ld_blocks(conn, compare_gwas.id, ld_block_ids)

        # The incoming coloc_group_ids are numbered from 1, so shift them past the groups the upload keeps
        group_id_offset = db.get_max_coloc_group_id(conn, compare_gwas.id)
        coloc_groups = self._build_upload_coloc_groups(
            compare_gwas.id, compare_update.coloc_groups or [], lookup, ld_block_map, snp_map, group_id_offset
        )
        db.populate_coloc_groups(coloc_groups, conn=conn)
        db.populate_coloc_pairs(
            self._build_upload_coloc_pairs(compare_gwas.id, compare_update.coloc_pairs or [], lookup, ld_block_map),
            conn=conn,
        )

        db.replace_associations(conn, compare_gwas.id, associations)
        # Variants that were only in the groups just replaced, and are in no group now, no longer have associations
        db.delete_associations_without_coloc_group(conn, compare_gwas.id, replaced_variant_ids)

    def _apply_compare_rare_results(
        self, conn, compare_gwas, compare_update, lookup, existing_study_ids, ld_block_map, snp_map, gene_map
    ):
        """
        Add the run's rare result groups that contain a compared-with upload's rare half to its rare results. They
        only cover groups shared with this upload, so rather than replacing whole LD blocks, only the groups at the
        same (LD block, variant) are replaced.
        """
        db = self.gwas_upload_db
        rare_results = self._build_upload_rare_results(
            compare_gwas.id,
            compare_update.rare_results,
            lookup,
            existing_study_ids,
            ld_block_map,
            snp_map,
            gene_map,
        )
        db.delete_rare_results_at_variants(
            conn, compare_gwas.id, list(dict.fromkeys((rare.ld_block_id, rare.variant_id) for rare in rare_results))
        )

        # The incoming group ids are numbered from 1, so shift them past the groups the upload keeps
        group_id_offset = db.get_max_rare_result_group_id(conn, compare_gwas.id)
        for rare in rare_results:
            rare.rare_result_group_id += group_id_offset
        db.populate_rare_results(rare_results, conn=conn)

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
