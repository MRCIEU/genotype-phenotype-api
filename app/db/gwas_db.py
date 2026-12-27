from contextlib import contextmanager, suppress
from typing import Any, List, Optional
import duckdb
from loguru import logger
from tenacity import retry, stop_after_delay, wait_random_exponential
import json
import threading
from app.config import get_settings
from app.models.schemas import (
    GwasStatus,
    ProcessGwasRequest,
    UploadAssociation,
    UploadColocGroup,
    UploadColocPair,
    UploadRareResult,
    UploadStudyExtraction,
)
from app.db.utils import log_performance

settings = get_settings()

# ATTACH IF NOT EXISTS isn't atomic across threads: two concurrent requests can both see studies_db as
# not attached and both try to attach it, failing with 'database with name "studies_db" already exists'.
_attach_lock = threading.Lock()

INSERT_CHUNK_SIZE = 1000

# Same definition as the pipeline's gwas_upload_db$rare_results. A gwas_upload.db created before rare results
# existed doesn't have the table, so it is created when an upload first has rare results to store.
CREATE_RARE_RESULTS_TABLE = """CREATE TABLE IF NOT EXISTS rare_results (
  gwas_upload_id INTEGER,
  rare_result_group_id INTEGER,
  existing_study_id INTEGER,
  existing_study_extraction_id INTEGER,
  upload_study_extraction_id INTEGER,
  variant_id INTEGER NOT NULL,
  ld_block_id INTEGER,
  gene_id INTEGER,
  min_p DOUBLE CHECK (min_p BETWEEN 0 AND 1)
)"""


def _log_and_raise_connect_failure(retry_state):
    error = retry_state.outcome.exception()
    logger.error(f"Failed to connect to DuckDB after {retry_state.attempt_number} attempts: {error}")
    raise error


