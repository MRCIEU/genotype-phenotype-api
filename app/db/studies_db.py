from app.config import get_settings
from functools import lru_cache
from typing import List
import duckdb

from app.models.schemas import CisTrans, StudyDataType, VariantType
from app.db.utils import log_performance
from app.logging_config import get_logger

settings = get_settings()
logger = get_logger(__name__)


def pleiotropy_columns(table: str) -> str:
    # The unsuffixed scores predate the cis / cis_trans and gws / all split, and are kept for API compatibility
    return f"""
        {table}.distinct_trait_categories_cis_trans_all AS distinct_trait_categories,
        {table}.distinct_protein_coding_genes_cis_trans_all AS distinct_protein_coding_genes,
        {table}.distinct_trait_categories_cis_gws, {table}.distinct_trait_categories_cis_all,
        {table}.distinct_trait_categories_cis_trans_gws, {table}.distinct_trait_categories_cis_trans_all,
        {table}.distinct_protein_coding_genes_cis_gws, {table}.distinct_protein_coding_genes_cis_all,
        {table}.distinct_protein_coding_genes_cis_trans_gws, {table}.distinct_protein_coding_genes_cis_trans_all
    """


@lru_cache()
def get_gpm_db_connection():
    connection = duckdb.connect(settings.STUDIES_DB_PATH, read_only=True)
    connection.execute("PRAGMA memory_limit='4GB'")
    return connection


@lru_cache()
def get_map_version() -> str | None:
    """The map version (run_pipeline.sh -v) of the studies db, or None for dbs built before it was recorded"""
    try:
        row = get_gpm_db_connection().cursor().execute("SELECT map_version FROM gpmap_version LIMIT 1").fetchone()
    except duckdb.CatalogException:
        return None
    return row[0] if row else None


