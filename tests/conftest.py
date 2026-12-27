from pathlib import Path
import hashlib
import shutil
import duckdb
from dotenv import load_dotenv
import pytest
from unittest.mock import Mock, patch, AsyncMock

# Always use .env.test for pytest runs, overriding any values already loaded from .env,
# so local dev .env files pointing at large/real db files never leak into tests.
# Must run before any app import, since app modules read settings at import time.
load_dotenv(Path(__file__).resolve().parent.parent / ".env.test", override=True)

from app.models.schemas import Singleton  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db.gwas_db import GwasDBClient  # noqa: E402

TEST_DATA_DIR = Path(__file__).resolve().parent / "test_data"
# The gwas_upload.db every test starts from. Tests never write to it: each gets a copy (see gwas_upload_db)
SOURCE_GWAS_UPLOAD_DB_PATH = get_settings().GWAS_UPLOAD_DB_PATH

# Variant variant_id (string key in variant_data) used for coloc_pairs → study_extraction merge tests.
proxy_variant_id_key_for_coloc_pair_merge = "5553693"

variant_data = {
    "80732": {"rsid": "rs7524102", "variant": "1:22371954", "num_studies": 55},
    "80717": {"rsid": "rs11810751", "variant": "1:22365104", "num_studies": 0},
    # Curated for merge tests (studies_small + coloc_pairs_small; pair h4 below default API threshold).
    proxy_variant_id_key_for_coloc_pair_merge: {
        "rsid": "rs28971325",
        "variant": "22:45971264 G/A",
        "num_studies": 0,
        "coloc_pair_merge_partner_study_extraction_id": 4935290,
        "coloc_pair_merge_h4_threshold": 0.75,
    },
}

# Gene whose region includes that SNP in studies_small.
gene_symbol_for_coloc_pair_merge = "WNT7B"


@pytest.fixture(scope="session")
def variants_in_studies_db():
    return variant_data


@pytest.fixture(scope="session")
def variant_coloc_pair_merge(variants_in_studies_db):
    key = proxy_variant_id_key_for_coloc_pair_merge
    row = variants_in_studies_db[key]
    return {
        "variant_id": int(key),
        "partner_study_extraction_id": row["coloc_pair_merge_partner_study_extraction_id"],
        "h4_threshold": row["coloc_pair_merge_h4_threshold"],
    }


@pytest.fixture(scope="session")
def gene_coloc_pair_merge(variant_coloc_pair_merge):
    return {
        "symbol": gene_symbol_for_coloc_pair_merge,
        "partner_study_extraction_id": variant_coloc_pair_merge["partner_study_extraction_id"],
        "h4_threshold": variant_coloc_pair_merge["h4_threshold"],
    }


@pytest.fixture(scope="session")
def variants_in_ld_db(variants_in_studies_db):
    # Reformat variant_data to the LD format { variant_id: "chr:bp" }
    return {variant_id: data["variant"] for variant_id, data in variants_in_studies_db.items()}


@pytest.fixture(scope="session")
def variants_in_grange():
    return "7:37945678-37964907"


@pytest.fixture(scope="session")
def snp_study_pairs_in_associations_db():
    return {
        "studies": [4870, 5020],
        "snps": [
            80750,
            156076,
            449749,
            598663,
            601653,
            782722,
            912733,
            1188361,
            1207496,
            1208704,
            2124941,
            2174388,
            2285209,
            2549800,
            2608076,
            2608105,
        ],
    }


@pytest.fixture(scope="session")
def snp_study_pairs_in_associations_full_db():
    return {
        "studies": [926, 927, 932],
        "snps": [80717],
    }


@pytest.fixture(scope="module", autouse=True)
def mock_redis():
    """Mock the underlying Redis connection so actual RedisClient code runs."""
    from app.db.redis import RedisClient

    mock_redis_instance = Mock()
    mock_redis_instance.lpush.return_value = None
    mock_redis_instance.get.return_value = None
    mock_redis_instance.set.return_value = None
    mock_redis_instance.delete.return_value = None
    mock_redis_instance.rpop.return_value = None
    mock_redis_instance.brpop.return_value = None
    mock_redis_instance.llen.return_value = 0
    mock_redis_instance.lrange.return_value = []
    mock_redis_instance.rpush.return_value = None
    mock_redis_instance.zadd.return_value = None
    mock_redis_instance.zrangebyscore.return_value = []
    mock_redis_instance.zremrangebyscore.return_value = None
    mock_redis_instance.zrange.return_value = []
    mock_redis_instance.zcount.return_value = 0
    mock_redis_instance.keys.return_value = []

    # Patch redis.Redis so when RedisClient creates it, it gets our mock
    with patch("app.db.redis.Redis", return_value=mock_redis_instance):
        # Clear singleton instance so it's recreated with our mocked Redis
        if RedisClient in Singleton._instances:
            del Singleton._instances[RedisClient]

        yield mock_redis_instance


