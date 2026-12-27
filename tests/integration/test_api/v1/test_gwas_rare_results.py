"""
The worker splits an upload with EAF into a common half (`{guid}`) and a rare half (`{guid}-rare`), and compares the
rare half per LD block with the GP map's rare studies and the rare halves of compared uploads. Its PUT can carry the
resulting `rare_results`, top level and in each `compare_updates` entry. A PUT without them must still work, including
on a gwas_upload.db that has no rare_results table.
"""

from os import system
import json
import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.db.gwas_db import GwasDBClient
from app.models.schemas import GwasUpload, convert_duckdb_to_pydantic_model

client = TestClient(app)

BLOCK_A = "EUR/1/21002467-22858108"
SNP_A = "1:22365104_A_C"
LD_BLOCK_ID_A = 15
VARIANT_ID_A = 80717
# A GP map study with a study extraction in block A, and a rare study without one
EXISTING_STUDY = "ebi-a-GCST90002369"
EXISTING_STUDY_ID = 927
EXISTING_UNIQUE_STUDY_ID = f"{EXISTING_STUDY}_{BLOCK_A}_1"
RARE_STUDY = "ukb-wes-az-00008986"
RARE_STUDY_ID = 54929
RARE_UNIQUE_STUDY_ID = f"{RARE_STUDY}_{BLOCK_A}_1"
GENE = "WNT7B"
GENE_ID = 15611


# Same hack as test_gwas.py for resetting the database
@pytest.fixture(scope="module", autouse=True)
def reset_database():
    yield
    system("git checkout tests/test_data/gwas_upload_small.db")


@pytest.fixture(scope="module")
def request_data():
    return {
        "reference_build": "GRCh38",
        "email": "ae@email.com",
        "name": "Rare Study",
        "variable_type": "continuous",
        "is_published": "false",
        "doi": None,
        "should_be_added": "false",
        "sample_size": "23423",
        "ancestry": "EUR",
        "p_value_threshold": 1.5e-4,
        "column_names": {"chr": "CHR", "bp": "BP", "ea": "EA", "oa": "OA", "p": "P", "eaf": "EAF"},
    }


def upload(request_data, compare_with_upload_guids=None):
    data = {**request_data, "compare_with_upload_guids": compare_with_upload_guids}
    with open("tests/test_data/test_upload.tsv.gz", "rb") as f:
        response = client.post("/v1/gwas/", data={"request": json.dumps(data)}, files={"file": f})
    assert response.status_code == 200, response.json()
    return response.json()["guid"]


def put_success(guid, payload):
    response = client.put(f"/v1/gwas/{guid}", json={"success": True, "message": "Done", **payload})
    assert response.status_code == 200, response.json()
    return response


def get_upload(guid) -> GwasUpload:
    return convert_duckdb_to_pydantic_model(GwasUpload, GwasDBClient().get_gwas_by_guid(guid))


def rare_extraction(guid):
    return {
        "study": f"{guid}-rare",
        "unique_study_id": f"{guid}-rare_{BLOCK_A}_1",
        "snp": SNP_A,
        "file": f"/{guid}-rare/{BLOCK_A.replace('/', '_')}.tsv.gz",
        "chr": 1,
        "bp": 22365104,
        "min_p": 1e-6,
        "ld_block": BLOCK_A,
    }


def rare_result(group_id, unique_study_id, study, min_p=1e-6, gene=GENE, ld_block=BLOCK_A):
    return {
        "rare_result_group_id": group_id,
        "unique_study_id": unique_study_id,
        "study": study,
        "snp": SNP_A,
        "ld_block": ld_block,
        "min_p": min_p,
        "gene": gene,
    }


def rare_association(study_name):
    return {"study_name": study_name, "snp": SNP_A, "beta": 0.5, "se": 0.1, "p": 1e-6, "eaf": 0.005, "imputed": False}


def stored_rare_results(gwas_upload_id):
    """An upload's rare_results rows, with upload study extraction ids replaced by their unique_study_id."""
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


def rare_results_table_exists():
    conn = GwasDBClient().connect(read_only=True)
    try:
        return GwasDBClient._table_exists(conn, "rare_results")
    finally:
        conn.close()


