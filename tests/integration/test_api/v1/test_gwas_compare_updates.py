"""
A new upload's PUT can carry `compare_updates`, which replace the results of the uploads it was compared
with in the LD blocks its run covered, so that both sides of a comparison show the same groups.
"""

from os import system
import json
import pytest
from loguru import logger
from fastapi.testclient import TestClient
from app.main import app
from app.db.gwas_db import GwasDBClient
from app.db.studies_db import StudiesDBClient
from app.models.schemas import GwasStatus, GwasUpload, Variant, convert_duckdb_to_pydantic_model
from app.services.gwas_upload_service import GwasUploadService

client = TestClient(app)

BLOCK_A = "EUR/1/21002467-22858108"
BLOCK_B = "EUR/2/11854723-13483706"
SNP_A = "1:22365104_A_C"
SNP_B = "2:11899552_C_T"
EXISTING_A = "ebi-a-GCST90002369_EUR/1/21002467-22858108_1"
EXISTING_A_PAIR = "ukb-b-6027_EUR/1/21002467-22858108_2"
EXISTING_B = "ukb-d-M13-DUPUTRYEN_EUR/2/11854723-13483706_1"
EXISTING_B_PAIR = "ukb-d-M13-FIBROBLASTIC_EUR/2/11854723-13483706_1"
LD_BLOCK_IDS = {BLOCK_A: 15, BLOCK_B: 114}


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
        "name": "Example Study",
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


def upload(request_data, mock_redis, compare_with_upload_guids=None, expected_status=200):
    """Uploads a GWAS through the API. Returns (guid, the compare list the upload was queued with)."""
    data = {**request_data, "compare_with_upload_guids": compare_with_upload_guids}
    mock_redis.lpush.reset_mock()
    with open("tests/test_data/test_upload.tsv.gz", "rb") as f:
        response = client.post("/v1/gwas/", data={"request": json.dumps(data)}, files={"file": f})
    assert response.status_code == expected_status, response.json()
    if expected_status != 200:
        return response
    queued_message = json.loads(mock_redis.lpush.call_args.args[1])
    return response.json()["guid"], queued_message["metadata"]["compare_with_upload_guids"]


def fail_upload(guid):
    """What the worker does when an upload fails, so it no longer counts as in flight."""
    response = client.put(f"/v1/gwas/{guid}", json={"success": False, "failure_reason": "test", "message": "failed"})
    assert response.status_code == 200
    assert get_upload(guid).status == GwasStatus.FAILED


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


def put_success(guid, payload):
    return client.put(f"/v1/gwas/{guid}", json={"success": True, "message": "Done", **payload})


def first_upload_payload(guid):
    """Results for the first upload (not compared with anything): a group, pair and association in two LD blocks."""
    return {
        "study_extractions": [extraction(guid, BLOCK_A, SNP_A), extraction(guid, BLOCK_B, SNP_B)],
        "coloc_groups": [
            coloc_group(1, f"{guid}_{BLOCK_A}_1", SNP_A, BLOCK_A),
            coloc_group(1, EXISTING_A, SNP_A, BLOCK_A),
            coloc_group(2, f"{guid}_{BLOCK_B}_1", SNP_B, BLOCK_B),
            coloc_group(2, EXISTING_B, SNP_B, BLOCK_B),
        ],
        "coloc_pairs": [
            coloc_pair(f"{guid}_{BLOCK_A}_1", EXISTING_A_PAIR, BLOCK_A),
            coloc_pair(f"{guid}_{BLOCK_B}_1", EXISTING_B_PAIR, BLOCK_B),
        ],
        "associations": [
            association(guid, SNP_A),
            association("ebi-a-GCST90002369", SNP_A),
            association(guid, SNP_B),
            association("ukb-d-M13-DUPUTRYEN", SNP_B),
        ],
    }


