"""
Shared data and helpers for the GWAS upload integration tests.

Each test gets its own copy of tests/test_data/gwas_upload_small.db (see the gwas_upload_db fixture in conftest.py),
which holds one completed dummy upload. Tests that only read results can use it; tests that write make uploads
of their own with the helpers below.
"""

import json
from fastapi.testclient import TestClient
from app.main import app
from app.db.gwas_db import GwasDBClient
from app.models.schemas import GwasUpload, convert_duckdb_to_pydantic_model

client = TestClient(app)

# The completed dummy upload in gwas_upload_small.db
DUMMY_GUID = "00000000-0000-4000-8000-000000000001"
DUMMY_ID = 1
DUMMY_NAME = "Dummy GWAS upload"
DUMMY_EMAIL = "dummy@example.com"

# Ids from studies_small.db
BLOCK_A = "EUR/1/21002467-22858108"
BLOCK_B = "EUR/2/11854723-13483706"
SNP_A = "1:22365104_A_C"
SNP_B = "2:11899552_C_T"
LD_BLOCK_IDS = {BLOCK_A: 15, BLOCK_B: 114}
VARIANT_ID_A = 80717
GENE = "WNT7B"
GENE_ID = 15611


def request_data(name="Example Study", email="ae@email.com"):
    """The form data of a POST /v1/gwas upload."""
    return {
        "reference_build": "GRCh38",
        "email": email,
        "name": name,
        "variable_type": "continuous",
        "is_published": "false",
        "doi": None,
        "should_be_added": "false",
        "sample_size": "23423",
        "ancestry": "EUR",
        "p_value_threshold": 1.5e-4,
        "column_names": {
            "chr": "CHR",
            "bp": "BP",
            "ea": "EA",
            "oa": "OA",
            "beta": "BETA",
            "se": "SE",
            "p": "P",
            "eaf": "EAF",
            "rsid": "RSID",
        },
    }


def post_upload(data, compare_with_upload_guids=None):
    """Uploads tests/test_data/test_upload.tsv.gz with the given form data. Returns the response."""
    data = {**data, "compare_with_upload_guids": compare_with_upload_guids}
    with open("tests/test_data/test_upload.tsv.gz", "rb") as f:
        return client.post("/v1/gwas/", data={"request": json.dumps(data)}, files={"file": f})


def upload_guid(data, compare_with_upload_guids=None):
    """Uploads a GWAS, which is left processing. Returns its guid."""
    response = post_upload(data, compare_with_upload_guids)
    assert response.status_code == 200, response.json()
    return response.json()["guid"]


def put_success(guid, payload):
    """What the worker sends when an upload succeeds. Returns the response."""
    return client.put(f"/v1/gwas/{guid}", json={"success": True, "message": "Done", **payload})


def fail_upload(guid):
    """What the worker does when an upload fails, so it no longer counts as in flight."""
    response = client.put(f"/v1/gwas/{guid}", json={"success": False, "failure_reason": "test", "message": "failed"})
    assert response.status_code == 200


def delete_upload(guid, email="ae@email.com"):
    return client.request("DELETE", f"/v1/gwas/{guid}", json={"email": email})


def get_upload(guid) -> GwasUpload:
    return convert_duckdb_to_pydantic_model(GwasUpload, GwasDBClient().get_gwas_by_guid(guid))


def extraction(guid, ld_block, snp):
    return {
        "study": guid,
        "unique_study_id": f"{guid}_{ld_block}_1",
        "snp": snp,
        "file": f"/finemapped/{ld_block.replace('/', '_')}_1.tsv.gz",
        "chr": snp.split(":")[0],
        "bp": 1000,
        "min_p": 1e-10,
        "ld_block": ld_block,
    }


def coloc_group(group_id, unique_study_id, snp, ld_block):
    return {
        "coloc_group_id": group_id,
        "unique_study_id": unique_study_id,
        "snp": snp,
        "ld_block": ld_block,
        "h4_connectedness": 0.9,
        "h3_connectedness": 0.0,
    }


