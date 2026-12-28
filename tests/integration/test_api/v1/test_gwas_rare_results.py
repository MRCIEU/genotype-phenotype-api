"""
The worker splits an upload with EAF into a common half (`{guid}`) and a rare half (`{guid}-rare`), and compares the
rare half per LD block with the GP map's rare studies and the rare halves of compared uploads. Its PUT can carry the
resulting `rare_results`, top level and in each `compare_updates` entry. A PUT without them must still work.
"""

import pytest
from app.db.gwas_db import GwasDBClient
from app.models.schemas import UploadStudyExtraction, convert_duckdb_to_pydantic_model
from tests.gwas_helpers import (
    BLOCK_A,
    BLOCK_B,
    GENE,
    GENE_ID,
    LD_BLOCK_IDS,
    VARIANT_ID_A,
    assert_no_dangling_references,
    client,
    delete_upload,
    get_upload,
    put_success,
    rare_association,
    rare_extraction,
    rare_result,
    stored_rare_results,
    upload_guid,
)
from tests.gwas_helpers import request_data as build_request_data

# A GP map study with a study extraction in block A, and a rare study without one
EXISTING_STUDY = "ebi-a-GCST90002369"
EXISTING_STUDY_ID = 927
EXISTING_UNIQUE_STUDY_ID = f"{EXISTING_STUDY}_{BLOCK_A}_1"
RARE_STUDY = "ukb-wes-az-00008986"
RARE_STUDY_ID = 54929
RARE_UNIQUE_STUDY_ID = f"{RARE_STUDY}_{BLOCK_A}_1"


@pytest.fixture
def request_data():
    return build_request_data(name="Rare Study")


def put_ok(guid, payload):
    response = put_success(guid, payload)
    assert response.status_code == 200, response.json()
    return response


def test_put_and_get_without_rare_results(request_data):
    guid = upload_guid(request_data)

    put_ok(guid, {"study_extractions": [], "coloc_groups": [], "coloc_pairs": [], "associations": []})

    response = client.get(f"/v1/gwas/{guid}")
    assert response.status_code == 200
    assert response.json()["rare_results"] == []
    assert delete_upload(guid, email=request_data["email"]).status_code == 200