def second_upload_payload(guid, first_guid, compare_ld_blocks=(BLOCK_A,)):
    """
    Results for an upload compared with the first one: its own view of block A (with the first upload in it), and
    the first upload's view of the blocks in `compare_ld_blocks`. Block B is only in the compare update's
    ld_blocks if asked for, with no groups, meaning the first upload has no groups there any more.
    """
    first_a = f"{first_guid}_{BLOCK_A}_1"
    second_a = f"{guid}_{BLOCK_A}_1"
    return {
        "study_extractions": [extraction(guid, BLOCK_A, SNP_A)],
        "coloc_groups": [
            coloc_group(1, second_a, SNP_A, BLOCK_A),
            coloc_group(1, first_a, SNP_A, BLOCK_A),
            coloc_group(1, EXISTING_A, SNP_A, BLOCK_A),
        ],
        "coloc_pairs": [coloc_pair(second_a, first_a, BLOCK_A), coloc_pair(second_a, EXISTING_A_PAIR, BLOCK_A)],
        "associations": [association(guid, SNP_A), association(first_guid, SNP_A)],
        "compare_updates": [
            {
                "guid": first_guid,
                "ld_blocks": list(compare_ld_blocks),
                "coloc_groups": [
                    coloc_group(1, first_a, SNP_A, BLOCK_A),
                    coloc_group(1, second_a, SNP_A, BLOCK_A),
                    coloc_group(1, EXISTING_A, SNP_A, BLOCK_A),
                ],
                "coloc_pairs": [coloc_pair(first_a, second_a, BLOCK_A), coloc_pair(first_a, EXISTING_A_PAIR, BLOCK_A)],
                "associations": [
                    association(first_guid, SNP_A),
                    association(guid, SNP_A),
                    association("ebi-a-GCST90002369", SNP_A),
                ],
            }
        ],
    }


def get_upload(guid) -> GwasUpload:
    return convert_duckdb_to_pydantic_model(GwasUpload, GwasDBClient().get_gwas_by_guid(guid))


def get_variant_id(snp):
    return convert_duckdb_to_pydantic_model(Variant, StudiesDBClient().get_variants_by_snp_strings([snp]))[0].id


def snapshot(gwas_upload_id):
    """An upload's stored results, with its own study extraction ids replaced by their unique_study_id so that two
    snapshots are comparable even when the extractions were re-inserted with new ids."""
    conn = GwasDBClient().connect(read_only=True)
    try:
        unique_study_ids = dict(conn.execute("SELECT id, unique_study_id FROM study_extractions").fetchall())
        groups = conn.execute(
            """SELECT coloc_group_id, ld_block_id, variant_id, existing_study_extraction_id, upload_study_extraction_id
               FROM coloc_groups WHERE gwas_upload_id = ?""",
            [gwas_upload_id],
        ).fetchall()
        pairs = conn.execute(
            """SELECT ld_block_id, existing_study_extraction_a_id, upload_study_extraction_a_id,
                      existing_study_extraction_b_id, upload_study_extraction_b_id, h4
               FROM coloc_pairs WHERE gwas_upload_id = ?""",
            [gwas_upload_id],
        ).fetchall()
        associations = conn.execute(
            "SELECT variant_id, study_id, existing_study_id, beta FROM associations WHERE gwas_upload_id = ?",
            [gwas_upload_id],
        ).fetchall()
    finally:
        conn.close()
    return {
        "groups": sorted(((g[0], g[1], g[2], g[3], unique_study_ids.get(g[4])) for g in groups), key=str),
        "pairs": sorted(
            ((p[0], p[1], unique_study_ids.get(p[2]), p[3], unique_study_ids.get(p[4]), p[5]) for p in pairs), key=str
        ),
        "associations": sorted(associations, key=str),
    }


EMPTY_SNAPSHOT = {"groups": [], "pairs": [], "associations": []}