@pytest.fixture(autouse=True)
def mock_redis_cache():
    """Mock Redis Client for all tests - always cache miss, stub set operations"""

    mock_redis_client = Mock()
    mock_redis_client.get_cached_data.return_value = None
    mock_redis_client.set_cached_data.return_value = None
    mock_redis_client.redis = Mock()
    mock_redis_client.redis.keys.return_value = []
    mock_redis_client.redis.delete.return_value = 0

    with (
        patch("app.services.redis_decorator.RedisClient", return_value=mock_redis_client),
        patch("app.services.studies_service.RedisClient", return_value=mock_redis_client),
    ):
        yield mock_redis_client


def _hash_small_dbs():
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in TEST_DATA_DIR.glob("*_small.db")}


@pytest.fixture(scope="session", autouse=True)
def small_dbs_are_not_modified():
    """Fails the run if any test wrote to the test data databases, rather than to its own copy."""
    before = _hash_small_dbs()
    yield
    changed = [name for name, digest in _hash_small_dbs().items() if before.get(name) != digest]
    assert not changed, f"Tests modified test data databases: {changed}"


@pytest.fixture(autouse=True)
def gwas_upload_db(tmp_path, monkeypatch):
    """
    Points the app at a fresh copy of gwas_upload_small.db for every test, so tests can write freely and don't
    depend on each other. The copy holds one completed dummy upload (see tests/gwas_helpers.py). Yields its path.
    """
    db_path = tmp_path / "gwas_upload.db"
    shutil.copyfile(SOURCE_GWAS_UPLOAD_DB_PATH, db_path)
    monkeypatch.setattr(get_settings(), "GWAS_UPLOAD_DB_PATH", str(db_path))
    yield db_path


@pytest.fixture
def empty_gwas_upload_db(gwas_upload_db):
    """The test's gwas_upload.db with every upload removed, for tests that count uploads across the whole table."""
    GwasDBClient().delete_all_gwases()
    return gwas_upload_db


@pytest.fixture
def gwas_upload_db_without_rare_results(gwas_upload_db):
    """The test's gwas_upload.db without the rare_results table, as databases created before rare results were."""
    conn = duckdb.connect(str(gwas_upload_db))
    try:
        conn.execute("DROP TABLE rare_results")
    finally:
        conn.close()
    return gwas_upload_db


@pytest.fixture(autouse=True)
def mock_email_service():
    """Mock Email Service for all tests - stubs all email operations"""
    mock_email_service_instance = Mock()
    mock_email_service_instance.send_failure_email = AsyncMock(return_value=None)
    mock_email_service_instance.send_results_email = AsyncMock(return_value=None)
    mock_email_service_instance.send_already_uploaded_email = AsyncMock(return_value=None)
    mock_email_service_instance.send_submission_email = AsyncMock(return_value=None)
    with (
        patch("app.api.v1.endpoints.gwas.EmailService", return_value=mock_email_service_instance),
        patch("app.api.v1.endpoints.info.EmailService", return_value=mock_email_service_instance),
        patch("app.services.email_service.EmailService", return_value=mock_email_service_instance),
    ):
        yield mock_email_service_instance


@pytest.fixture(autouse=True)
def mock_oci_service():
    """Mock OCI Service for all tests - stubs all OCI Object Storage operations"""

    mock_oci_service_instance = Mock()

    mock_oci_service_instance.upload_file.return_value = "mocked_object_name"
    mock_oci_service_instance.download_file.return_value = "/mocked/local/path"
    mock_oci_service_instance.delete_file.return_value = True
    mock_oci_service_instance.get_file_url.return_value = "https://mocked-url.example.com/file"
    mock_oci_service_instance.get_file.return_value = b"fake summary stat content"

    mock_oci_service_instance.bucket_name = "test_bucket"
    mock_oci_service_instance.namespace = "test_namespace"
    mock_oci_service_instance.region = "us-ashburn-1"

    with (
        patch("app.api.v1.endpoints.gwas.OCIService", return_value=mock_oci_service_instance),
        patch("app.services.oci_service.OCIService", return_value=mock_oci_service_instance),
        patch("app.services.summary_stat_service.OCIService", return_value=mock_oci_service_instance),
        patch("app.services.gwas_upload_service.OCIService", return_value=mock_oci_service_instance),
    ):
        yield mock_oci_service_instance