def test_put_and_get_without_rare_results_on_db_without_table(request_data):
    assert not rare_results_table_exists()
    guid = upload(request_data)

    put_success(guid, {"study_extractions": [], "coloc_groups": [], "coloc_pairs": [], "associations": []})

    assert not rare_results_table_exists()
    response = client.get(f"/v1/gwas/{guid}")
    assert response.status_code == 200
    assert response.json()["rare_results"] == []
    assert client.request("DELETE", f"/v1/gwas/{guid}", json={"email": request_data["email"]}).status_code == 200


@pytest.fixture(scope="module")
def first_guid(request_data):
    guid = upload(request_data)
    put_success(
        guid,
        {
            "study_extractions": [rare_extraction(guid)],
            "coloc_groups": [],
            "coloc_pairs": [],
            "associations": [rare_association(f"{guid}-rare"), rare_association(EXISTING_STUDY)],
            "rare_results": [
                rare_result(1, f"{guid}-rare_{BLOCK_A}_1", f"{guid}-rare"),
                rare_result(1, EXISTING_UNIQUE_STUDY_ID, EXISTING_STUDY, min_p=1e-5),
                rare_result(1, RARE_UNIQUE_STUDY_ID, RARE_STUDY, min_p=1e-4, gene="NOT_A_GENE"),
            ],
        },
    )
    return guid


def test_rare_results_are_stored_with_resolved_ids(first_guid):
    first = get_upload(first_guid)

    rows = {row[1]: row for row in stored_rare_results(first.id)}
    assert rows[None][3] == f"{first_guid}-rare_{BLOCK_A}_1"
    assert rows[None][6] == GENE_ID
    assert rows[EXISTING_STUDY_ID][2] is not None, "the GP map study has a study extraction"
    assert rows[RARE_STUDY_ID][2] is None, "the GP map rare study has no study extraction"
    assert rows[RARE_STUDY_ID][6] is None, "an unknown gene symbol is stored as NULL"
    assert {row[0] for row in rows.values()} == {1}
    assert {(row[4], row[5]) for row in rows.values()} == {(VARIANT_ID_A, LD_BLOCK_ID_A)}


def test_rare_half_associations_are_stored_under_the_upload(first_guid):
    first = get_upload(first_guid)
    response = client.get(f"/v1/gwas/{first_guid}?include_associations=true")
    associations = response.json()["associations"]
    assert any(
        a["source"] == "upload" and a["gwas_upload_id"] == first.id and a["variant_id"] == VARIANT_ID_A
        for a in associations
    )
    assert any(a["source"] == "existing" and a["study_id"] == EXISTING_STUDY_ID for a in associations)


def test_get_returns_rare_results(first_guid):
    first = get_upload(first_guid)
    response = client.get(f"/v1/gwas/{first_guid}")
    assert response.status_code == 200
    body = response.json()

    rare_results = body["rare_results"]
    assert len(rare_results) == 3
    upload_row = next(r for r in rare_results if r["source"] == "upload")
    assert upload_row["gwas_upload_id"] == first.id
    assert upload_row["trait_name"] == "Rare Study"
    assert upload_row["study"] == f"{first_guid}-rare"
    assert upload_row["display_snp"] == "1:22365104 A/C"
    assert upload_row["gene"] == GENE
    assert upload_row["ld_block"] == BLOCK_A

    existing_rows = {r["study_id"]: r for r in rare_results if r["source"] == "existing"}
    assert set(existing_rows) == {EXISTING_STUDY_ID, RARE_STUDY_ID}
    assert existing_rows[RARE_STUDY_ID]["study_extraction_id"] is None
    assert existing_rows[RARE_STUDY_ID]["trait_id"] is not None, "linked to its trait page"
    assert existing_rows[EXISTING_STUDY_ID]["unique_study_id"] == EXISTING_UNIQUE_STUDY_ID

    # The study extractions the rare results reference are returned too
    extractions = {(e["source"], e["id"]) for e in body["study_extractions"]}
    assert ("upload", upload_row["study_extraction_id"]) in extractions
    assert ("existing", existing_rows[EXISTING_STUDY_ID]["study_extraction_id"]) in extractions