def group_members(gwas_upload_id, ld_block):
    """{coloc_group_id: members} for an upload in an LD block. A member is the unique_study_id of an upload's
    study extraction, or 'existing:<id>' for a study extraction of the studies DB."""
    conn = GwasDBClient().connect(read_only=True)
    try:
        rows = conn.execute(
            """SELECT cg.coloc_group_id,
                      COALESCE(se.unique_study_id, 'existing:' || cg.existing_study_extraction_id)
               FROM coloc_groups cg
               LEFT JOIN study_extractions se ON se.id = cg.upload_study_extraction_id
               WHERE cg.gwas_upload_id = ? AND cg.ld_block_id = ?""",
            [gwas_upload_id, LD_BLOCK_IDS[ld_block]],
        ).fetchall()
    finally:
        conn.close()
    members = {}
    for coloc_group_id, member in rows:
        members.setdefault(coloc_group_id, set()).add(member)
    return members


def pair_members(gwas_upload_id):
    return [member for row in snapshot(gwas_upload_id)["pairs"] for member in (row[2], row[4]) if member]


@pytest.fixture(scope="module")
def first_guid(request_data, mock_redis):
    guid, compare_with_upload_guids = upload(request_data, mock_redis)
    assert compare_with_upload_guids is None
    assert put_success(guid, first_upload_payload(guid)).status_code == 200
    return guid


@pytest.fixture(scope="module")
def second_guid(request_data, mock_redis, first_guid):
    guid, compare_with_upload_guids = upload(request_data, mock_redis, [first_guid])
    assert compare_with_upload_guids == [first_guid]
    response = put_success(guid, second_upload_payload(guid, first_guid))
    assert response.status_code == 200, response.json()
    return guid


def test_compare_update_makes_comparison_symmetric(first_guid, second_guid):
    first, second = get_upload(first_guid), get_upload(second_guid)

    first_members = group_members(first.id, BLOCK_A)
    second_members = group_members(second.id, BLOCK_A)
    assert list(first_members.values()) == list(second_members.values())
    assert len(first_members) == 1
    assert {f"{first_guid}_{BLOCK_A}_1", f"{second_guid}_{BLOCK_A}_1"} < list(first_members.values())[0]

    # The first upload's group in a block the run didn't cover is untouched
    first_block_b_members = group_members(first.id, BLOCK_B)
    assert list(first_block_b_members) == [2]
    assert f"{first_guid}_{BLOCK_B}_1" in first_block_b_members[2]

    # The replaced group is renumbered past the group the upload kept (2), so ids stay unique within the upload
    assert list(first_members) == [3]

    assert (f"{first_guid}_{BLOCK_A}_1", f"{second_guid}_{BLOCK_A}_1") in {
        (p[2], p[4]) for p in snapshot(first.id)["pairs"] if p[0] == LD_BLOCK_IDS[BLOCK_A]
    }
    associations = snapshot(first.id)["associations"]
    assert any(a[1] == second.id for a in associations), "the first upload should have associations for the second"
    assert len(associations) == len({(a[0], a[1], a[2]) for a in associations}), "no duplicate associations"


def test_repeated_put_gives_same_state(first_guid, second_guid):
    first, second = get_upload(first_guid), get_upload(second_guid)
    before = (snapshot(first.id), snapshot(second.id))

    response = put_success(second_guid, second_upload_payload(second_guid, first_guid))

    assert response.status_code == 200
    assert (snapshot(first.id), snapshot(second.id)) == before


def test_compare_update_with_empty_block_removes_old_groups(first_guid, second_guid):
    first = get_upload(first_guid)
    variant_b_id = get_variant_id(SNP_B)
    assert group_members(first.id, BLOCK_B)
    assert any(a[0] == variant_b_id for a in snapshot(first.id)["associations"])

    payload = second_upload_payload(second_guid, first_guid, compare_ld_blocks=(BLOCK_A, BLOCK_B))
    assert put_success(second_guid, payload).status_code == 200

    after = snapshot(first.id)
    assert group_members(first.id, BLOCK_B) == {}
    assert [p for p in after["pairs"] if p[0] == LD_BLOCK_IDS[BLOCK_B]] == []
    assert not any(a[0] == variant_b_id for a in after["associations"]), "variant is in no group any more"
    assert any(a[0] == get_variant_id(SNP_A) for a in after["associations"])
    assert list(group_members(first.id, BLOCK_A).values()) == list(
        group_members(get_upload(second_guid).id, BLOCK_A).values()
    )


