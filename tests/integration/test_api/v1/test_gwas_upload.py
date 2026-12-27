"""POST /v1/gwas: uploading a GWAS, and the status of an upload that is still processing."""

import json
from app.db.gwas_db import GwasDBClient
from app.models.schemas import GwasStatus, UploadTraitResponse
from tests.gwas_helpers import DUMMY_GUID, DUMMY_ID, client, get_upload, post_upload, request_data, upload_guid


def _processing_queue_items(count):
    return [json.dumps({"metadata": {"guid": f"guid-{i}", "email": "ae@email.com"}}) for i in range(count)]


def test_upload_gwas_queues_it_and_sends_a_submission_email(mock_redis, mock_oci_service, mock_email_service):
    mock_redis.lpush.reset_mock()

    response = post_upload(request_data())

    assert response.status_code == 200, response.json()
    guid = response.json()["guid"]
    assert response.json()["status"] == GwasStatus.PROCESSING.value
    assert get_upload(guid).status == GwasStatus.PROCESSING
    mock_redis.lpush.assert_called_once()
    mock_oci_service.upload_file.assert_called_once()
    mock_email_service.send_submission_email.assert_called_once()


def test_upload_gwas_is_refused_at_the_processing_limit(mock_redis):
    mock_redis.lrange.return_value = _processing_queue_items(5)
    try:
        response = post_upload(request_data())
    finally:
        mock_redis.lrange.return_value = []

    assert response.status_code == 409


def test_upload_gwas_below_the_processing_limit(mock_redis):
    mock_redis.lrange.return_value = _processing_queue_items(4)
    try:
        response = post_upload(request_data())
    finally:
        mock_redis.lrange.return_value = []

    assert response.status_code == 200


def test_upload_gwas_same_file_creates_new_guid_and_leaves_existing_results_alone(mock_redis):
    db = GwasDBClient()
    old_associations_count = len(db.get_associations_by_gwas_upload_id(DUMMY_ID)[0])
    old_coloc_pairs_count = len(db.get_coloc_pairs_by_gwas_upload_id(DUMMY_ID)[0])
    old_study_extractions_count = len(db.get_study_extractions_by_gwas_upload_id(DUMMY_ID))
    assert old_associations_count and old_coloc_pairs_count and old_study_extractions_count

    guid = upload_guid(request_data())

    assert guid != DUMMY_GUID
    unchanged = get_upload(DUMMY_GUID)
    assert unchanged.id == DUMMY_ID
    assert unchanged.status == GwasStatus.COMPLETED
    assert len(db.get_associations_by_gwas_upload_id(DUMMY_ID)[0]) == old_associations_count
    assert len(db.get_coloc_pairs_by_gwas_upload_id(DUMMY_ID)[0]) == old_coloc_pairs_count
    assert len(db.get_study_extractions_by_gwas_upload_id(DUMMY_ID)) == old_study_extractions_count


def test_get_gwas_processing_queued(mock_redis):
    guid = upload_guid(request_data())
    # GUID in main queue (waiting), not in in_progress - use side_effect for 2 lrange calls
    mock_redis.lrange.side_effect = [
        [],  # process_gwas_in_progress: empty
        [json.dumps({"metadata": {"guid": guid}})],  # process_gwas: has guid
    ]
    try:
        response = client.get(f"/v1/gwas/{guid}")
    finally:
        mock_redis.lrange.side_effect = None
        mock_redis.lrange.return_value = []

    assert response.status_code == 200
    gwas_model = UploadTraitResponse(**response.json())
    assert gwas_model.queue_status == "queued"
    assert gwas_model.queue_position == 1
    assert gwas_model.coloc_groups is None


def test_get_gwas_processing_in_progress(mock_redis):
    guid = upload_guid(request_data())
    # GUID in in_progress queue (being processed)
    mock_redis.lrange.side_effect = [
        [json.dumps({"metadata": {"guid": guid}})],  # process_gwas_in_progress: has guid
    ]
    try:
        response = client.get(f"/v1/gwas/{guid}")
    finally:
        mock_redis.lrange.side_effect = None
        mock_redis.lrange.return_value = []

    assert response.status_code == 200
    gwas_model = UploadTraitResponse(**response.json())
    assert gwas_model.queue_status == "in_progress"
    assert gwas_model.queue_position is None
