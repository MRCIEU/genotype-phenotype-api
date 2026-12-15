import duckdb

from app.db import studies_db


def _connection_to(db_path):
    return duckdb.connect(str(db_path), read_only=True)


def test_get_map_version_reads_the_gpmap_version_table(tmp_path, mocker):
    db_path = tmp_path / "studies.db"
    with duckdb.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE gpmap_version (map_version TEXT NOT NULL, created_at TIMESTAMP NOT NULL)")
        conn.execute("INSERT INTO gpmap_version VALUES ('1.0.0', now())")

    mocker.patch.object(studies_db, "get_gpm_db_connection", return_value=_connection_to(db_path))
    studies_db.get_map_version.cache_clear()
    try:
        assert studies_db.get_map_version() == "1.0.0"
    finally:
        studies_db.get_map_version.cache_clear()


def test_get_map_version_is_none_without_the_table(tmp_path, mocker):
    db_path = tmp_path / "studies.db"
    with duckdb.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE traits (id INTEGER)")

    mocker.patch.object(studies_db, "get_gpm_db_connection", return_value=_connection_to(db_path))
    studies_db.get_map_version.cache_clear()
    try:
        assert studies_db.get_map_version() is None
    finally:
        studies_db.get_map_version.cache_clear()
