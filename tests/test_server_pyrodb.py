"""dbnocode-server and PyroDB: the proxy must stay out of PyroDB's way.

PyroDB is itself a database server (HTTP 8087 / Mongo wire 27017), so dbnocode
connects to it directly. Before this guard the proxy tried to serve PyroDB
companies as if they were SQLite: it opened a local .db file, then failed to
bind the port PyroDB already owns (or died on the GUI dialog - see
test_server_dialog.py).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402

COMPANIES = [
    {"company": "SQLiteCo", "db_url": "ws://127.0.0.1:8081",
     "db_name": "x"},
    {"company": "PyroCo", "adapter": "pyrodb",
     "db_url": "http://localhost:8087", "db_name": "NittoSeiko"},
    {"company": "PyroMongo", "adapter": "pyrodb_mongo",
     "db_url": "mongodb://localhost:27017", "db_name": "SnackyUS"},
]


def test_remote_companies_exclude_pyrodb():
    names = [c["company"] for _i, c in server.get_remote_companies(COMPANIES)]
    assert names == ["SQLiteCo"], names
    print("ok  only ws backends are proxied:", names)


def test_pyrodb_display_shows_its_endpoint():
    assert server._company_database_display(COMPANIES[1]) == \
        "http://localhost:8087/NittoSeiko"
    assert server._company_database_display(COMPANIES[2]) == \
        "mongodb://localhost:27017/SnackyUS"
    print("ok  status shows the real PyroDB endpoint")


def test_start_server_refuses_pyrodb_without_side_effects():
    old_dir = server.DATA_DIR
    tmp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_tmp_data")
    os.makedirs(tmp, exist_ok=True)
    server.DATA_DIR = tmp
    try:
        before = set(os.listdir(tmp))
        started = server.start_server(dict(COMPANIES[1]))
        after = set(os.listdir(tmp))
        assert started is False, started
        assert after == before, f"start created files: {after - before}"
        print("ok  start_server refuses PyroDB and creates no local db")
    finally:
        server.DATA_DIR = old_dir
        for name in os.listdir(tmp):
            try:
                os.remove(os.path.join(tmp, name))
            except OSError:
                pass
        os.rmdir(tmp)


def test_connect_backend_rejects_pyrodb():
    for company in COMPANIES[1:]:
        try:
            server._connect_backend(dict(company))
        except ValueError as exc:
            assert "directly" in str(exc)
        else:
            raise AssertionError("_connect_backend accepted a PyroDB company")
    print("ok  _connect_backend refuses PyroDB instead of opening SQLite")


def test_status_marks_pyrodb_direct(capsys):
    server._quiet = False
    server.show_status(COMPANIES)
    out = capsys.readouterr().out
    assert "DIRECT" in out, out
    assert "http://localhost:8087/NittoSeiko" in out, out
    print("ok  CLI status table marks PyroDB rows DIRECT")


def test_companies_file_lookup_finds_the_project_config():
    found = server.find_companies_file()
    assert found and found.endswith("remote_connections.json"), found
    # The first search directory is always the working directory.
    assert server._config_search_dirs()[0] == os.getcwd()
    print("ok  companies file lookup:", found)


def test_frozen_exe_looks_next_to_and_above_itself():
    import sys
    from unittest import mock

    fake_exe = os.path.join(os.getcwd(), "dist", "dbnocode-server-dir",
                            "dbnocode-server-dir.exe")
    with mock.patch.object(sys, "frozen", True, create=True), \
            mock.patch.object(sys, "executable", fake_exe):
        dirs = server._config_search_dirs()
    assert os.path.dirname(fake_exe) in dirs, dirs      # exe folder
    assert os.path.join(os.getcwd(), "dist") in dirs, dirs
    assert os.getcwd() in dirs, dirs                    # project root
    print("ok  frozen exe searches exe dir, dist and project root")


if __name__ == "__main__":
    test_remote_companies_exclude_pyrodb()
    test_pyrodb_display_shows_its_endpoint()
    test_start_server_refuses_pyrodb_without_side_effects()
    test_connect_backend_rejects_pyrodb()
    test_companies_file_lookup_finds_the_project_config()
    test_frozen_exe_looks_next_to_and_above_itself()
    print("ALL SERVER PYRODB TESTS PASSED")