def coloc_pair(unique_study_id_a, unique_study_id_b, ld_block):
    return {
        "unique_study_id_a": unique_study_id_a,
        "unique_study_id_b": unique_study_id_b,
        "h3": 0.01,
        "h4": 0.9,
        "ld_block": ld_block,
        "false_positive": False,
        "false_negative": False,
        "ignore": False,
    }


def association(study_name, snp, beta=0.1):
    return {"study_name": study_name, "snp": snp, "beta": beta, "se": 0.02, "p": 1e-10, "eaf": 0.4, "imputed": False}


def rare_extraction(guid, snp=SNP_A, ld_block=BLOCK_A):
    """The study extraction of an upload's rare half (`{guid}-rare`)."""
    chr_, bp = snp.split("_")[0].split(":")
    return {
        "study": f"{guid}-rare",
        "unique_study_id": f"{guid}-rare_{ld_block}_1",
        "snp": snp,
        "file": f"/{guid}-rare/{ld_block.replace('/', '_')}.tsv.gz",
        "chr": int(chr_),
        "bp": int(bp),
        "min_p": 1e-6,
        "ld_block": ld_block,
    }


def rare_result(group_id, unique_study_id, study, min_p=1e-6, gene=GENE, ld_block=BLOCK_A, snp=SNP_A):
    return {
        "rare_result_group_id": group_id,
        "unique_study_id": unique_study_id,
        "study": study,
        "snp": snp,
        "ld_block": ld_block,
        "min_p": min_p,
        "gene": gene,
    }


def rare_association(study_name, snp=SNP_A):
    return {"study_name": study_name, "snp": snp, "beta": 0.5, "se": 0.1, "p": 1e-6, "eaf": 0.005, "imputed": False}


def stored_rare_results(gwas_upload_id):
    """An upload's rare_results rows, with upload study extraction ids replaced by their unique_study_id:
    (rare_result_group_id, existing_study_id, existing_study_extraction_id, unique_study_id, variant_id,
    ld_block_id, gene_id, min_p)."""
    conn = GwasDBClient().connect(read_only=True)
    try:
        rows = conn.execute(
            """SELECT rr.rare_result_group_id, rr.existing_study_id, rr.existing_study_extraction_id,
                      se.unique_study_id, rr.variant_id, rr.ld_block_id, rr.gene_id, rr.min_p
               FROM rare_results rr LEFT JOIN study_extractions se ON se.id = rr.upload_study_extraction_id
               WHERE rr.gwas_upload_id = ?""",
            [gwas_upload_id],
        ).fetchall()
    finally:
        conn.close()
    return sorted(rows, key=str)


def assert_no_dangling_references():
    """Nothing stored points at a study extraction that doesn't exist, or at an upload that was deleted."""
    conn = GwasDBClient().connect(read_only=True)
    try:
        dangling = conn.execute(
            """
            SELECT 'coloc_groups' FROM coloc_groups cg WHERE upload_study_extraction_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM study_extractions se WHERE se.id = cg.upload_study_extraction_id)
            UNION ALL SELECT 'coloc_pairs a' FROM coloc_pairs cp WHERE upload_study_extraction_a_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM study_extractions se WHERE se.id = cp.upload_study_extraction_a_id)
            UNION ALL SELECT 'coloc_pairs b' FROM coloc_pairs cp WHERE upload_study_extraction_b_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM study_extractions se WHERE se.id = cp.upload_study_extraction_b_id)
            UNION ALL SELECT 'rare_results' FROM rare_results rr WHERE upload_study_extraction_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM study_extractions se WHERE se.id = rr.upload_study_extraction_id)
            UNION ALL SELECT 'associations' FROM associations
              WHERE study_id IN (SELECT id FROM gwas_upload WHERE status = 'deleted')
            """
        ).fetchall()
    finally:
        conn.close()
    assert dangling == []
