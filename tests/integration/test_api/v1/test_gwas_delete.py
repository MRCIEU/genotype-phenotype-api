"""DELETE /v1/gwas/{guid}: a user deleting their upload."""

from app.db.gwas_db import GwasDBClient
from app.models.schemas import GwasStatus
from tests.gwas_helpers import (
    DUMMY_EMAIL,
    DUMMY_GUID,
    DUMMY_ID,
    assert_no_dangling_references,
    client,
    delete_upload,
    get_upload,
    request_data,
    stored_rare_results,
    upload_guid,
)


def test_delete_gwas_not_found():
    assert delete_upload("bad-guid").status_code == 404


def test_delete_gwas_wrong_email():
    response = delete_upload(DUMMY_GUID, email="someone.else@email.com")

    assert response.status_code == 403
    assert get_upload(DUMMY_GUID).status == GwasStatus.COMPLETED


def test_delete_gwas_still_processing():
    data = request_data()
    guid = upload_guid(data)

    response = delete_upload(guid, email=data["email"])

    assert response.status_code == 409
    assert get_upload(guid).status == GwasStatus.PROCESSING


def test_delete_gwas_success(mock_redis, mock_oci_service):
    db = GwasDBClient()
    assert len(db.get_coloc_groups_by_gwas_upload_id(DUMMY_ID)[0]) > 0
    assert stored_rare_results(DUMMY_ID) != []
    mock_redis.lpush.reset_mock()

    # The email is matched case-insensitively and ignoring surrounding spaces
    response = delete_upload(DUMMY_GUID, email=f"  {DUMMY_EMAIL.upper()} ")

    assert response.status_code == 200
    assert client.get(f"/v1/gwas/{DUMMY_GUID}").status_code == 404
    mock_oci_service.delete_prefix.assert_called_once_with(f"gwas_upload/{DUMMY_GUID}/")
    assert [call.args[0] for call in mock_redis.lpush.call_args_list] == ["delete_gwas"]
    assert len(db.get_associations_by_gwas_upload_id(DUMMY_ID)[0]) == 0
    assert len(db.get_coloc_groups_by_gwas_upload_id(DUMMY_ID)[0]) == 0
    assert len(db.get_coloc_pairs_by_gwas_upload_id(DUMMY_ID)[0]) == 0
    assert len(db.get_study_extractions_by_gwas_upload_id(DUMMY_ID)) == 0
    assert stored_rare_results(DUMMY_ID) == []
    assert db.get_gwas_by_guid(DUMMY_GUID) is None
    assert_no_dangling_references()

    # The row is kept as a record of the upload, marked deleted
    conn = db.connect(read_only=True)
    try:
        status = conn.execute("SELECT status FROM gwas_upload WHERE guid = ?", [DUMMY_GUID]).fetchone()
    finally:
        conn.close()
    assert status[0] == GwasStatus.DELETED.value