@pytest.fixture
def first_guid(request_data):
    guid = upload_guid(request_data)
    put_ok(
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
    assert {(row[4], row[5]) for row in rows.values()} == {(VARIANT_ID_A, LD_BLOCK_IDS[BLOCK_A])}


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

    rare_results = response.json()["rare_results"]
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


def test_rare_result_group_ids_are_unique_per_upload(request_data):
    guid = upload_guid(request_data)
    put_ok(
        guid,
        {
            "study_extractions": [rare_extraction(guid)],
            "rare_results": [
                rare_result(1, f"{guid}-rare_{BLOCK_A}_1", f"{guid}-rare"),
                rare_result(1, EXISTING_UNIQUE_STUDY_ID, EXISTING_STUDY),
                # Same group number in another LD block is another group
                rare_result(1, RARE_UNIQUE_STUDY_ID, RARE_STUDY, ld_block=BLOCK_B),
                rare_result(1, EXISTING_UNIQUE_STUDY_ID, EXISTING_STUDY, ld_block=BLOCK_B),
            ],
        },
    )

    rows = stored_rare_results(get_upload(guid).id)
    assert len(rows) == 4
    assert sorted({(row[0], row[5]) for row in rows}) == [(1, LD_BLOCK_IDS[BLOCK_A]), (2, LD_BLOCK_IDS[BLOCK_B])]


@pytest.mark.parametrize(
    "bad_row",
    [
        {"unique_study_id": "not-a-study_EUR/1/21002467-22858108_1", "study": "not-a-study"},
        {"snp": "1:1_A_C"},
    ],
    ids=["unknown study", "unknown SNP"],
)
def test_bad_rare_result_fails_the_put_and_rolls_back(request_data, bad_row):
    guid = upload_guid(request_data)
    rows = [
        rare_result(1, f"{guid}-rare_{BLOCK_A}_1", f"{guid}-rare"),
        {**rare_result(1, EXISTING_UNIQUE_STUDY_ID, EXISTING_STUDY), **bad_row},
    ]

    response = put_success(guid, {"study_extractions": [rare_extraction(guid)], "rare_results": rows})

    assert response.status_code == 500
    upload_row = get_upload(guid)
    assert upload_row.status.value == "processing"
    assert len(GwasDBClient().get_study_extractions_by_gwas_upload_id(upload_row.id)) == 0


def test_compare_update_adds_shared_rare_groups(request_data, first_guid):
    first = get_upload(first_guid)
    second_guid = upload_guid(request_data, [first_guid])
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
    put_ok(second_guid, payload)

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
    put_ok(second_guid, payload)
    assert stored_rare_results(first.id) == first_before
    assert members(second.id) == expected

    # The compared upload's GET shows the other upload in the group
    response = client.get(f"/v1/gwas/{first_guid}").json()
    assert {r["gwas_upload_id"] for r in response["rare_results"] if r["source"] == "upload"} == {first.id, second.id}

    # Deleting the second upload removes it from the first upload's rare results
    assert delete_upload(second_guid, email=request_data["email"]).status_code == 200
    assert second_unique_study_id not in members(first.id)
    assert stored_rare_results(second.id) == []


def compare_with_unstored_rare_extraction(request_data):
    """A completed upload whose rare hit formed no group in its own run, so its `-rare` extraction isn't stored, and a
    later upload compared with it that shares the hit. Returns their guids and the second upload's PUT payload."""
    first_guid = upload_guid(request_data)
    put_ok(first_guid, {})
    second_guid = upload_guid(request_data, [first_guid])
    shared_group = [
        rare_result(1, f"{second_guid}-rare_{BLOCK_A}_1", f"{second_guid}-rare"),
        rare_result(1, f"{first_guid}-rare_{BLOCK_A}_1", f"{first_guid}-rare"),
    ]
    payload = {
        "study_extractions": [rare_extraction(second_guid)],
        "rare_results": shared_group,
        "compare_updates": [
            {
                "guid": first_guid,
                "ld_blocks": [BLOCK_A],
                "study_extractions": [rare_extraction(first_guid)],
                "rare_results": shared_group,
            }
        ],
    }
    return first_guid, second_guid, payload


def study_extraction_unique_study_ids(gwas_upload_id):
    rows = GwasDBClient().get_study_extractions_by_gwas_upload_id(gwas_upload_id)
    return [s.unique_study_id for s in convert_duckdb_to_pydantic_model(UploadStudyExtraction, rows)]


def test_compare_update_adds_the_compared_uploads_missing_rare_extraction(request_data):
    first_guid, second_guid, payload = compare_with_unstored_rare_extraction(request_data)
    first = get_upload(first_guid)
    second = get_upload(second_guid)
    expected_members = sorted([f"{first_guid}-rare_{BLOCK_A}_1", f"{second_guid}-rare_{BLOCK_A}_1"])

    put_ok(second_guid, payload)

    assert study_extraction_unique_study_ids(first.id) == [f"{first_guid}-rare_{BLOCK_A}_1"]
    assert study_extraction_unique_study_ids(second.id) == [f"{second_guid}-rare_{BLOCK_A}_1"]
    assert sorted(row[3] for row in stored_rare_results(first.id)) == expected_members
    assert sorted(row[3] for row in stored_rare_results(second.id)) == expected_members

    # Repeating the PUT finds the extraction stored, so doesn't add it again
    put_ok(second_guid, payload)
    assert study_extraction_unique_study_ids(first.id) == [f"{first_guid}-rare_{BLOCK_A}_1"]
    assert sorted(row[3] for row in stored_rare_results(first.id)) == expected_members
    assert sorted(row[3] for row in stored_rare_results(second.id)) == expected_members

    assert delete_upload(second_guid, email=request_data["email"]).status_code == 200
    assert_no_dangling_references()


def test_compare_rare_results_without_the_compared_uploads_extraction_fail_the_put(request_data):
    first_guid, second_guid, payload = compare_with_unstored_rare_extraction(request_data)
    del payload["compare_updates"][0]["study_extractions"]

    response = put_success(second_guid, payload)

    assert response.status_code == 500
    second = get_upload(second_guid)
    assert second.status.value == "processing"
    assert study_extraction_unique_study_ids(second.id) == []
    assert study_extraction_unique_study_ids(get_upload(first_guid).id) == []


def test_compare_update_study_extraction_of_another_study_fails_the_put(request_data):
    first_guid, second_guid, payload = compare_with_unstored_rare_extraction(request_data)
    payload["compare_updates"][0]["study_extractions"] = [rare_extraction(second_guid)]

    response = put_success(second_guid, payload)

    assert response.status_code == 500
    assert study_extraction_unique_study_ids(get_upload(second_guid).id) == []
