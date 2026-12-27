"""GET /v1/gwas/{guid} for a completed upload, read from the dummy upload in gwas_upload_small.db."""

import pytest
from app.models.schemas import GwasStatus, UploadTraitResponse
from tests.gwas_helpers import DUMMY_GUID, DUMMY_ID, DUMMY_NAME, client

# What the dummy upload holds
NUM_COLOC_GROUP_ROWS = 675
NUM_UPLOAD_COLOC_GROUP_ROWS = 41
NUM_COLOC_PAIRS = 481
NUM_RARE_RESULT_ROWS = 302
NUM_UPLOAD_RARE_RESULT_ROWS = 64
NUM_UPLOAD_STUDY_EXTRACTIONS = 105
NUM_ASSOCIATIONS = 959


@pytest.fixture
def dummy_results() -> UploadTraitResponse:
    response = client.get(f"/v1/gwas/{DUMMY_GUID}?include_associations=true")
    assert response.status_code == 200, response.json()
    return UploadTraitResponse(**response.json())


def test_get_gwas_not_found():
    assert client.get("/v1/gwas/nonexistent-guid").status_code == 404


def test_get_gwas_returns_the_upload_without_its_email(dummy_results):
    assert dummy_results.trait.guid == DUMMY_GUID
    assert dummy_results.trait.id == DUMMY_ID
    assert dummy_results.trait.name == DUMMY_NAME
    assert dummy_results.trait.status == GwasStatus.COMPLETED
    assert dummy_results.trait.email is None
    assert dummy_results.queue_status is None


def test_get_gwas_returns_all_results(dummy_results):
    assert len(dummy_results.coloc_groups) == NUM_COLOC_GROUP_ROWS
    assert len(dummy_results.coloc_pairs) == NUM_COLOC_PAIRS
    assert len(dummy_results.rare_results) == NUM_RARE_RESULT_ROWS
    assert len(dummy_results.associations) == NUM_ASSOCIATIONS
    upload_extractions = [e for e in dummy_results.study_extractions if e.source == "upload"]
    assert len(upload_extractions) == NUM_UPLOAD_STUDY_EXTRACTIONS


def test_get_gwas_without_associations_leaves_them_out():
    response = client.get(f"/v1/gwas/{DUMMY_GUID}")
    assert response.status_code == 200
    assert response.json()["associations"] is None


def test_every_referenced_study_extraction_is_returned(dummy_results):
    """Each coloc group, coloc pair side and rare result resolves to a study_extractions row of the same source."""
    study_extraction_keys = {(e.source, e.id) for e in dummy_results.study_extractions}
    referenced = (
        {(c.source, c.study_extraction_id) for c in dummy_results.coloc_groups}
        | {(p.source_a, p.study_extraction_a_id) for p in dummy_results.coloc_pairs}
        | {(p.source_b, p.study_extraction_b_id) for p in dummy_results.coloc_pairs}
        | {(r.source, r.study_extraction_id) for r in dummy_results.rare_results if r.study_extraction_id}
    )
    assert referenced - study_extraction_keys == set()


def test_coloc_group_sources(dummy_results):
    upload_rows = [c for c in dummy_results.coloc_groups if c.source == "upload"]
    existing_rows = [c for c in dummy_results.coloc_groups if c.source == "existing"]

    assert len(upload_rows) == NUM_UPLOAD_COLOC_GROUP_ROWS
    assert all(c.gwas_upload_id == DUMMY_ID and c.study_id is None for c in upload_rows)
    assert all(c.trait_name == DUMMY_NAME for c in upload_rows)
    assert len(existing_rows) == NUM_COLOC_GROUP_ROWS - NUM_UPLOAD_COLOC_GROUP_ROWS
    assert all(c.gwas_upload_id is None and c.study_id is not None for c in existing_rows)
    # Every group has the upload in it
    assert {c.coloc_group_id for c in existing_rows} <= {c.coloc_group_id for c in upload_rows}


def test_rare_result_sources(dummy_results):
    upload_rows = [r for r in dummy_results.rare_results if r.source == "upload"]
    existing_rows = [r for r in dummy_results.rare_results if r.source == "existing"]

    assert len(upload_rows) == NUM_UPLOAD_RARE_RESULT_ROWS
    assert all(r.gwas_upload_id == DUMMY_ID and r.study_id is None for r in upload_rows)
    assert all(r.trait_name == DUMMY_NAME and r.study.endswith("-rare") for r in upload_rows)
    assert len(existing_rows) == NUM_RARE_RESULT_ROWS - NUM_UPLOAD_RARE_RESULT_ROWS
    # GP map rows link to their trait page
    assert all(r.gwas_upload_id is None and r.study_id and r.trait_id and r.trait_name for r in existing_rows)
    assert all(r.display_snp and r.rsid and r.ld_block for r in dummy_results.rare_results)
    assert any(r.gene for r in dummy_results.rare_results)
    # Every group has the upload's rare half in it
    assert {r.rare_result_group_id for r in existing_rows} <= {r.rare_result_group_id for r in upload_rows}


def test_association_sources(dummy_results):
    for association in dummy_results.associations:
        assert association.source in ("existing", "upload")
        if association.source == "upload":
            assert association.gwas_upload_id == DUMMY_ID and association.study_id is None
        else:
            assert association.gwas_upload_id is None and association.study_id is not None
    assert len({(a.variant_id, a.source, a.study_id, a.gwas_upload_id) for a in dummy_results.associations}) == len(
        dummy_results.associations
    ), "one association per variant and study"


def test_get_gwas_summary_stats(mock_oci_service):
    response = client.get(f"/v1/gwas/{DUMMY_GUID}/summary-stats")

    assert response.status_code == 200
    mock_oci_service.get_file.assert_called_once_with(f"gwas_upload/{DUMMY_GUID}/gwas_with_lbfs.tsv.gz")
    assert (
        response.headers["Content-Disposition"]
        == 'attachment; filename="gpmap_Dummy_GWAS_upload_gwas_with_lbfs.tsv.gz"'
    )
    assert response.content == b"fake summary stat content"


def test_get_gwas_summary_stats_not_found():
    assert client.get("/v1/gwas/bad-guid/summary-stats").status_code == 404