def test_rare_result_group_ids_are_unique_per_upload(request_data):
    guid = upload(request_data)
    other_block = "EUR/2/11854723-13483706"
    put_success(
        guid,
        {
            "study_extractions": [rare_extraction(guid)],
            "rare_results": [
                rare_result(1, f"{guid}-rare_{BLOCK_A}_1", f"{guid}-rare"),
                rare_result(1, EXISTING_UNIQUE_STUDY_ID, EXISTING_STUDY),
                # Same group number in another LD block is another group
                rare_result(1, RARE_UNIQUE_STUDY_ID, RARE_STUDY, ld_block=other_block),
                rare_result(1, EXISTING_UNIQUE_STUDY_ID, EXISTING_STUDY, ld_block=other_block),
            ],
        },
    )

    rows = stored_rare_results(get_upload(guid).id)
    assert len(rows) == 4
    assert sorted({(row[0], row[5]) for row in rows}) == [(1, LD_BLOCK_ID_A), (2, 114)]


@pytest.mark.parametrize(
    "bad_row",
    [
        {"unique_study_id": "not-a-study_EUR/1/21002467-22858108_1", "study": "not-a-study"},
        {"snp": "1:1_A_C"},
    ],
    ids=["unknown study", "unknown SNP"],
)
def test_bad_rare_result_fails_the_put_and_rolls_back(request_data, bad_row):
    guid = upload(request_data)
    rows = [
        rare_result(1, f"{guid}-rare_{BLOCK_A}_1", f"{guid}-rare"),
        {**rare_result(1, EXISTING_UNIQUE_STUDY_ID, EXISTING_STUDY), **bad_row},
    ]

    response = client.put(
        f"/v1/gwas/{guid}",
        json={"success": True, "message": "Done", "study_extractions": [rare_extraction(guid)], "rare_results": rows},
    )

    assert response.status_code == 500
    upload_row = get_upload(guid)
    assert upload_row.status.value == "processing"
    assert len(GwasDBClient().get_study_extractions_by_gwas_upload_id(upload_row.id)) == 0


def test_compare_update_adds_shared_rare_groups(request_data, first_guid):
    first = get_upload(first_guid)
    second_guid = upload(request_data, [first_guid])
    first_unique_study_id = f"{first_guid}-rare_{BLOCK_A}_1"
    second_unique_study_id = f"{second_guid}-rare_{BLOCK_A}_1"
    shared_group = [
        rare_result(1, second_unique_study_id, f"{second_guid}-rare"),
        rare_result(1, first_unique_study_id, f"{first_guid}-rare"),
        rare_result(1, EXISTING_UNIQUE_STUDY_ID, EXISTING_STUDY, min_p=1e-5),
        rare_result(1, RARE_UNIQUE_STUDY_ID, RARE_STUDY, min_p=1e-4),
    ]
    payload = {
        "study_extractions": [rare_extraction(second_guid)],
        "associations": [rare_association(f"{second_guid}-rare")],
        "rare_results": shared_group,
        "compare_updates": [{"guid": first_guid, "ld_blocks": [BLOCK_A], "rare_results": shared_group}],
    }
    put_success(second_guid, payload)

    def members(gwas_upload_id):
        return sorted(row[3] or f"existing:{row[1]}" for row in stored_rare_results(gwas_upload_id))

    expected = sorted(
        [first_unique_study_id, second_unique_study_id, f"existing:{EXISTING_STUDY_ID}", f"existing:{RARE_STUDY_ID}"]
    )
    second = get_upload(second_guid)
    assert members(second.id) == expected
    # The first upload's group at the same variant is replaced by the shared one, not duplicated
    assert members(first.id) == expected
    first_before = stored_rare_results(first.id)
    assert {row[0] for row in first_before} == {1}

    # Repeating the PUT gives the same state
    put_success(second_guid, payload)
    assert stored_rare_results(first.id) == first_before
    assert members(second.id) == expected

    # The compared upload's GET shows the other upload in the group
    response = client.get(f"/v1/gwas/{first_guid}").json()
    assert {r["gwas_upload_id"] for r in response["rare_results"] if r["source"] == "upload"} == {first.id, second.id}

    # Deleting the second upload removes it from the first upload's rare results
    assert client.request("DELETE", f"/v1/gwas/{second_guid}", json={"email": request_data["email"]}).status_code == 200
    assert second_unique_study_id not in members(first.id)
    assert stored_rare_results(second.id) == []