def test_compare_update_for_unknown_or_unfinished_upload_is_skipped_and_logged(request_data, mock_redis, first_guid):
    unfinished_guid, _ = upload(request_data, mock_redis)
    guid, _ = upload(request_data, mock_redis)
    first_before = snapshot(get_upload(first_guid).id)
    warnings = []
    sink_id = logger.add(lambda message: warnings.append(str(message)), level="WARNING")

    response = put_success(
        guid,
        {
            "study_extractions": [extraction(guid, BLOCK_A, SNP_A)],
            "coloc_groups": [],
            "coloc_pairs": [],
            "associations": [],
            "compare_updates": [
                {"guid": "no-such-upload", "ld_blocks": [BLOCK_A]},
                {"guid": unfinished_guid, "ld_blocks": [BLOCK_A]},
                {"guid": first_guid, "ld_blocks": []},
            ],
        },
    )

    logger.remove(sink_id)
    assert response.status_code == 200, response.json()
    assert response.json()["status"] == GwasStatus.COMPLETED.value
    for skipped_guid in ("no-such-upload", unfinished_guid):
        assert any(f"Skipping compare_update for {skipped_guid}" in warning for warning in warnings)
    assert not any(f"Skipping compare_update for {first_guid}" in warning for warning in warnings)
    assert get_upload(unfinished_guid).status == GwasStatus.PROCESSING
    assert snapshot(get_upload(unfinished_guid).id) == EMPTY_SNAPSHOT
    assert snapshot(get_upload(first_guid).id) == first_before


def test_failed_put_rolls_back_everything(request_data, mock_redis, first_guid):
    guid, _ = upload(request_data, mock_redis, [first_guid])
    first_before = snapshot(get_upload(first_guid).id)

    payload = second_upload_payload(guid, first_guid)
    payload["compare_updates"][0]["coloc_groups"].append(
        coloc_group(2, "unknown-study_EUR/1/21002467-22858108_1", SNP_A, BLOCK_A)
    )
    response = put_success(guid, payload)

    assert response.status_code == 500
    assert get_upload(guid).status == GwasStatus.PROCESSING
    assert snapshot(get_upload(guid).id) == EMPTY_SNAPSHOT
    assert len(GwasDBClient().get_study_extractions_by_gwas_upload_id(get_upload(guid).id)) == 0
    assert snapshot(get_upload(first_guid).id) == first_before
    fail_upload(guid)


def test_compare_list_is_expanded_to_linked_uploads(request_data, mock_redis, first_guid, second_guid):
    # The second upload was compared with the first, so comparing with the first alone would otherwise lose that link
    third_guid, compare_with_upload_guids = upload(request_data, mock_redis, [first_guid])

    assert compare_with_upload_guids == [first_guid, second_guid]
    assert json.loads(get_upload(third_guid).upload_metadata)["compare_with_upload_guids"] == [first_guid, second_guid]
    fail_upload(third_guid)


def test_compare_list_expansion_includes_uploads_compared_with_a_rerun_upload(first_guid, second_guid):
    service = GwasUploadService()

    assert service.expand_compare_with_upload_guids([], own_guid=first_guid) == ([second_guid], [])
    assert service.expand_compare_with_upload_guids([first_guid], own_guid=second_guid) == ([first_guid], [])


