from os import system
import pytest
from fastapi.testclient import TestClient
from app.main import app
import json
from app.models.schemas import GwasStatus, UploadTraitResponse, GwasUpload, convert_duckdb_to_pydantic_model
from app.db.gwas_db import GwasDBClient

client = TestClient(app)

guid = None

# Guid baked into update_gwas_success_payload.json from when guids were a hash of the upload file.
# Guids are now random per upload, so swap it for the real one before sending the payload.
PAYLOAD_GUID = "22d5cdd8-ac0b-bb58-d2c3-c342ac8ec78b"


# Sorry for the massive hack for resetting the database, couldn't think of a better way to reset the tests
@pytest.fixture(scope="module", autouse=True)
def test_remove_all_data():
    yield
    system("git checkout tests/test_data/gwas_upload_small.db")


@pytest.fixture(scope="module", autouse=True)
def test_request_data():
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


@pytest.fixture(scope="module")
def test_guid(mock_redis, mock_oci_service, mock_email_service, test_request_data):
    with open("tests/test_data/test_upload.tsv.gz", "rb") as f:
        response = client.post(
            "/v1/gwas/",
            data={
                "request": json.dumps(test_request_data),
            },
            files={"file": f},
        )

    print(response.json())
    assert response.status_code == 200
    assert "guid" in response.json()
    mock_redis.lpush.assert_called_once()
    mock_oci_service.upload_file.assert_called_once()
    mock_email_service.send_submission_email.assert_called_once()
    return response.json()["guid"]


def _processing_queue_items(count):
    return [json.dumps({"metadata": {"guid": f"guid-{i}", "email": "ae@email.com"}}) for i in range(count)]


def test_upload_gwas_duplicate(test_guid, mock_redis, test_request_data):
    mock_redis.lrange.return_value = _processing_queue_items(5)

    with open("tests/test_data/test_upload.tsv.gz", "rb") as f:
        response = client.post(
            "/v1/gwas/",
            data={
                "request": json.dumps(test_request_data),
            },
            files={"file": f},
        )
    print(response.json())

    # Reset mock for other tests
    mock_redis.lrange.return_value = []

    assert response.status_code == 409


def test_upload_gwas_below_processing_limit(test_guid, mock_redis, test_request_data):
    mock_redis.lrange.return_value = _processing_queue_items(4)

    with open("tests/test_data/test_upload.tsv.gz", "rb") as f:
        response = client.post(
            "/v1/gwas/",
            data={
                "request": json.dumps(test_request_data),
            },
            files={"file": f},
        )

    # Reset mock for other tests
    mock_redis.lrange.return_value = []

    assert response.status_code == 200


def test_get_gwas_not_found():
    response = client.get("/v1/gwas/nonexistent-guid")
    assert response.status_code == 404


def test_get_gwas_processing_queued(test_guid, mock_redis):
    # GUID in main queue (waiting), not in in_progress - use side_effect for 2 lrange calls
    mock_redis.lrange.side_effect = [
        [],  # process_gwas_in_progress: empty
        [json.dumps({"metadata": {"guid": test_guid}})],  # process_gwas: has guid
    ]

    response = client.get(f"/v1/gwas/{test_guid}")
    assert response.status_code == 200
    print(response.json())

    gwas_model = UploadTraitResponse(**response.json())
    assert gwas_model.queue_status == "queued"
    assert gwas_model.queue_position == 1

    mock_redis.lrange.side_effect = None
    mock_redis.lrange.return_value = []


def test_get_gwas_processing_in_progress(test_guid, mock_redis):
    # GUID in in_progress queue (being processed)
    mock_redis.lrange.side_effect = [
        [json.dumps({"metadata": {"guid": test_guid}})],  # process_gwas_in_progress: has guid
    ]

    response = client.get(f"/v1/gwas/{test_guid}")
    assert response.status_code == 200
    print(response.json())

    gwas_model = UploadTraitResponse(**response.json())
    assert gwas_model.queue_status == "in_progress"
    assert gwas_model.queue_position is None

    mock_redis.lrange.side_effect = None
    mock_redis.lrange.return_value = []


def test_put_gwas_failure(test_guid, mock_email_service):
    with open("tests/test_data/update_gwas_failure_payload.json", "rb") as update_gwas_payload:
        update_gwas_payload = json.load(update_gwas_payload)
        response = client.put(f"/v1/gwas/{test_guid}", json=update_gwas_payload)

    print(response.json())
    assert response.status_code == 200
    assert response.json()["status"] == GwasStatus.FAILED.value
    assert response.json()["message"] == update_gwas_payload["message"]
    mock_email_service.send_failure_email.assert_called_once()


