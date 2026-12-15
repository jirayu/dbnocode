"""PyroDB Mongo-wire auth: credentials must use SASL PLAIN, never SCRAM.

Reported: switching to Sanwa Food (adapter ``pyrodb_mongo``) failed with
"Connect FAILED: dictionary update sequence element #0 has length 1; 2 is
required". Cause: the adapter injected ``user:api_key@host`` into the MongoDB
URI, so pymongo defaulted to SCRAM-SHA-1 and crashed parsing PyroDB's reply
(PyroDB implements SASL PLAIN only).
"""
import os
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from dsl_lib import adapters  # noqa: E402

if not adapters._HAS_PYMONGO:
    pytest.skip("pymongo not installed", allow_module_level=True)

PyroDBMongoAdapter = adapters.PyroDBMongoAdapter


def _server_up(host="127.0.0.1", port=27017):
    try:
        s = socket.create_connection((host, port), timeout=0.5)
        s.close()
        return True
    except OSError:
        return False


def test_api_key_uri_uses_plain_auth():
    a = PyroDBMongoAdapter("mongodb://127.0.0.1:27017", "SanwaFood",
                           api_key="good99a")
    url = a._mongo_url.lower()
    assert "authmechanism=plain" in url, a._mongo_url
    assert "pyrodb:good99a@" in url, a._mongo_url
    print("ok  credentials pinned to SASL PLAIN:", a._mongo_url)


def test_no_api_key_means_no_credentials(monkeypatch):
    monkeypatch.delenv("PYRODB_API_KEY", raising=False)
    a = PyroDBMongoAdapter("mongodb://127.0.0.1:27017", "SanwaFood")
    assert "@" not in a._mongo_url, a._mongo_url
    assert "authmechanism" not in a._mongo_url.lower(), a._mongo_url
    print("ok  no api_key -> anonymous URI:", a._mongo_url)


def test_existing_query_string_keeps_plain_param():
    a = PyroDBMongoAdapter(
        "mongodb://127.0.0.1:27017/?serverSelectionTimeoutMS=2000",
        "SanwaFood", api_key="k")
    url = a._mongo_url
    assert url.count("?") == 1, url
    assert "authMechanism=PLAIN" in url, url
    assert "serverSelectionTimeoutMS=2000" in url, url
    print("ok  existing query preserved:", url)


@pytest.mark.skipif(not _server_up(), reason="PyroDB Mongo wire not running")
def test_live_connect_with_api_key():
    a = PyroDBMongoAdapter("mongodb://127.0.0.1:27017", "SanwaFood",
                           api_key="good99a")
    try:
        a.connect()
        assert isinstance(a.get_table_names(), list)
    finally:
        a.disconnect()
    print("ok  live connect with api_key works (PLAIN)")


if __name__ == "__main__":
    test_api_key_uri_uses_plain_auth()
    test_no_api_key_means_no_credentials()
    test_existing_query_string_keeps_plain_param()
    if _server_up():
        test_live_connect_with_api_key()
    else:
        print("skip live connect (PyroDB Mongo wire not running)")
    print("ALL PYRODB MONGO AUTH TESTS PASSED")