def test_upload_is_rejected_while_a_linked_upload_is_processing(request_data, mock_redis, first_guid, second_guid):
    # Queued comparing with the first and second uploads, and still processing
    in_flight_guid, _ = upload(request_data, mock_redis, [first_guid, second_guid])

    # Linked to the first upload through the one in flight, whose results don't exist yet
    response = upload(request_data, mock_redis, [first_guid], expected_status=400)

    assert in_flight_guid in response.json()["detail"]
    assert "still processing" in response.json()["detail"]
    mock_redis.lpush.assert_not_called()
    assert GwasUploadService().expand_compare_with_upload_guids([first_guid]) == (
        [first_guid, second_guid],
        [in_flight_guid],
    )

    # Once it has finished (here: failed, so it isn't linked at all) the upload can be queued
    fail_upload(in_flight_guid)
    queued_guid, compare_with_upload_guids = upload(request_data, mock_redis, [first_guid])
    assert compare_with_upload_guids == [first_guid, second_guid]
    fail_upload(queued_guid)


def test_delete_upload_removes_references_to_it(request_data, mock_redis, mock_oci_service, first_guid, second_guid):
    first, second = get_upload(first_guid), get_upload(second_guid)
    queued_guid, queued_compare_list = upload(request_data, mock_redis, [first_guid])
    assert second_guid in queued_compare_list
    assert any(member.startswith(second_guid) for member in pair_members(first.id))
    assert any(a[1] == second.id for a in snapshot(first.id)["associations"])

    response = client.request("DELETE", f"/v1/gwas/{second_guid}", json={"email": request_data["email"]})

    assert response.status_code == 200
    assert not any(member.startswith(second_guid) for member in pair_members(first.id))
    assert not any(member.startswith(second_guid) for member in group_members(first.id, BLOCK_A).get(3, []))
    assert not any(a[1] == second.id for a in snapshot(first.id)["associations"])
    assert second_guid not in json.loads(get_upload(queued_guid).upload_metadata)["compare_with_upload_guids"]
    fail_upload(queued_guid)

    # A deleted upload is no longer linked to anything
    _, compare_with_upload_guids = upload(request_data, mock_redis, [first_guid])
    assert second_guid not in compare_with_upload_guids


# --- Further cases. Each uses uploads of its own, so none of them depend on the tests above ---


def completed_upload(request_data, mock_redis, compare_with_upload_guids=None):
    """An upload with no results of its own that is completed, as the worker leaves it. Returns its guid."""
    guid, _ = upload(request_data, mock_redis, compare_with_upload_guids)
    assert put_success(guid, {"study_extractions": [], "coloc_groups": [], "coloc_pairs": []}).status_code == 200
    return guid