def test_put_gwas_not_found():
    with open("tests/test_data/update_gwas_success_payload.json", "rb") as update_gwas_payload:
        update_gwas_payload = json.load(update_gwas_payload)
        response = client.put("/v1/gwas/bad-guid", json=update_gwas_payload)

    assert response.status_code == 404


def test_put_gwas_success(test_guid, mock_email_service):
    with open("tests/test_data/update_gwas_success_payload.json", "r") as update_gwas_payload:
        update_gwas_payload = json.loads(update_gwas_payload.read().replace(PAYLOAD_GUID, test_guid))
        response = client.put(f"/v1/gwas/{test_guid}", json=update_gwas_payload)

    print(response.json())
    assert response.status_code == 200
    gwas_model = GwasUpload(**response.json())
    assert gwas_model.status == GwasStatus.COMPLETED
    assert gwas_model.message == update_gwas_payload["message"]
    mock_email_service.send_results_email.assert_called_once()


def test_get_gwas(test_guid):
    response = client.get(f"/v1/gwas/{test_guid}")
    print(response.json())
    assert response.status_code == 200

    with open("tests/test_data/update_gwas_success_payload.json", "rb") as update_gwas_payload:
        update_gwas_payload = json.load(update_gwas_payload)

    gwas_model = UploadTraitResponse(**response.json())
    assert gwas_model.trait.guid == test_guid
    assert gwas_model.trait.status == GwasStatus.COMPLETED
    assert gwas_model.trait.message == update_gwas_payload["message"]
    assert len(gwas_model.coloc_groups) == len(update_gwas_payload["coloc_groups"])
    assert len(gwas_model.coloc_pairs) == len(update_gwas_payload["coloc_pairs"])
    assert len(gwas_model.study_extractions) >= 1

    study_extraction_keys = {(se.source, se.id) for se in gwas_model.study_extractions}
    for p in gwas_model.coloc_pairs:
        assert (p.source_a, p.study_extraction_a_id) in study_extraction_keys, (
            "Every coloc_pair side must resolve to a study_extractions row with the same source and id"
        )
        assert (p.source_b, p.study_extraction_b_id) in study_extraction_keys, (
            "Every coloc_pair side must resolve to a study_extractions row with the same source and id"
        )


def test_get_gwas_with_associations(test_guid):
    response = client.get(f"/v1/gwas/{test_guid}?include_associations=true")
    assert response.status_code == 200
    gwas_model = UploadTraitResponse(**response.json())
    assert gwas_model.associations is not None
    assert len(gwas_model.associations) == 2
    update_gwas_payload = json.load(open("tests/test_data/update_gwas_success_payload.json"))

    coloc_groups = gwas_model.coloc_groups
    assert len(coloc_groups) == len(update_gwas_payload["coloc_groups"])
    for coloc_group in coloc_groups:
        if coloc_group.source == "upload":
            assert coloc_group.gwas_upload_id is not None
            assert coloc_group.study_id is None
        else:
            assert coloc_group.source == "existing"
            assert coloc_group.gwas_upload_id is None

    for assoc, expected in zip(gwas_model.associations, update_gwas_payload["associations"]):
        assert assoc.variant_id is not None
        assert assoc.source in ("existing", "upload")
        assert (assoc.source == "upload") == (assoc.gwas_upload_id is not None and assoc.study_id is None)
        assert assoc.beta == pytest.approx(expected["beta"])
        assert assoc.se == pytest.approx(expected["se"])
        assert assoc.p == pytest.approx(expected["p"])


def test_get_gwas_coloc_group_sources(test_guid):
    response = client.get(f"/v1/gwas/{test_guid}")
    assert response.status_code == 200
    gwas_model = UploadTraitResponse(**response.json())

    upload_rows = [c for c in gwas_model.coloc_groups if c.source == "upload"]
    assert len(upload_rows) > 0
    assert all(c.gwas_upload_id == gwas_model.trait.id for c in upload_rows)

    existing_rows = [c for c in gwas_model.coloc_groups if c.source == "existing"]
    assert len(existing_rows) > 0
    assert all(c.gwas_upload_id is None for c in existing_rows)


def test_get_gwas_summary_stats(test_guid, mock_oci_service):
    response = client.get(f"/v1/gwas/{test_guid}/summary-stats")

    assert response.status_code == 200
    mock_oci_service.get_file.assert_called_once_with(f"gwas_upload/{test_guid}/gwas_with_lbfs.tsv.gz")
    assert response.headers["Content-Disposition"] == 'attachment; filename="gpmap_Example_Study_gwas_with_lbfs.tsv.gz"'
    assert response.content == b"fake summary stat content"