class StudiesDBClient:
    def __init__(self):
        self.studies_conn = get_gpm_db_connection().cursor()
        self.common_data_types = [
            f"'{StudyDataType.phenotype.name}'",
            f"'{StudyDataType.cell_trait.name}'",
            f"'{StudyDataType.plasma_protein.name}'",
        ]

    @log_performance
    def get_traits(self, trait_ids: List[int] = None):
        query = f"""
            SELECT traits.*, studies.variant_type, studies.sample_size, studies.variable_type, studies.ancestry, studies.heritability, studies.heritability_se
            FROM traits
            JOIN studies ON traits.id = studies.trait_id
            WHERE traits.data_type IN ({",".join(self.common_data_types)})
        """
        params = []
        if trait_ids:
            query += " AND traits.id IN (SELECT * FROM UNNEST(?))"
            params.append(trait_ids)

        return self.studies_conn.execute(query, params).fetchall()

    @log_performance
    def get_traits_by_ids(self, trait_ids: List[int | str]):
        if not trait_ids:
            return []

        # Split into numeric IDs and string names
        ids = []
        names = []
        for tid in trait_ids:
            if isinstance(tid, int) or (isinstance(tid, str) and tid.isdigit()):
                ids.append(int(tid))
            else:
                names.append(tid)

        conditions = []
        params = []

        if ids:
            conditions.append("id IN (SELECT * FROM UNNEST(?))")
            params.append(ids)

        if names:
            conditions.append("pipeline_id IN (SELECT * FROM UNNEST(?))")
            params.append(names)

        if not conditions:
            return []

        query = f"SELECT * FROM traits WHERE {' OR '.join(conditions)}"
        return self.studies_conn.execute(query, params).fetchall()

    @log_performance
    def get_trait(self, trait_id: str | int):
        if isinstance(trait_id, str) and not trait_id.isdigit():
            query = "SELECT * FROM traits WHERE pipeline_id = ?"
        else:
            query = "SELECT * FROM traits WHERE id = ?"
        return self.studies_conn.execute(query, [trait_id]).fetchone()

    @log_performance
    def get_trait_duplicates(self):
        query = """
            SELECT trait_duplicates.trait_id, traits.trait_name, trait_duplicates.duplicate_group,
                trait_duplicates.is_representative, trait_duplicates.match_rules, trait_duplicates.proxy_group_id,
                trait_proxy_groups.name, trait_duplicates.proxy_rules
            FROM trait_duplicates
            LEFT JOIN traits ON traits.id = trait_duplicates.trait_id
            LEFT JOIN trait_proxy_groups ON trait_proxy_groups.id = trait_duplicates.proxy_group_id
            ORDER BY trait_duplicates.duplicate_group, trait_duplicates.is_representative DESC, trait_duplicates.trait_id
        """
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_study_sources(self):
        query = "SELECT * FROM study_sources"
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_study_metadata(self):
        query = """
            SELECT data_type, variant_type, COUNT(*) as count
            FROM studies
            GROUP BY data_type, variant_type
            ORDER BY data_type, variant_type
        """

        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_studies(self, limit: int = None):
        query = "SELECT * FROM studies LIMIT ?"
        return self.studies_conn.execute(query, [limit]).fetchall()

    @log_performance
    def get_study(self, study_id: str):
        query = "SELECT * FROM studies WHERE id = ?"
        return self.studies_conn.execute(query, [study_id]).fetchone()

    @log_performance
    def get_study_id_by_study_name(self, study_name: str):
        """Get studies.id for an existing study by its study_name (e.g. 'ukb-b-6027')."""
        result = self.studies_conn.execute("SELECT id FROM studies WHERE study_name = ?", [study_name]).fetchone()
        return result[0] if result else None

    @log_performance
    def get_studies_by_trait_ids(self, trait_ids: List[int]):
        if not trait_ids:
            return []

        query = """SELECT studies.*, study_sources.url FROM studies
          JOIN study_sources ON studies.source_id = study_sources.id
          WHERE trait_id IN (SELECT * FROM UNNEST(?))"""
        return self.studies_conn.execute(query, [trait_ids]).fetchall()

    @log_performance
    def get_rare_results_for_study_ids(self, study_ids: List[int]):
        if not study_ids:
            return []
        return self._fetch_rare_results("study_id IN (SELECT * FROM UNNEST(?))", [study_ids])

    @log_performance
    def get_all_colocs_for_study_ids(self, study_ids: List[int]):
        if not study_ids:
            return []
        return self._fetch_colocs("study_id IN (SELECT * FROM UNNEST(?))", [study_ids])

    @log_performance
    def get_studies_by_id(self, study_ids: List[int]):
        if not study_ids:
            return []

        placeholders = ",".join(["(?, ?)" for _ in study_ids])
        query = f"""
            WITH input_studies AS (
                SELECT * FROM (VALUES {placeholders}) as t(row_num, id)
            )
            SELECT studies.*
            FROM input_studies
            LEFT JOIN studies ON COALESCE(input_studies.id, -1) = COALESCE(studies.id, -1)
            ORDER BY input_studies.row_num
        """

        params = []
        for i, study_id in enumerate(study_ids):
            params.extend([i, study_id])

        return self.studies_conn.execute(query, params).fetchall()

    def _fetch_colocs(self, condition: str, params: List = None):
        query = f"""
            SELECT * FROM coloc_groups_wide
            WHERE coloc_group_id IN (
                SELECT DISTINCT coloc_group_id
                FROM coloc_groups_wide
                WHERE {condition}
            );
        """
        if params:
            return self.studies_conn.execute(query, params).fetchall()
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_num_coloc_groups_per_trait(self):
        query = """
            SELECT traits.id, COUNT(DISTINCT coloc_group_id) as num_coloc_groups
                FROM coloc_groups
                JOIN studies ON coloc_groups.study_id = studies.id
                JOIN traits ON studies.trait_id = traits.id
                GROUP BY traits.id
        """
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_num_coloc_studies_per_trait(self):
        query = """
            SELECT 
                traits.id,
                COUNT(DISTINCT other_studies.id) as num_coloc_studies
            FROM traits
            JOIN studies ON traits.id = studies.trait_id
            JOIN coloc_groups ON studies.id = coloc_groups.study_id
            JOIN coloc_groups other_colocs ON coloc_groups.coloc_group_id = other_colocs.coloc_group_id
            JOIN studies other_studies ON other_colocs.study_id = other_studies.id
            GROUP BY traits.id
        """
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_colocs_for_variant(self, variant_id: int):
        return self._fetch_colocs("variant_id = ?", [variant_id])

    @log_performance
    def get_colocs_for_variants(self, variant_ids: List[int]):
        if not variant_ids:
            return []
        return self._fetch_colocs("variant_id IN (SELECT * FROM UNNEST(?))", [variant_ids])

    @log_performance
    def get_all_colocs_for_gene(self, gene_id: int, include_trans: bool = False):
        query = "gene_id = ?"
        if not include_trans:
            query += " AND cis_trans = ?"
            params = [gene_id, CisTrans.cis.value]
        else:
            params = [gene_id]
        return self._fetch_colocs(query, params)

    @log_performance
    def get_all_colocs_for_ld_block(self, ld_block_id: int):
        return self._fetch_colocs("ld_block_id = ?", [ld_block_id])

    @log_performance
    def get_all_colocs_for_study(self, study_id: str):
        return self._fetch_colocs("study_id = ?", [study_id])

    @log_performance
    def get_all_colocs_for_study_extraction_ids(self, study_extraction_ids: List[int]):
        if not study_extraction_ids:
            return []
        return self._fetch_colocs("study_extraction_id IN (SELECT * FROM UNNEST(?))", [study_extraction_ids])

    def _fetch_rare_results(self, condition: str, params: List = None):
        query = f"""
            SELECT * FROM rare_results_wide
            WHERE rare_result_group_id IN (
                SELECT DISTINCT rare_result_group_id
                FROM rare_results_wide
                WHERE {condition}
            )
        """
        if params:
            return self.studies_conn.execute(query, params).fetchall()
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_num_rare_results_per_study(self):
        query = """
            SELECT traits.id, COUNT(DISTINCT rare_result_group_id) as num_rare_results
            FROM rare_results
            JOIN studies ON rare_results.study_id = studies.id
            JOIN traits ON studies.trait_id = traits.id
            GROUP BY traits.id
        """
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_rare_results_for_gene(self, gene_id: int, include_trans: bool = False):
        query = "(gene_id = ? OR situated_gene_id = ?)"
        params = [gene_id, gene_id]

        if not include_trans:
            query += " AND (cis_trans = ? OR cis_trans IS NULL)"
            params.append(CisTrans.cis.value)

        return self._fetch_rare_results(query, params)

    @log_performance
    def get_rare_results_for_study_extraction_ids(self, study_extraction_ids: List[int]):
        if not study_extraction_ids:
            return []

        return self._fetch_rare_results("study_extraction_id IN (SELECT * FROM UNNEST(?))", [study_extraction_ids])

    @log_performance
    def get_rare_results_for_variants(self, variant_ids: List[int]):
        if not variant_ids:
            return []
        return self._fetch_rare_results("variant_id IN (SELECT * FROM UNNEST(?))", [variant_ids])

    @log_performance
    def get_rare_results_for_study_id(self, study_id: int):
        if not study_id:
            return []

        return self._fetch_rare_results("study_id = ?", [study_id])

    @log_performance
    def get_rare_results_for_ld_block(self, ld_block_id: int):
        return self._fetch_rare_results("ld_block_id = ?", [ld_block_id])

    @log_performance
    def get_trait_names_for_search(self):
        common_variant_type = VariantType.common.value
        return self.studies_conn.execute(
            f"""
            SELECT
                traits.id,
                traits.trait_name,
                COALESCE(
                    MAX(CASE WHEN studies.variant_type = ? THEN studies.sample_size END),
                    MAX(studies.sample_size)
                ) AS sample_size,
                COALESCE(
                    MAX(CASE WHEN studies.variant_type = ? THEN studies.ancestry END),
                    MAX(studies.ancestry)
                ) AS ancestry
            FROM traits
            JOIN studies ON traits.id = studies.trait_id
            WHERE traits.data_type IN ({",".join(self.common_data_types)})
            GROUP BY traits.id, traits.trait_name
        """,
            [common_variant_type, common_variant_type],
        ).fetchall()

    @log_performance
    def get_gene(self, symbol: str = None, id: int = None):
        query = f"""SELECT gene_annotations.*,
            {pleiotropy_columns("gene_pleiotropy")}
            FROM gene_annotations
            LEFT JOIN gene_pleiotropy ON gene_annotations.id = gene_pleiotropy.gene_id"""
        if symbol:
            query += " WHERE gene_annotations.gene = ?"
            data = [symbol]
        elif id:
            query += " WHERE gene_annotations.id = ?"
            data = [id]
        else:
            raise ValueError("Either gene or id must be provided")

        return self.studies_conn.execute(query, data).fetchone()

    @log_performance
    def get_variant(self, variant_id: int):
        query = f"""SELECT
            variant_annotations.*,
            {pleiotropy_columns("variant_pleiotropy")}
            FROM variant_annotations
            LEFT JOIN variant_pleiotropy ON variant_annotations.id = variant_pleiotropy.variant_id
            WHERE variant_annotations.id = ?
        """
        return self.studies_conn.execute(query, [variant_id]).fetchone()

    @log_performance
    def get_genes(self):
        query = f"""SELECT
            gene_annotations.*, {pleiotropy_columns("gene_pleiotropy")}
            FROM gene_annotations
            LEFT JOIN gene_pleiotropy ON gene_annotations.id = gene_pleiotropy.gene_id"""
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_gene_ids_by_symbols(self, symbols: List[str]):
        """Returns (gene, id) rows for the gene_annotations matching the given symbols."""
        if not symbols:
            return []

        query = "SELECT gene, id FROM gene_annotations WHERE gene IN (SELECT * FROM UNNEST(?))"
        return self.studies_conn.execute(query, [symbols]).fetchall()

    @log_performance
    def get_genes_by_gene_ids(self, gene_ids: List[int]):
        if not gene_ids:
            return []

        query = "SELECT * FROM gene_annotations WHERE id IN (SELECT * FROM UNNEST(?))"
        return self.studies_conn.execute(query, [gene_ids]).fetchall()

    @log_performance
    def get_genes_by_ids(self, gene_ids: List[str | int]):
        """Fetch genes by ID or symbol. Returns full gene with pleiotropy joined."""
        if not gene_ids:
            return []

        ids = []
        symbols = []
        for gid in gene_ids:
            if isinstance(gid, int) or (isinstance(gid, str) and gid.isdigit()):
                ids.append(int(gid))
            else:
                symbols.append(str(gid))

        conditions = []
        params = []
        if ids:
            conditions.append("gene_annotations.id IN (SELECT * FROM UNNEST(?))")
            params.append(ids)
        if symbols:
            conditions.append("gene_annotations.gene IN (SELECT * FROM UNNEST(?))")
            params.append(symbols)
        if not conditions:
            return []

        query = f"""
            SELECT gene_annotations.*,
                {pleiotropy_columns("gene_pleiotropy")}
            FROM gene_annotations
            LEFT JOIN gene_pleiotropy ON gene_annotations.id = gene_pleiotropy.gene_id
            WHERE {" OR ".join(conditions)}
        """
        return self.studies_conn.execute(query, params).fetchall()

    @log_performance
    def get_all_colocs_for_genes(self, gene_ids: List[int], include_trans: bool = False):
        if not gene_ids:
            return []
        query = "gene_id IN (SELECT * FROM UNNEST(?))"
        params = [gene_ids]
        if not include_trans:
            query += " AND cis_trans = ?"
            params.append(CisTrans.cis.value)
        return self._fetch_colocs(query, params)

    @log_performance
    def get_rare_results_for_genes(self, gene_ids: List[int], include_trans: bool = False):
        if not gene_ids:
            return []
        query = "(gene_id IN (SELECT * FROM UNNEST(?)) OR situated_gene_id IN (SELECT * FROM UNNEST(?)))"
        params = [gene_ids, gene_ids]
        if not include_trans:
            query += " AND (cis_trans = ? OR cis_trans IS NULL)"
            params.append(CisTrans.cis.value)
        return self._fetch_rare_results(query, params)

    @log_performance
    def get_study_extractions_for_genes(self, gene_ids: List[int], include_trans: bool = False):
        if not gene_ids:
            return []
        query = "(gene_id IN (SELECT * FROM UNNEST(?)) OR situated_gene_id IN (SELECT * FROM UNNEST(?)))"
        params = [gene_ids, gene_ids]
        if not include_trans:
            query += " AND cis_trans = ?"
            params.append(CisTrans.cis.value)
        return self._fetch_study_extractions(query, params)

    @log_performance
    def get_study_extractions_in_gene_regions(self, regions: List[tuple]):
        """regions: list of (chr, start, stop) tuples"""
        if not regions:
            return []
        conditions = []
        params = []
        for chr_val, start, stop in regions:
            conditions.append("(chr = ? AND bp BETWEEN ? AND ?)")
            params.extend([chr_val, start, stop])
        query = "(" + " OR ".join(conditions) + ") AND cis_trans = ?"
        params.append(CisTrans.cis.value)
        return self._fetch_study_extractions(query, params)

    @log_performance
    def get_variants(
        self,
        variant_ids: List[int] = None,
        variant_prefixes: List[str] = None,
        rsids: List[str] = None,
        grange: str = None,
        variant_strings: List[str] = None,
    ):
        """Fetch variants by one or more criteria. Supports OR across variant_ids, rsids, variant_prefixes, variant_strings."""
        if not variant_ids and not variant_prefixes and not rsids and not grange and not variant_strings:
            return []

        query = f"""SELECT variant_annotations.*, {pleiotropy_columns("variant_pleiotropy")}
            FROM variant_annotations
            LEFT JOIN variant_pleiotropy ON variant_annotations.id = variant_pleiotropy.variant_id
            WHERE """
        params = []
        conditions = []

        if variant_ids:
            conditions.append("id IN (SELECT * FROM UNNEST(?))")
            params.append(variant_ids)
        if rsids:
            conditions.append("rsid IN (SELECT * FROM UNNEST(?))")
            params.append(rsids)
        if grange:
            chromosome, position = grange.split(":")
            start_bp, end_bp = position.split("-")
            start_bp, end_bp = int(start_bp), int(end_bp)
            conditions.append("(chr = ? AND bp BETWEEN ? AND ?)")
            params.extend([chromosome, start_bp, end_bp])
        if variant_prefixes:
            conditions.append("SPLIT_PART(snp, '_', 1) IN (SELECT * FROM UNNEST(?))")
            params.append(variant_prefixes)
        if variant_strings:
            conditions.append("snp IN (SELECT * FROM UNNEST(?))")
            params.append(variant_strings)

        query += "(" + ") OR (".join(conditions) + ")"
        return self.studies_conn.execute(query, params).fetchall()

    @log_performance
    def get_tissues(self):
        return self.studies_conn.execute("SELECT DISTINCT tissue FROM studies WHERE tissue IS NOT NULL").fetchall()

    @log_performance
    def get_variants_by_snp_strings(self, variants: List[str]):
        if not variants:
            return []

        placeholders = ",".join(["(?, ?)" for _ in variants])
        query = f"""
            WITH input_variants AS (
                SELECT * FROM (VALUES {placeholders}) as t(row_num, variant)
            )
            SELECT variant_annotations.* 
            FROM input_variants 
            LEFT JOIN variant_annotations ON input_variants.variant = variant_annotations.snp 
            ORDER BY input_variants.row_num
        """

        params = []
        for i, variant in enumerate(variants):
            params.extend([i, variant])

        return self.studies_conn.execute(query, params).fetchall()

    @log_performance
    def get_variant_ids_by_snps(self, snps: List[str]):
        if not snps:
            return []

        query = "SELECT id FROM variant_annotations WHERE snp IN (SELECT * FROM UNNEST(?))"
        return self.studies_conn.execute(query, [snps]).fetchall()

    @log_performance
    def get_coloc_metadata(self):
        query = """
            SELECT MAX(coloc_group_id) as count FROM coloc_groups 
        """
        coloc_groups = self.studies_conn.execute(query).fetchone()

        query = """
            SELECT COUNT(DISTINCT variant_id) as count
            FROM coloc_groups
        """
        unique_snps = self.studies_conn.execute(query).fetchone()
        return coloc_groups[0], unique_snps[0]

    @log_performance
    def get_gene_names(self):
        """Return gene symbols, ensembl ids and gene aliases. Falls back gracefully when the
        gene_aliases column is absent (e.g. older or small test databases)."""
        if self._table_has_column("gene_annotations", "gene_aliases"):
            return self.studies_conn.execute("SELECT gene, ensembl_id, gene_aliases FROM gene_annotations").fetchall()
        return self.studies_conn.execute(
            "SELECT gene, ensembl_id, NULL AS gene_aliases FROM gene_annotations"
        ).fetchall()

    def _table_has_column(self, table: str, column: str) -> bool:
        result = self.studies_conn.execute(
            "SELECT COUNT(*) FROM information_schema.columns WHERE table_name = ? AND column_name = ?",
            [table, column],
        ).fetchone()
        return bool(result and result[0] > 0)

    @log_performance
    def get_num_study_extractions_per_study(self):
        query = f"""
            SELECT traits.id, COUNT(DISTINCT study_extractions.id) as num_extractions
            FROM study_extractions 
            JOIN studies ON study_extractions.study_id = studies.id
            JOIN traits ON studies.trait_id = traits.id
            WHERE studies.data_type IN ({",".join(self.common_data_types)})
            GROUP BY traits.id
        """
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_study_extractions_for_studies(self, study_ids: List[int]):
        if not study_ids:
            return []
        return self._fetch_study_extractions("study_id IN (SELECT * FROM UNNEST(?))", [study_ids])

    @log_performance
    def get_study_extractions_for_variant(self, variant_id: int):
        if not variant_id:
            return []

        return self._fetch_study_extractions("variant_id = ?", [variant_id])

    @log_performance
    def get_study_extractions_for_variants(self, variant_ids: List[int]):
        if not variant_ids:
            return []
        return self._fetch_study_extractions("variant_id IN (SELECT * FROM UNNEST(?))", [variant_ids])

    @log_performance
    def get_study_extractions_by_id(self, ids: List[int]):
        if not ids:
            return []
        return self._fetch_study_extractions("id IN (SELECT * FROM UNNEST(?))", [ids])

    def _fetch_study_extractions(self, condition: str, params: List = None):
        if not params:
            raise ValueError("params must be provided for study extraction queries")
        query = f"""
            SELECT * FROM study_extractions_wide
            WHERE {condition}
        """
        return self.studies_conn.execute(query, params).fetchall()

    @log_performance
    def get_study_extractions_by_unique_study_id(self, unique_study_ids: List[str]):
        if not unique_study_ids:
            return []

        placeholders = ",".join(["(?, ?)" for _ in unique_study_ids])
        query = f"""
            WITH input_studies AS (
                SELECT * FROM (VALUES {placeholders}) as t(row_num, unique_study_id)
            )
            SELECT study_extractions.*
            FROM input_studies 
            LEFT JOIN study_extractions ON input_studies.unique_study_id = study_extractions.unique_study_id
            ORDER BY input_studies.row_num
        """

        params = []
        for i, study_id in enumerate(unique_study_ids):
            params.extend([i, study_id])

        return self.studies_conn.execute(query, params).fetchall()

    @log_performance
    def get_num_coloc_groups_per_gene(self):
        query = """
            SELECT gene_annotations.gene, COUNT(DISTINCT coloc_group_id) as num_coloc_groups
            FROM coloc_groups
            JOIN study_extractions ON coloc_groups.study_extraction_id = study_extractions.id
            JOIN gene_annotations ON study_extractions.gene_id = gene_annotations.id
            GROUP BY gene_annotations.gene
        """
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_num_coloc_studies_per_gene(self):
        query = """
            SELECT gene_annotations.gene, COUNT(DISTINCT coloc_groups.study_id) as num_coloc_studies
            FROM coloc_groups
            JOIN study_extractions ON coloc_groups.study_extraction_id = study_extractions.id
            JOIN gene_annotations ON study_extractions.gene_id = gene_annotations.id
            GROUP BY gene_annotations.gene
        """
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_num_study_extractions_per_gene(self):
        query = """
            SELECT gene_annotations.gene, COUNT(DISTINCT study_extractions.id) as num_extractions
            FROM study_extractions
            JOIN gene_annotations ON study_extractions.gene_id = gene_annotations.id
            GROUP BY gene_annotations.gene
        """
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_num_rare_results_per_gene(self):
        query = f"""
            SELECT gene_annotations.gene, COUNT(DISTINCT rare_results.rare_result_group_id) as num_rare_results
            FROM rare_results
            JOIN study_extractions ON rare_results.study_extraction_id = study_extractions.id
            JOIN gene_annotations ON (rare_results.gene_id = gene_annotations.id OR rare_results.situated_gene_id = gene_annotations.id)
            WHERE study_extractions.cis_trans = '{CisTrans.cis.value}' OR study_extractions.cis_trans IS NULL
            GROUP BY gene_annotations.gene
        """
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_study_extractions_for_gene(self, gene_id: int, include_trans: bool = False):
        if not gene_id:
            return []
        query = "(gene_id = ? OR situated_gene_id = ?)"
        if not include_trans:
            query += " AND cis_trans = ?"
            params = [gene_id, gene_id, CisTrans.cis.value]
        else:
            params = [gene_id, gene_id]
        return self._fetch_study_extractions(query, params)

    @log_performance
    def get_study_extractions_in_gene_region(self, chromosome: str, bp_start: int, bp_end: int):
        cis_trans = CisTrans.cis.value
        return self._fetch_study_extractions(
            """
            chr = ? AND bp BETWEEN ? AND ? AND cis_trans = ?
            """,
            [chromosome, bp_start, bp_end, cis_trans],
        )

    @log_performance
    def get_study_extractions_in_ld_block(self, ld_block_id: int):
        return self._fetch_study_extractions("ld_block_id = ?", [ld_block_id])

    @log_performance
    def get_ld_block(self, ld_block_id: int):
        query = "SELECT * FROM ld_blocks WHERE id = ?"
        return self.studies_conn.execute(query, [ld_block_id]).fetchone()

    @log_performance
    def get_ld_blocks_by_ld_block(self, ld_blocks: List[str]):
        if not ld_blocks:
            return []

        placeholders = ",".join(["(?, ?)" for _ in ld_blocks])
        query = f"""
            WITH input_blocks AS (
                SELECT * FROM (VALUES {placeholders}) as t(row_num, ld_block)
            )
            SELECT ld_blocks.* 
            FROM input_blocks 
            LEFT JOIN ld_blocks ON input_blocks.ld_block = ld_blocks.ld_block
            ORDER BY input_blocks.row_num
        """

        params = []
        for i, ld_block in enumerate(ld_blocks):
            params.extend([i, ld_block])

        return self.studies_conn.execute(query, params).fetchall()

    @log_performance
    def get_gene_pleiotropy_scores(self):
        query = f"""SELECT
            gene_pleiotropy.gene_id, gene_annotations.gene, {pleiotropy_columns("gene_pleiotropy")}
            FROM gene_pleiotropy
            JOIN gene_annotations ON gene_pleiotropy.gene_id = gene_annotations.id
        """
        return self.studies_conn.execute(query).fetchall()

    @log_performance
    def get_pathway_mappings_for_genes(self, gene_ids: List[int], source: str = None):
        if not gene_ids:
            return []
        query = "SELECT * FROM pathway_mappings WHERE gene_id IN (SELECT * FROM UNNEST(?))"
        params = [gene_ids]
        if source:
            query += " AND source = ?"
            params.append(source)
        return self.studies_conn.execute(query, params).fetchall()

    @log_performance
    def get_pathway_sizes(self, term_ids: List[str], source: str = None):
        if not term_ids:
            return []
        query = "SELECT * FROM pathway_sizes WHERE term_id IN (SELECT * FROM UNNEST(?))"
        params = [term_ids]
        if source:
            query += " AND source = ?"
            params.append(source)
        return self.studies_conn.execute(query, params).fetchall()

    @log_performance
    def get_all_pathway_sizes(self, source: str = None):
        query = "SELECT term_id, source, description, pathway_size, background_size FROM pathway_sizes"
        params = []
        if source:
            query += " WHERE source = ?"
            params.append(source)
        return self.studies_conn.execute(query, params).fetchall()

    @log_performance
    def get_pathway_genes_for_terms(self, term_ids: List[str], source: str):
        if not term_ids:
            return []
        query = """
            SELECT term_id, gene_id
            FROM pathway_mappings
            WHERE term_id IN (SELECT * FROM UNNEST(?)) AND source = ?
            ORDER BY term_id, gene_id
        """
        return self.studies_conn.execute(query, [term_ids, source]).fetchall()

    @log_performance
    def get_all_pathway_mappings(self, source: str = None):
        query = "SELECT gene_id, term_id, source FROM pathway_mappings"
        params = []
        if source:
            query += " WHERE source = ?"
            params.append(source)
        query += " ORDER BY source, term_id, gene_id"
        return self.studies_conn.execute(query, params).fetchall()

    @log_performance
    def get_variant_pleiotropy_scores(self):
        query = f"""SELECT
            variant_pleiotropy.variant_id, variant_annotations.display_snp, {pleiotropy_columns("variant_pleiotropy")}
            FROM variant_pleiotropy
            JOIN variant_annotations ON variant_pleiotropy.variant_id = variant_annotations.id
        """
        return self.studies_conn.execute(query).fetchall()