class GwasDBClient:
    # Another process (e.g. the other uvicorn worker) holding a write connection makes DuckDB refuse this one
    # until it closes, usually within milliseconds to seconds, so retry quickly with jitter.
    # Individual failed attempts only log a warning; the error (reported to Sentry) is logged once retries run out.
    @retry(
        stop=stop_after_delay(60),
        wait=wait_random_exponential(multiplier=0.1, max=2),
        retry_error_callback=_log_and_raise_connect_failure,
    )
    def connect(self, read_only: bool = False) -> duckdb.DuckDBPyConnection:
        """Connect to DuckDB with retries.

        Use read_only=True for SELECT queries so concurrent readers do not take the
        exclusive write lock. Writes must keep read_only=False (DuckDB default).

        Unlike the other DB clients, this one is not cached behind a module-level
        connection: gwas_upload.db is both read and written from this process, and DuckDB
        refuses a second connection to the same file with a different read_only setting
        while one is already open. Keeping every connection here short-lived (opened and
        closed per call, as before) avoids that conflict when reads and writes now run
        concurrently across threads.
        """
        try:
            conn = duckdb.connect(settings.GWAS_UPLOAD_DB_PATH, read_only=read_only)
            conn.execute("PRAGMA memory_limit='4GB'")
            conn.execute("SELECT 1").fetchone()
            return conn
        except Exception as e:
            logger.warning(f"Failed to connect to DuckDB, may retry: {e}")
            raise

    @contextmanager
    def transaction(self):
        """
        Yields one read-write connection inside a transaction: committed when the block exits, rolled back if it
        raises. Pass the yielded connection as `conn` to the write methods to make them part of the transaction.
        Do all reads that don't need to see the transaction's writes before opening it, because a read-write
        connection stops other threads in this process from opening read-only ones until it closes.
        """
        conn = self.connect()
        try:
            conn.begin()
            yield conn
            conn.commit()
        except Exception:
            with suppress(duckdb.Error):
                conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def _write_connection(self, conn: Optional[duckdb.DuckDBPyConnection] = None):
        """Uses the connection of the caller's transaction if given, otherwise a short-lived committed one."""
        if conn is not None:
            yield conn
            return
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _table_exists(conn, table: str) -> bool:
        return bool(
            conn.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_schema='main' AND table_name = ?", [table]
            ).fetchone()
        )

    @staticmethod
    def _insert_models(conn, table: str, fields: list[str], models: list, returning: bool = False) -> list:
        """Insert models in multi-row VALUES chunks. One statement per row is autocommitted individually and
        is far slower, which keeps the write lock on the file held (blocking other workers) for much longer."""
        fields_str = ", ".join(fields)
        row_placeholders = "(" + ", ".join(["?" for _ in fields]) + ")"
        results = []
        for start in range(0, len(models), INSERT_CHUNK_SIZE):
            chunk = models[start : start + INSERT_CHUNK_SIZE]
            values = [getattr(model, field) for model in chunk for field in fields]
            query = f"INSERT INTO {table} ({fields_str}) VALUES {', '.join([row_placeholders] * len(chunk))}"
            if returning:
                results.extend(conn.execute(query + " RETURNING *", values).fetchall())
            else:
                conn.execute(query, values)
        return results

    @log_performance
    def get_gwases(self):
        conn = self.connect(read_only=True)
        try:
            result = conn.execute("SELECT * FROM gwas_upload").fetchall()
            return result
        finally:
            conn.close()

    @log_performance
    def get_failed_gwas_guids_older_than(self, days: int) -> List[str]:
        """Guids of uploads that failed (last updated, or created if never updated) more than `days` days ago."""
        conn = self.connect(read_only=True)
        try:
            rows = conn.execute(
                """SELECT guid FROM gwas_upload
                   WHERE status = ? AND COALESCE(updated_at, created_at) < CURRENT_TIMESTAMP - to_days(?)""",
                [GwasStatus.FAILED.value, days],
            ).fetchall()
            return [row[0] for row in rows]
        finally:
            conn.close()

    @log_performance
    def get_gwas_by_guid(self, guid: str):
        conn = self.connect(read_only=True)
        try:
            result = conn.execute(
                "SELECT * FROM gwas_upload WHERE guid = ? AND status != ?", [guid, GwasStatus.DELETED.value]
            ).fetchone()
            return result
        finally:
            conn.close()

    @log_performance
    def get_coloc_groups_by_gwas_upload_id(self, gwas_upload_id: int):
        """Coloc groups for an upload result: existing studies and the upload's own (plus any
        compared uploads') in one shape, distinguished by `source` and `gwas_upload_id`.
        Returns (rows, columns) matching UploadResultColocGroup fields."""
        conn = self.connect(read_only=True)
        with _attach_lock:
            conn.execute(f"ATTACH IF NOT EXISTS '{settings.STUDIES_DB_PATH}' AS studies_db (READ_ONLY)")

        try:
            upload_cursor = conn.execute(
                """SELECT
                    coloc_groups.coloc_group_id as coloc_group_id,
                    NULL as study_id,
                    coloc_groups.upload_study_extraction_id as study_extraction_id,
                    coloc_groups.variant_id as variant_id,
                    coloc_groups.ld_block_id as ld_block_id,
                    NULL as situated_gene_id,
                    coloc_groups.h4_connectedness as h4_connectedness,
                    coloc_groups.h3_connectedness as h3_connectedness,
                    studies_db.variant_annotations.chr as chr,
                    studies_db.variant_annotations.bp as bp,
                    study_extractions.min_p as min_p,
                    NULL as cis_trans,
                    study_extractions.ld_block as ld_block,
                    studies_db.variant_annotations.display_snp as display_snp,
                    studies_db.variant_annotations.rsid as rsid,
                    NULL as gene,
                    NULL as gene_id,
                    NULL as situated_gene,
                    NULL as trait_id,
                    study_gwas.name as trait_name,
                    NULL as trait_category,
                    'Phenotype' as data_type,
                    NULL as tissue,
                    NULL as cell_type,
                    NULL as source_id,
                    NULL as source_name,
                    NULL as source_url,
                    study_extractions.unique_study_id as unique_study_id,
                    study_extractions.study as study,
                    study_extractions.file as file,
                    NULL as svg_file,
                    NULL as file_with_lbfs,
                    study_gwas.sample_size as sample_size,
                    study_gwas.variable_type as variable_type,
                    study_gwas.ancestry as ancestry,
                    NULL as heritability,
                    NULL as heritability_se,
                    'upload' as source,
                    study_extractions.gwas_upload_id as gwas_upload_id
                FROM coloc_groups
                LEFT JOIN study_extractions ON coloc_groups.upload_study_extraction_id = study_extractions.id
                LEFT JOIN gwas_upload as study_gwas ON study_extractions.gwas_upload_id = study_gwas.id
                LEFT JOIN studies_db.variant_annotations on coloc_groups.variant_id = studies_db.variant_annotations.id
                WHERE coloc_groups.gwas_upload_id = ? and coloc_groups.upload_study_extraction_id is not null""",
                [gwas_upload_id],
            )
            upload_result = upload_cursor.fetchall()
            columns = [d[0] for d in upload_cursor.description]

            existing_result = conn.execute(
                """SELECT
                    cg.coloc_group_id as coloc_group_id,
                    studies_db.study_extractions.study_id as study_id,
                    cg.existing_study_extraction_id as study_extraction_id,
                    cg.variant_id as variant_id,
                    cg.ld_block_id as ld_block_id,
                    studies_db.study_extractions.situated_gene_id as situated_gene_id,
                    cg.h4_connectedness as h4_connectedness,
                    cg.h3_connectedness as h3_connectedness,
                    studies_db.variant_annotations.chr as chr,
                    studies_db.variant_annotations.bp as bp,
                    studies_db.study_extractions.min_p as min_p,
                    studies_db.study_extractions.cis_trans as cis_trans,
                    studies_db.study_extractions.ld_block as ld_block,
                    studies_db.variant_annotations.display_snp as display_snp,
                    studies_db.variant_annotations.rsid as rsid,
                    studies_db.gene_annotations.gene as gene,
                    studies_db.gene_annotations.id as gene_id,
                    situated_gene_annotations.gene as situated_gene,
                    studies_db.traits.id as trait_id,
                    studies_db.traits.trait_name as trait_name,
                    studies_db.traits.trait_category as trait_category,
                    studies_db.studies.data_type as data_type,
                    studies_db.studies.tissue as tissue,
                    studies_db.studies.cell_type as cell_type,
                    studies_db.study_sources.id as source_id,
                    studies_db.study_sources.name as source_name,
                    studies_db.study_sources.url as source_url,
                    studies_db.study_extractions.unique_study_id as unique_study_id,
                    studies_db.study_extractions.study as study,
                    studies_db.study_extractions.file as file,
                    studies_db.study_extractions.svg_file as svg_file,
                    studies_db.study_extractions.file_with_lbfs as file_with_lbfs,
                    studies_db.studies.sample_size as sample_size,
                    studies_db.studies.variable_type as variable_type,
                    studies_db.studies.ancestry as ancestry,
                    studies_db.studies.heritability as heritability,
                    studies_db.studies.heritability_se as heritability_se,
                    'existing' as source,
                    NULL as gwas_upload_id
                FROM coloc_groups as cg
                LEFT JOIN studies_db.study_extractions ON cg.existing_study_extraction_id = studies_db.study_extractions.id
                LEFT JOIN studies_db.studies ON studies_db.study_extractions.study_id = studies_db.studies.id
                LEFT JOIN studies_db.variant_annotations on cg.variant_id = studies_db.variant_annotations.id
                LEFT JOIN studies_db.gene_annotations on studies_db.studies.gene_id = studies_db.gene_annotations.id
                LEFT JOIN studies_db.gene_annotations as situated_gene_annotations on studies_db.study_extractions.situated_gene_id = situated_gene_annotations.id
                LEFT JOIN studies_db.traits ON studies_db.studies.trait_id = studies_db.traits.id
                LEFT JOIN studies_db.study_sources ON studies_db.studies.source_id = studies_db.study_sources.id
                WHERE cg.gwas_upload_id = ? and cg.existing_study_extraction_id is not null""",
                [gwas_upload_id],
            ).fetchall()
        finally:
            conn.close()
        return upload_result + existing_result, columns

    @log_performance
    def get_rare_results_by_gwas_upload_id(self, gwas_upload_id: int):
        """Rare results for an upload result: existing studies and uploads' rare halves in one shape, distinguished by
        `source` and `gwas_upload_id`. Returns (rows, columns) matching UploadResultRareResult fields, or ([], []) when
        gwas_upload.db has no rare_results table."""
        conn = self.connect(read_only=True)
        try:
            if not self._table_exists(conn, "rare_results"):
                return [], []
            with _attach_lock:
                conn.execute(f"ATTACH IF NOT EXISTS '{settings.STUDIES_DB_PATH}' AS studies_db (READ_ONLY)")
            cursor = conn.execute(
                """SELECT
                    rr.rare_result_group_id as rare_result_group_id,
                    rr.existing_study_id as study_id,
                    COALESCE(rr.upload_study_extraction_id, rr.existing_study_extraction_id) as study_extraction_id,
                    rr.variant_id as variant_id,
                    rr.gene_id as gene_id,
                    NULL as situated_gene_id,
                    rr.ld_block_id as ld_block_id,
                    studies_db.variant_annotations.chr as chr,
                    studies_db.variant_annotations.bp as bp,
                    rr.min_p as min_p,
                    NULL as cis_trans,
                    studies_db.variant_annotations.display_snp as display_snp,
                    studies_db.variant_annotations.rsid as rsid,
                    studies_db.gene_annotations.gene as gene,
                    NULL as situated_gene,
                    studies_db.traits.id as trait_id,
                    COALESCE(studies_db.traits.trait_name, upload_gwas.name) as trait_name,
                    studies_db.traits.trait_category as trait_category,
                    CASE WHEN rr.upload_study_extraction_id IS NOT NULL THEN 'Phenotype'
                         ELSE studies_db.studies.data_type END as data_type,
                    studies_db.studies.tissue as tissue,
                    studies_db.studies.cell_type as cell_type,
                    studies_db.ld_blocks.ld_block as ld_block,
                    studies_db.study_sources.id as source_id,
                    studies_db.study_sources.name as source_name,
                    studies_db.study_sources.url as source_url,
                    COALESCE(study_extractions.unique_study_id, existing_extractions.unique_study_id) as unique_study_id,
                    COALESCE(study_extractions.study, studies_db.studies.study_name) as study,
                    CASE WHEN rr.upload_study_extraction_id IS NOT NULL THEN 'upload' ELSE 'existing' END as source,
                    study_extractions.gwas_upload_id as gwas_upload_id
                FROM rare_results as rr
                LEFT JOIN study_extractions ON rr.upload_study_extraction_id = study_extractions.id
                LEFT JOIN gwas_upload as upload_gwas ON study_extractions.gwas_upload_id = upload_gwas.id
                LEFT JOIN studies_db.studies ON rr.existing_study_id = studies_db.studies.id
                LEFT JOIN studies_db.study_extractions as existing_extractions
                    ON rr.existing_study_extraction_id = existing_extractions.id
                LEFT JOIN studies_db.traits ON studies_db.studies.trait_id = studies_db.traits.id
                LEFT JOIN studies_db.study_sources ON studies_db.studies.source_id = studies_db.study_sources.id
                LEFT JOIN studies_db.variant_annotations ON rr.variant_id = studies_db.variant_annotations.id
                LEFT JOIN studies_db.gene_annotations ON rr.gene_id = studies_db.gene_annotations.id
                LEFT JOIN studies_db.ld_blocks ON rr.ld_block_id = studies_db.ld_blocks.id
                WHERE rr.gwas_upload_id = ?""",
                [gwas_upload_id],
            )
            rows = cursor.fetchall()
            columns = [d[0] for d in cursor.description]
            return rows, columns
        finally:
            conn.close()

    @log_performance
    def get_coloc_pairs_by_gwas_upload_id(self, gwas_upload_id: int):
        """Coloc pairs for an upload result, shaped like UploadResultColocPair: each side's id
        resolves to a study_extractions row of the matching `source`. Returns (rows, columns)."""
        conn = self.connect(read_only=True)
        try:
            cursor = conn.execute(
                """SELECT
                    COALESCE(upload_study_extraction_a_id, existing_study_extraction_a_id) as study_extraction_a_id,
                    CASE WHEN upload_study_extraction_a_id IS NOT NULL THEN 'upload' ELSE 'existing' END as source_a,
                    COALESCE(upload_study_extraction_b_id, existing_study_extraction_b_id) as study_extraction_b_id,
                    CASE WHEN upload_study_extraction_b_id IS NOT NULL THEN 'upload' ELSE 'existing' END as source_b,
                    ld_block_id, h3, h4, false_positive, false_negative, ignore
                FROM coloc_pairs WHERE gwas_upload_id = ?""",
                [gwas_upload_id],
            )
            rows = cursor.fetchall()
            columns = [d[0] for d in cursor.description]
            return rows, columns
        finally:
            conn.close()

    @log_performance
    def get_study_extractions_by_gwas_upload_id(self, gwas_upload_id: int):
        conn = self.connect(read_only=True)
        try:
            result = conn.execute(
                "SELECT * FROM study_extractions WHERE gwas_upload_id = ?", [gwas_upload_id]
            ).fetchall()
            return result
        finally:
            conn.close()

    @log_performance
    def get_study_extractions_by_ids(self, study_extraction_ids: List[int]):
        """Get study extractions from gwas_upload DB by ids (for any upload)."""
        if not study_extraction_ids:
            return []
        conn = self.connect(read_only=True)
        try:
            placeholders = ",".join(["?" for _ in study_extraction_ids])
            result = conn.execute(
                f"SELECT * FROM study_extractions WHERE id IN ({placeholders})",
                study_extraction_ids,
            ).fetchall()
            return result
        finally:
            conn.close()

    @log_performance
    def get_upload_study_extractions_for_response(self, study_extraction_ids: List[int]):
        """Upload study_extractions shaped like UploadResultStudyExtraction: `study` and
        `trait_name` come from the owning upload, `display_snp`/`rsid` from the studies DB's
        variant annotations. Returns (rows, columns)."""
        if not study_extraction_ids:
            return [], []
        conn = self.connect(read_only=True)
        with _attach_lock:
            conn.execute(f"ATTACH IF NOT EXISTS '{settings.STUDIES_DB_PATH}' AS studies_db (READ_ONLY)")
        try:
            placeholders = ",".join(["?" for _ in study_extraction_ids])
            cursor = conn.execute(
                f"""SELECT
                    study_extractions.id as id,
                    NULL as study_id,
                    study_extractions.variant_id as variant_id,
                    studies_db.variant_annotations.display_snp as display_snp,
                    studies_db.variant_annotations.rsid as rsid,
                    study_extractions.ld_block_id as ld_block_id,
                    study_extractions.unique_study_id as unique_study_id,
                    gwas_upload.guid as study,
                    study_extractions.file as file,
                    NULL as svg_file,
                    NULL as file_with_lbfs,
                    study_extractions.chr as chr,
                    study_extractions.bp as bp,
                    study_extractions.min_p as min_p,
                    NULL as cis_trans,
                    study_extractions.ld_block as ld_block,
                    NULL as credible_set,
                    NULL as gene_id,
                    NULL as situated_gene_id,
                    NULL as gene,
                    NULL as trait_id,
                    gwas_upload.name as trait_name,
                    NULL as trait_category,
                    'Phenotype' as data_type,
                    NULL as tissue,
                    NULL as cell_type,
                    'upload' as source,
                    study_extractions.gwas_upload_id as gwas_upload_id
                FROM study_extractions
                LEFT JOIN gwas_upload ON study_extractions.gwas_upload_id = gwas_upload.id
                LEFT JOIN studies_db.variant_annotations ON study_extractions.variant_id = studies_db.variant_annotations.id
                WHERE study_extractions.id IN ({placeholders})""",
                study_extraction_ids,
            )
            rows = cursor.fetchall()
            columns = [d[0] for d in cursor.description]
            return rows, columns
        finally:
            conn.close()

    @log_performance
    def get_study_extractions_by_unique_study_id(
        self, unique_study_ids: List[str], exclude_gwas_upload_id: Optional[int] = None
    ):
        """Get study extractions from gwas_upload DB (for compare_with uploads)."""
        if not unique_study_ids:
            return []
        conn = self.connect(read_only=True)
        try:
            placeholders = ",".join(["?" for _ in unique_study_ids])
            query = f"SELECT * FROM study_extractions WHERE unique_study_id IN ({placeholders})"
            params: list = list(unique_study_ids)
            if exclude_gwas_upload_id is not None:
                query += " AND gwas_upload_id != ?"
                params.append(exclude_gwas_upload_id)
            result = conn.execute(query, params).fetchall()
            return result
        finally:
            conn.close()

    @log_performance
    def get_associations_by_gwas_upload_id(self, gwas_upload_id: int):
        """Associations for an upload result, shaped like UploadResultAssociation: `source`
        distinguishes upload rows (raw `study_id`) from existing rows (raw `existing_study_id`).
        Returns (rows, columns)."""
        conn = self.connect(read_only=True)
        try:
            cursor = conn.execute(
                """SELECT
                    variant_id,
                    CASE WHEN study_id IS NOT NULL THEN 'upload' ELSE 'existing' END as source,
                    existing_study_id as study_id,
                    study_id as gwas_upload_id,
                    beta, se, p, eaf, imputed
                FROM associations WHERE gwas_upload_id = ?""",
                [gwas_upload_id],
            )
            rows = cursor.fetchall()
            columns = [d[0] for d in cursor.description]
            return rows, columns
        finally:
            conn.close()

    @log_performance
    def populate_associations(self, associations: List[UploadAssociation], conn=None):
        with self._write_connection(conn) as conn:
            assoc_fields = list(UploadAssociation.model_fields.keys())
            self._insert_models(conn, "associations", assoc_fields, associations)

    @log_performance
    def create_gwas_upload(self, gwas_request: ProcessGwasRequest):
        upload_metadata = json.dumps(gwas_request.model_dump(mode="json"))
        conn = self.connect()
        try:
            result = conn.execute(
                """INSERT INTO gwas_upload (
                guid,
                name,
                email,
                sample_size,
                ancestry,
                variable_type,
                is_published,
                doi,
                should_be_added,
                upload_metadata,
                status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
                [
                    gwas_request.guid,
                    gwas_request.name,
                    gwas_request.email,
                    gwas_request.sample_size,
                    gwas_request.ancestry,
                    gwas_request.variable_type,
                    gwas_request.is_published,
                    gwas_request.doi,
                    gwas_request.should_be_added,
                    upload_metadata,
                    gwas_request.status.value,
                ],
            ).fetchone()
            conn.commit()
            return result
        finally:
            conn.close()

    @log_performance
    def delete_gwas_upload(self, guid: str):
        with self.transaction() as conn:
            tables = conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema='main' AND table_name='associations'"
            ).fetchall()
            gwas_upload_row = conn.execute("SELECT id FROM gwas_upload WHERE guid = ?", [guid]).fetchone()
            if tables and gwas_upload_row:
                self._delete_references_from_other_uploads(conn, gwas_upload_row[0])
            self._remove_guid_from_compare_lists(conn, guid)
            if tables:
                conn.execute(
                    "DELETE FROM associations WHERE gwas_upload_id = (SELECT id FROM gwas_upload WHERE guid = ?)",
                    [guid],
                )
            conn.execute(
                "DELETE FROM coloc_groups WHERE gwas_upload_id = (SELECT id FROM gwas_upload WHERE guid = ?)", [guid]
            )
            if self._table_exists(conn, "rare_results"):
                conn.execute(
                    "DELETE FROM rare_results WHERE gwas_upload_id = (SELECT id FROM gwas_upload WHERE guid = ?)",
                    [guid],
                )
            conn.execute(
                "DELETE FROM coloc_pairs WHERE gwas_upload_id = (SELECT id FROM gwas_upload WHERE guid = ?)", [guid]
            )
            conn.execute(
                "DELETE FROM study_extractions WHERE gwas_upload_id = (SELECT id FROM gwas_upload WHERE guid = ?)",
                [guid],
            )
            # Keep the gwas_upload row as a record of the upload, but mark it as deleted
            conn.execute(
                "UPDATE gwas_upload SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE guid = ?",
                [GwasStatus.DELETED.value, guid],
            )

    @staticmethod
    def _remove_guid_from_compare_lists(conn, guid: str) -> None:
        """Remove a guid from the stored compare_with_upload_guids of every other upload."""
        rows = conn.execute(
            "SELECT id, upload_metadata FROM gwas_upload WHERE upload_metadata LIKE ?", [f"%{guid}%"]
        ).fetchall()
        for gwas_upload_id, upload_metadata in rows:
            metadata = json.loads(upload_metadata)
            compare_guids = metadata.get("compare_with_upload_guids") or []
            if guid in compare_guids:
                metadata["compare_with_upload_guids"] = [g for g in compare_guids if g != guid]
                conn.execute(
                    "UPDATE gwas_upload SET upload_metadata = ? WHERE id = ?", [json.dumps(metadata), gwas_upload_id]
                )

    @log_performance
    def delete_all_gwases(self):
        conn = self.connect()
        try:
            tables = conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema='main' AND table_name='associations'"
            ).fetchall()
            if tables:
                conn.execute("DELETE FROM associations")
            conn.execute("DELETE FROM coloc_groups")
            if self._table_exists(conn, "rare_results"):
                conn.execute("DELETE FROM rare_results")
            conn.execute("DELETE FROM coloc_pairs")
            conn.execute("DELETE FROM study_extractions")
            conn.execute("DELETE FROM gwas_upload")
            conn.commit()
        finally:
            conn.close()

    @log_performance
    def delete_uploaded_data_for_gwas_upload_id(self, gwas_upload_id: int, conn=None) -> None:
        """
        Remove child rows for a GWAS upload (associations, coloc_groups, coloc_pairs, rare_results,
        study_extractions), including rows other uploads hold that point at its study extractions
        (from compare_updates). Does not delete the gwas_upload row. Used before re-applying
        a PUT success, or to recover from a partially applied update.
        """
        with self._write_connection(conn) as conn:
            self._delete_references_from_other_uploads(conn, gwas_upload_id)
            conn.execute("DELETE FROM associations WHERE gwas_upload_id = ?", [gwas_upload_id])
            conn.execute("DELETE FROM coloc_groups WHERE gwas_upload_id = ?", [gwas_upload_id])
            conn.execute("DELETE FROM coloc_pairs WHERE gwas_upload_id = ?", [gwas_upload_id])
            if self._table_exists(conn, "rare_results"):
                conn.execute("DELETE FROM rare_results WHERE gwas_upload_id = ?", [gwas_upload_id])
            conn.execute("DELETE FROM study_extractions WHERE gwas_upload_id = ?", [gwas_upload_id])

    @staticmethod
    def _delete_references_from_other_uploads(conn, gwas_upload_id: int) -> None:
        """
        Other uploads that were compared with this one hold coloc groups, pairs, rare results and associations
        that point at this upload's study extractions. Remove them before those extractions go.
        """
        own_extraction_ids = "SELECT id FROM study_extractions WHERE gwas_upload_id = ?"
        conn.execute(
            f"DELETE FROM coloc_groups WHERE gwas_upload_id != ? AND upload_study_extraction_id IN ({own_extraction_ids})",
            [gwas_upload_id, gwas_upload_id],
        )
        if GwasDBClient._table_exists(conn, "rare_results"):
            conn.execute(
                f"DELETE FROM rare_results WHERE gwas_upload_id != ? AND upload_study_extraction_id IN ({own_extraction_ids})",
                [gwas_upload_id, gwas_upload_id],
            )
        conn.execute(
            f"""DELETE FROM coloc_pairs WHERE gwas_upload_id != ?
                AND (upload_study_extraction_a_id IN ({own_extraction_ids})
                     OR upload_study_extraction_b_id IN ({own_extraction_ids}))""",
            [gwas_upload_id, gwas_upload_id, gwas_upload_id],
        )
        conn.execute(
            "DELETE FROM associations WHERE gwas_upload_id != ? AND study_id = ?", [gwas_upload_id, gwas_upload_id]
        )

    def delete_coloc_in_ld_blocks(self, conn, gwas_upload_id: int, ld_block_ids: List[int]) -> List[int]:
        """Delete an upload's coloc groups and pairs in the given LD blocks. Returns the variant ids of the deleted groups."""
        if not ld_block_ids:
            return []
        deleted_groups = conn.execute(
            "DELETE FROM coloc_groups WHERE gwas_upload_id = ? AND ld_block_id IN (SELECT * FROM UNNEST(?)) RETURNING variant_id",
            [gwas_upload_id, ld_block_ids],
        ).fetchall()
        conn.execute(
            "DELETE FROM coloc_pairs WHERE gwas_upload_id = ? AND ld_block_id IN (SELECT * FROM UNNEST(?))",
            [gwas_upload_id, ld_block_ids],
        )
        return list({row[0] for row in deleted_groups if row[0] is not None})

    def get_max_coloc_group_id(self, conn, gwas_upload_id: int) -> int:
        return conn.execute(
            "SELECT COALESCE(MAX(coloc_group_id), 0) FROM coloc_groups WHERE gwas_upload_id = ?", [gwas_upload_id]
        ).fetchone()[0]

    def delete_rare_results_at_variants(self, conn, gwas_upload_id: int, ld_block_variant_ids: List[tuple]) -> None:
        """Delete an upload's rare results in the groups at the given (ld_block_id, variant_id) pairs."""
        for ld_block_id, variant_id in ld_block_variant_ids:
            conn.execute(
                """DELETE FROM rare_results WHERE gwas_upload_id = ?
                   AND ld_block_id IS NOT DISTINCT FROM ? AND variant_id = ?""",
                [gwas_upload_id, ld_block_id, variant_id],
            )

    def get_max_rare_result_group_id(self, conn, gwas_upload_id: int) -> int:
        return conn.execute(
            "SELECT COALESCE(MAX(rare_result_group_id), 0) FROM rare_results WHERE gwas_upload_id = ?", [gwas_upload_id]
        ).fetchone()[0]

    def replace_associations(self, conn, gwas_upload_id: int, associations: List[UploadAssociation]) -> None:
        """
        Insert associations, replacing any the upload already has for the same
        (variant, study / existing study). Where the incoming rows repeat a key, the last one wins.
        """
        by_key = {(a.variant_id, a.study_id, a.existing_study_id): a for a in associations}
        if not by_key:
            return
        assoc_fields = list(UploadAssociation.model_fields.keys())
        conn.execute("CREATE TEMP TABLE incoming_associations AS SELECT * FROM associations LIMIT 0")
        try:
            self._insert_models(conn, "incoming_associations", assoc_fields, list(by_key.values()))
            conn.execute(
                """DELETE FROM associations WHERE gwas_upload_id = ? AND EXISTS (
                    SELECT 1 FROM incoming_associations incoming
                    WHERE incoming.variant_id = associations.variant_id
                    AND incoming.study_id IS NOT DISTINCT FROM associations.study_id
                    AND incoming.existing_study_id IS NOT DISTINCT FROM associations.existing_study_id)""",
                [gwas_upload_id],
            )
            conn.execute(
                f"INSERT INTO associations ({', '.join(assoc_fields)}) SELECT {', '.join(assoc_fields)} FROM incoming_associations"
            )
        finally:
            conn.execute("DROP TABLE incoming_associations")

    def delete_associations_without_coloc_group(self, conn, gwas_upload_id: int, variant_ids: List[int]) -> None:
        """Of the given variants, delete an upload's associations for those that are no longer in any of its coloc groups."""
        if not variant_ids:
            return
        conn.execute(
            """DELETE FROM associations WHERE gwas_upload_id = ? AND variant_id IN (SELECT * FROM UNNEST(?))
               AND variant_id NOT IN (
                   SELECT variant_id FROM coloc_groups WHERE gwas_upload_id = ? AND variant_id IS NOT NULL)""",
            [gwas_upload_id, variant_ids, gwas_upload_id],
        )

    @log_performance
    def populate_study_extractions(self, study_extractions: List[UploadStudyExtraction], conn=None):
        with self._write_connection(conn) as conn:
            study_fields = list(UploadStudyExtraction.model_fields.keys())
            study_fields.remove("id")
            return self._insert_models(conn, "study_extractions", study_fields, study_extractions, returning=True)

    @log_performance
    def populate_coloc_groups(self, colocs: List[UploadColocGroup], conn=None):
        with self._write_connection(conn) as conn:
            coloc_fields = list(UploadColocGroup.model_fields.keys())
            self._insert_models(conn, "coloc_groups", coloc_fields, colocs)

    def create_rare_results_table(self, conn) -> None:
        conn.execute(CREATE_RARE_RESULTS_TABLE)

    @log_performance
    def populate_rare_results(self, rare_results: List[UploadRareResult], conn=None):
        with self._write_connection(conn) as conn:
            rare_result_fields = list(UploadRareResult.model_fields.keys())
            self._insert_models(conn, "rare_results", rare_result_fields, rare_results)

    @log_performance
    def populate_coloc_pairs(self, coloc_pairs: List[UploadColocPair], conn=None):
        with self._write_connection(conn) as conn:
            coloc_pair_fields = list(UploadColocPair.model_fields.keys())
            self._insert_models(conn, "coloc_pairs", coloc_pair_fields, coloc_pairs)

    @log_performance
    def update_gwas_status(
        self,
        guid: str,
        status: GwasStatus,
        failure_reason: Optional[str] = None,
        message: Optional[str] = None,
        conn=None,
    ):
        with self._write_connection(conn) as conn:
            conn.execute(
                "UPDATE gwas_upload SET status = ?, failure_reason = ?, message = ?, updated_at = CURRENT_TIMESTAMP WHERE guid = ?",
                [status.value, failure_reason, message, guid],
            )

            result = conn.execute(
                "SELECT id, guid, email, name, sample_size, ancestry, variable_type, is_published, doi, should_be_added, upload_metadata, status, failure_reason, created_at, updated_at, message FROM gwas_upload WHERE guid = ?",
                [guid],
            )
            return result.fetchone()

    def get_upload_status_counts(self) -> dict[str, Any]:
        conn = self.connect(read_only=True)
        try:
            completed = GwasStatus.COMPLETED.value
            failed = GwasStatus.FAILED.value
            processing = GwasStatus.PROCESSING.value
            caught_error_pattern = "%Caught error%"
            row = conn.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE status = ?) AS completed_uploads,
                    COUNT(*) FILTER (
                        WHERE status = ?
                        AND (failure_reason IS NULL OR failure_reason NOT LIKE ?)
                    ) AS failed_uploads,
                    COUNT(*) FILTER (
                        WHERE status = ?
                        AND failure_reason LIKE ?
                    ) AS failed_caught_error_uploads,
                    COUNT(*) FILTER (WHERE status = ?) AS processing_uploads,
                    MAX(date_diff('second', created_at, CURRENT_TIMESTAMP)) FILTER (
                        WHERE status = ? AND updated_at IS NULL AND created_at IS NOT NULL
                    ) AS oldest_unprocessed_age_seconds,
                    MAX(updated_at) FILTER (WHERE status = ?) AS last_completed_upload_at
                FROM gwas_upload
                """,
                [
                    completed,
                    failed,
                    caught_error_pattern,
                    failed,
                    caught_error_pattern,
                    processing,
                    processing,
                    completed,
                ],
            ).fetchone()

            oldest = conn.execute(
                """
                SELECT guid, created_at
                FROM gwas_upload
                WHERE status = ? AND updated_at IS NULL AND created_at IS NOT NULL
                ORDER BY created_at ASC
                LIMIT 1
                """,
                [processing],
            ).fetchone()

            processing_rows = conn.execute(
                """
                SELECT guid, created_at
                FROM gwas_upload
                WHERE status = ?
                ORDER BY created_at ASC
                """,
                [processing],
            ).fetchall()

            return {
                "completed_uploads": row[0],
                "failed_uploads": row[1],
                "failed_caught_error_uploads": row[2],
                "processing_uploads": row[3],
                "oldest_unprocessed_age_seconds": row[4],
                "oldest_unprocessed_guid": oldest[0] if oldest else None,
                "oldest_unprocessed_created_at": oldest[1].isoformat() if oldest and oldest[1] else None,
                "last_completed_upload_at": row[5].isoformat() if row[5] else None,
                "processing_guids": [r[0] for r in processing_rows],
            }
        finally:
            conn.close()