def test_get_gwas_summary_stats_not_found():
    response = client.get("/v1/gwas/bad-guid/summary-stats")
    assert response.status_code == 404


# Must run after test_put_gwas_success so the existing upload has results that should be left untouched
def test_upload_gwas_same_file_creates_new_guid(
    test_guid, mock_redis, mock_oci_service, mock_email_service, test_request_data
):
    db = GwasDBClient()
    old_gwas = convert_duckdb_to_pydantic_model(GwasUpload, db.get_gwas_by_guid(test_guid))
    assert old_gwas.status == GwasStatus.COMPLETED
    old_associations_count = len(db.get_associations_by_gwas_upload_id(old_gwas.id)[0])
    old_coloc_pairs_count = len(db.get_coloc_pairs_by_gwas_upload_id(old_gwas.id)[0])
    old_study_extractions_count = len(db.get_study_extractions_by_gwas_upload_id(old_gwas.id))

    mock_redis.lpush.reset_mock()
    mock_email_service.send_submission_email.reset_mock()

    with open("tests/test_data/test_upload.tsv.gz", "rb") as f:
        response = client.post(
            "/v1/gwas/",
            data={"request": json.dumps(test_request_data)},
            files={"file": f},
        )

    assert response.status_code == 200
    assert response.json()["guid"] != test_guid
    assert response.json()["status"] == GwasStatus.PROCESSING.value
    mock_redis.lpush.assert_called_once()
    mock_email_service.send_submission_email.assert_called_once()

    unchanged_gwas = convert_duckdb_to_pydantic_model(GwasUpload, db.get_gwas_by_guid(test_guid))
    assert unchanged_gwas.id == old_gwas.id
    assert unchanged_gwas.status == GwasStatus.COMPLETED
    assert len(db.get_associations_by_gwas_upload_id(old_gwas.id)[0]) == old_associations_count
    assert len(db.get_coloc_pairs_by_gwas_upload_id(old_gwas.id)[0]) == old_coloc_pairs_count
    assert len(db.get_study_extractions_by_gwas_upload_id(old_gwas.id)) == old_study_extractions_count


def test_delete_gwas_not_found(test_request_data):
    response = client.request("DELETE", "/v1/gwas/bad-guid", json={"email": test_request_data["email"]})
    assert response.status_code == 404


def test_delete_gwas_wrong_email(test_guid):
    response = client.request("DELETE", f"/v1/gwas/{test_guid}", json={"email": "someone.else@email.com"})

    assert response.status_code == 403
    assert GwasDBClient().get_gwas_by_guid(test_guid) is not None


def test_delete_gwas_still_processing(test_request_data):
    with open("tests/test_data/test_upload.tsv.gz", "rb") as f:
        upload_response = client.post(
            "/v1/gwas/",
            data={"request": json.dumps(test_request_data)},
            files={"file": f},
        )
    processing_guid = upload_response.json()["guid"]
    assert upload_response.json()["status"] == GwasStatus.PROCESSING.value

    response = client.request("DELETE", f"/v1/gwas/{processing_guid}", json={"email": test_request_data["email"]})

    assert response.status_code == 409
    assert GwasDBClient().get_gwas_by_guid(processing_guid) is not None


# Must run last, since it deletes the shared test_guid upload
def test_delete_gwas_success(test_guid, mock_redis, mock_oci_service, test_request_data):
    db = GwasDBClient()
    old_gwas = convert_duckdb_to_pydantic_model(GwasUpload, db.get_gwas_by_guid(test_guid))
    assert old_gwas.status == GwasStatus.COMPLETED
    mock_redis.lpush.reset_mock()
    mock_oci_service.delete_prefix.reset_mock()

    response = client.request(
        "DELETE", f"/v1/gwas/{test_guid}", json={"email": f"  {test_request_data['email'].upper()} "}
    )

    assert response.status_code == 200
    assert client.get(f"/v1/gwas/{test_guid}").status_code == 404
    mock_oci_service.delete_prefix.assert_called_once_with(f"gwas_upload/{test_guid}/")
    assert [call.args[0] for call in mock_redis.lpush.call_args_list] == ["delete_gwas"]
    assert len(db.get_associations_by_gwas_upload_id(old_gwas.id)[0]) == 0
    assert len(db.get_coloc_pairs_by_gwas_upload_id(old_gwas.id)[0]) == 0
    assert len(db.get_study_extractions_by_gwas_upload_id(old_gwas.id)) == 0
    assert db.get_gwas_by_guid(test_guid) is None

    conn = db.connect(read_only=True)
    try:
        status = conn.execute("SELECT status FROM gwas_upload WHERE guid = ?", [test_guid]).fetchone()
    finally:
        conn.close()
    assert status[0] == GwasStatus.DELETED.value