def completed_pair(request_data, mock_redis, second_payload=None):
    """A first upload with results in blocks A and B, and a second one compared with it. Returns both guids."""
    first = upload(request_data, mock_redis)[0]
    assert put_success(first, first_upload_payload(first)).status_code == 200
    second = upload(request_data, mock_redis, [first])[0]
    payload = second_payload(second, first) if second_payload else second_upload_payload(second, first)
    response = put_success(second, payload)
    assert response.status_code == 200, response.json()
    return first, second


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
            UNION ALL SELECT 'associations' FROM associations
              WHERE study_id IN (SELECT id FROM gwas_upload WHERE status = 'deleted')
            """
        ).fetchall()
    finally:
        conn.close()
    assert dangling == []


# POST: validating and expanding the compare list


def test_upload_without_compare_list_is_queued_without_one(request_data, mock_redis):
    guid, compare_with_upload_guids = upload(request_data, mock_redis)

    assert compare_with_upload_guids is None
    assert json.loads(get_upload(guid).upload_metadata)["compare_with_upload_guids"] is None


def test_compare_with_unknown_upload_is_rejected(request_data, mock_redis):
    response = upload(request_data, mock_redis, ["no-such-upload"], expected_status=400)

    assert "no-such-upload" in response.json()["detail"]
    mock_redis.lpush.assert_not_called()


def test_compare_with_requested_upload_that_is_not_completed_is_rejected(request_data, mock_redis):
    processing_guid, _ = upload(request_data, mock_redis)

    response = upload(request_data, mock_redis, [processing_guid], expected_status=400)

    assert f"{processing_guid} (not completed)" in response.json()["detail"]
    mock_redis.lpush.assert_not_called()
    fail_upload(processing_guid)


def test_compare_with_more_than_ten_uploads_is_rejected(request_data, mock_redis):
    response = upload(request_data, mock_redis, [f"guid-{i}" for i in range(11)], expected_status=400)

    assert "up to 10" in response.json()["detail"]
    mock_redis.lpush.assert_not_called()


def test_compare_list_follows_links_transitively_and_in_both_directions(request_data, mock_redis):
    first = completed_upload(request_data, mock_redis)
    second = completed_upload(request_data, mock_redis, [first])
    third = completed_upload(request_data, mock_redis, [second])
    unrelated = completed_upload(request_data, mock_redis)
    service = GwasUploadService()

    # third was compared with second, which was compared with first, so whichever one is requested gets all three
    for requested in (first, second, third):
        completed, processing = service.expand_compare_with_upload_guids([requested])
        assert sorted(completed) == sorted([first, second, third])
        assert completed[0] == requested, "the requested upload comes first"
        assert processing == []
    assert unrelated not in service.expand_compare_with_upload_guids([first])[0]

    _, queued_compare_list = upload(request_data, mock_redis, [first])
    assert sorted(queued_compare_list) == sorted([first, second, third])
    assert len(queued_compare_list) == len(set(queued_compare_list)), "each upload is listed once"


def test_failed_and_deleted_uploads_are_not_linked(request_data, mock_redis, mock_oci_service):
    first = completed_upload(request_data, mock_redis)
    failed = upload(request_data, mock_redis, [first])[0]
    fail_upload(failed)
    deleted = completed_upload(request_data, mock_redis, [first])
    assert client.request("DELETE", f"/v1/gwas/{deleted}", json={"email": request_data["email"]}).status_code == 200

    assert GwasUploadService().expand_compare_with_upload_guids([first]) == ([first], [])


def test_upload_is_not_blocked_by_an_unlinked_upload_in_flight(request_data, mock_redis):
    first = completed_upload(request_data, mock_redis)
    in_flight = upload(request_data, mock_redis)[0]

    _, compare_with_upload_guids = upload(request_data, mock_redis, [first])

    assert compare_with_upload_guids == [first]
    fail_upload(in_flight)


def test_rerun_queues_the_upload_with_everything_linked_to_it(request_data, mock_redis, mock_oci_service, mocker):
    first = completed_upload(request_data, mock_redis)
    second = completed_upload(request_data, mock_redis, [first])
    mock_internal_redis = mocker.patch("app.api.v1.endpoints.internal.RedisClient").return_value
    mocker.patch("app.api.v1.endpoints.internal.OCIService", return_value=mock_oci_service)
    mocker.patch.object(
        mock_oci_service, "get_file", return_value=json.dumps({"file_location": "/data/gwas.tsv.gz"}).encode()
    )

    # The first upload was never compared with anything itself, but the second one was compared with it
    assert client.post(f"/v1/internal/gwas/{first}/rerun").status_code == 200
    queued_metadata = mock_internal_redis.add_gwas_to_queue.call_args.args[1]
    assert queued_metadata["compare_with_upload_guids"] == [second]

    assert client.post(f"/v1/internal/gwas/{second}/rerun").status_code == 200
    queued_metadata = mock_internal_redis.add_gwas_to_queue.call_args.args[1]
    assert queued_metadata["compare_with_upload_guids"] == [first]


def test_rerun_is_refused_while_a_linked_upload_is_processing(request_data, mock_redis, mock_oci_service, mocker):
    first = completed_upload(request_data, mock_redis)
    in_flight = upload(request_data, mock_redis, [first])[0]
    mock_internal_redis = mocker.patch("app.api.v1.endpoints.internal.RedisClient").return_value
    mocker.patch("app.api.v1.endpoints.internal.OCIService", return_value=mock_oci_service)
    mocker.patch.object(
        mock_oci_service, "get_file", return_value=json.dumps({"file_location": "/data/gwas.tsv.gz"}).encode()
    )

    response = client.post(f"/v1/internal/gwas/{first}/rerun")

    assert response.status_code == 409
    assert in_flight in response.json()["detail"]
    mock_internal_redis.add_gwas_to_queue.assert_not_called()
    fail_upload(in_flight)


# PUT: applying the compare updates


def third_upload_payload(guid, first_guid, second_guid):
    """Results for an upload compared with both of two uploads that were already compared with each other."""
    first_a, second_a, third_a = (f"{g}_{BLOCK_A}_1" for g in (first_guid, second_guid, guid))
    members = {first_a: first_guid, second_a: second_guid, third_a: guid}

    def view_of(owner_extraction, owner_guid):
        others = [extraction_id for extraction_id in members if extraction_id != owner_extraction]
        return {
            "coloc_groups": [coloc_group(1, e, SNP_A, BLOCK_A) for e in [owner_extraction, *others, EXISTING_A]],
            "coloc_pairs": [coloc_pair(owner_extraction, e, BLOCK_A) for e in [*others, EXISTING_A_PAIR]],
            "associations": [association(g, SNP_A) for g in members.values()],
        }

    return {
        "study_extractions": [extraction(guid, BLOCK_A, SNP_A)],
        **view_of(third_a, guid),
        "compare_updates": [
            {"guid": first_guid, "ld_blocks": [BLOCK_A], **view_of(first_a, first_guid)},
            {"guid": second_guid, "ld_blocks": [BLOCK_A], **view_of(second_a, second_guid)},
        ],
    }


def test_all_uploads_agree_in_shared_blocks_after_a_third_is_compared_with_both(request_data, mock_redis):
    first, second = completed_pair(request_data, mock_redis)
    third, queued_compare_list = upload(request_data, mock_redis, [first])
    assert sorted(queued_compare_list) == sorted([first, second])

    response = put_success(third, third_upload_payload(third, first, second))

    assert response.status_code == 200, response.json()
    uploads = [get_upload(guid) for guid in (first, second, third)]
    members_in_block_a = [list(group_members(u.id, BLOCK_A).values()) for u in uploads]
    everyone = {f"{guid}_{BLOCK_A}_1" for guid in (first, second, third)}
    assert all(len(groups) == 1 and everyone < groups[0] for groups in members_in_block_a)
    assert members_in_block_a[0] == members_in_block_a[1] == members_in_block_a[2]
    # The first upload's group in block B was not part of the run
    assert list(group_members(uploads[0].id, BLOCK_B)) == [2]
    assert_no_dangling_references()


def test_incoming_groups_are_renumbered_past_the_groups_the_upload_keeps(request_data, mock_redis):
    def second_payload(guid, first_guid):
        first_a, second_a = f"{first_guid}_{BLOCK_A}_1", f"{guid}_{BLOCK_A}_1"
        payload = second_upload_payload(guid, first_guid)
        # Two groups in block A, with ids 1 and 2 as the worker numbers them
        payload["compare_updates"][0]["coloc_groups"] = [
            coloc_group(1, first_a, SNP_A, BLOCK_A),
            coloc_group(1, EXISTING_A, SNP_A, BLOCK_A),
            coloc_group(2, second_a, SNP_A, BLOCK_A),
        ]
        payload["compare_updates"][0]["coloc_pairs"] = []
        return payload

    first, second = completed_pair(request_data, mock_redis, second_payload)

    # The first upload keeps its block B group (id 2), so the two new groups become 3 and 4, with their members intact
    members = group_members(get_upload(first).id, BLOCK_A)
    assert set(members) == {3, 4}
    assert {f"{first}_{BLOCK_A}_1"} < members[3] and len(
        members[3]
    ) == 2  # the first upload's study and the published one
    assert members[4] == {f"{second}_{BLOCK_A}_1"}
    assert list(group_members(get_upload(first).id, BLOCK_B)) == [2]


def test_incoming_associations_replace_matching_ones_and_the_rest_are_kept(request_data, mock_redis):
    def second_payload(guid, first_guid):
        payload = second_upload_payload(guid, first_guid)
        payload["compare_updates"][0]["associations"] = [
            association(first_guid, SNP_A, beta=0.9),  # replaces the first upload's own association for this variant
            association(guid, SNP_A, beta=0.3),
            association(guid, SNP_A, beta=0.7),  # repeats the key above, so this is the one kept
        ]
        return payload

    first, second = completed_pair(request_data, mock_redis, second_payload)

    conn = GwasDBClient().connect(read_only=True)
    try:
        rows = conn.execute(
            "SELECT study_id, existing_study_id, beta FROM associations WHERE gwas_upload_id = ? AND variant_id = ?",
            [get_upload(first).id, get_variant_id(SNP_A)],
        ).fetchall()
    finally:
        conn.close()
    betas = {(study_id, existing_study_id): round(beta, 3) for study_id, existing_study_id, beta in rows}
    assert len(rows) == len(betas), "one row per variant and study"
    assert betas[(get_upload(first).id, None)] == 0.9
    assert betas[(get_upload(second).id, None)] == 0.7
    existing_study_id = [key[1] for key in betas if key[1] is not None]
    assert len(existing_study_id) == 1, "the association for the published study, not in the incoming rows, is kept"


def test_compare_update_for_the_upload_itself_and_unknown_ld_blocks_are_ignored(request_data, mock_redis):
    def second_payload(guid, first_guid):
        payload = second_upload_payload(guid, first_guid)
        payload["compare_updates"].append({"guid": guid, "ld_blocks": [BLOCK_A]})
        payload["compare_updates"][0]["ld_blocks"].append("EUR/9/1-2")
        return payload

    first, second = completed_pair(request_data, mock_redis, second_payload)

    assert len(group_members(get_upload(second).id, BLOCK_A)) == 1, "the upload's own results were not wiped"
    assert list(group_members(get_upload(first).id, BLOCK_A).values()) == list(
        group_members(get_upload(second).id, BLOCK_A).values()
    )


def test_repeating_a_put_for_fewer_blocks_leaves_nothing_pointing_at_removed_extractions(request_data, mock_redis):
    first, second = completed_pair(request_data, mock_redis)
    first_before = snapshot(get_upload(first).id)

    payload = second_upload_payload(second, first)
    payload["compare_updates"] = [{"guid": first, "ld_blocks": []}]
    assert put_success(second, payload).status_code == 200

    assert_no_dangling_references()
    # The second upload's extractions were replaced, so the first upload no longer refers to the old ones
    assert not any(member.startswith(second) for member in pair_members(get_upload(first).id))
    assert snapshot(get_upload(first).id)["groups"] != first_before["groups"]


def test_failed_put_for_a_completed_upload_keeps_its_previous_results(request_data, mock_redis):
    first, second = completed_pair(request_data, mock_redis)
    before = (snapshot(get_upload(first).id), snapshot(get_upload(second).id))

    payload = second_upload_payload(second, first)
    payload["coloc_groups"].append(coloc_group(2, "unknown-study_EUR/1/21002467-22858108_1", SNP_A, BLOCK_A))
    response = put_success(second, payload)

    assert response.status_code == 500
    assert get_upload(second).status == GwasStatus.COMPLETED
    assert (snapshot(get_upload(first).id), snapshot(get_upload(second).id)) == before
    assert_no_dangling_references()


def test_put_without_compare_updates_leaves_other_uploads_alone(request_data, mock_redis):
    first, second = completed_pair(request_data, mock_redis)
    other = upload(request_data, mock_redis)[0]
    first_before = snapshot(get_upload(first).id)

    assert put_success(other, first_upload_payload(other)).status_code == 200

    assert snapshot(get_upload(first).id) == first_before


def test_put_with_a_compare_update_missing_its_guid_is_rejected(request_data, mock_redis):
    guid = upload(request_data, mock_redis)[0]

    response = put_success(guid, {"compare_updates": [{"ld_blocks": [BLOCK_A]}]})

    assert response.status_code == 422
    assert get_upload(guid).status == GwasStatus.PROCESSING
    fail_upload(guid)
