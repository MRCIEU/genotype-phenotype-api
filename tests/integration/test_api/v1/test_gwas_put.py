"""PUT /v1/gwas/{guid}: the worker reporting an upload's success (with its results) or failure."""

import json
import pytest
from app.models.schemas import GwasStatus, GwasUpload, UploadTraitResponse
from tests.gwas_helpers import client, get_upload, request_data, upload_guid

# Guid baked into update_gwas_success_payload.json from when guids were a hash of the upload file.
# Guids are now random per upload, so swap it for the real one before sending the payload.
PAYLOAD_GUID = "22d5cdd8-ac0b-bb58-d2c3-c342ac8ec78b"


def success_payload(guid):
    with open("tests/test_data/update_gwas_success_payload.json", "r") as f:
        return json.loads(f.read().replace(PAYLOAD_GUID, guid))


def test_put_gwas_failure(mock_email_service):
    guid = upload_guid(request_data())
    with open("tests/test_data/update_gwas_failure_payload.json", "rb") as f:
        payload = json.load(f)

    response = client.put(f"/v1/gwas/{guid}", json=payload)

    assert response.status_code == 200, response.json()
    assert response.json()["status"] == GwasStatus.FAILED.value
    assert response.json()["message"] == payload["message"]
    assert get_upload(guid).status == GwasStatus.FAILED
    mock_email_service.send_failure_email.assert_called_once()


def test_put_gwas_not_found():
    response = client.put("/v1/gwas/bad-guid", json=success_payload("bad-guid"))

    assert response.status_code == 404


def test_put_gwas_success(mock_email_service):
    guid = upload_guid(request_data())
    payload = success_payload(guid)

    response = client.put(f"/v1/gwas/{guid}", json=payload)

    assert response.status_code == 200, response.json()
    gwas_model = GwasUpload(**response.json())
    assert gwas_model.status == GwasStatus.COMPLETED
    assert gwas_model.message == payload["message"]
    mock_email_service.send_results_email.assert_called_once()


def test_put_gwas_success_results_are_returned_by_get():
    guid = upload_guid(request_data())
    payload = success_payload(guid)
    assert client.put(f"/v1/gwas/{guid}", json=payload).status_code == 200

    response = client.get(f"/v1/gwas/{guid}?include_associations=true")

    assert response.status_code == 200
    gwas_model = UploadTraitResponse(**response.json())
    upload_id = gwas_model.trait.id
    assert gwas_model.trait.guid == guid
    assert gwas_model.trait.status == GwasStatus.COMPLETED
    assert gwas_model.trait.message == payload["message"]
    assert len(gwas_model.coloc_groups) == len(payload["coloc_groups"])
    assert len(gwas_model.coloc_pairs) == len(payload["coloc_pairs"])
    assert gwas_model.rare_results == []

    study_extraction_keys = {(se.source, se.id) for se in gwas_model.study_extractions}
    for p in gwas_model.coloc_pairs:
        assert (p.source_a, p.study_extraction_a_id) in study_extraction_keys
        assert (p.source_b, p.study_extraction_b_id) in study_extraction_keys

    upload_rows = [c for c in gwas_model.coloc_groups if c.source == "upload"]
    assert upload_rows and all(c.gwas_upload_id == upload_id and c.study_id is None for c in upload_rows)
    existing_rows = [c for c in gwas_model.coloc_groups if c.source == "existing"]
    assert existing_rows and all(c.gwas_upload_id is None for c in existing_rows)

    assert len(gwas_model.associations) == len(payload["associations"])
    for assoc, expected in zip(gwas_model.associations, payload["associations"]):
        assert assoc.variant_id is not None
        assert (assoc.source == "upload") == (assoc.gwas_upload_id == upload_id and assoc.study_id is None)
        assert assoc.beta == pytest.approx(expected["beta"])
        assert assoc.se == pytest.approx(expected["se"])
        assert assoc.p == pytest.approx(expected["p"])
