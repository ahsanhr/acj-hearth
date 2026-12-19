from tests.conftest import _mongo_tls_options


def test_local_replica_set_does_not_enable_tls():
    assert _mongo_tls_options("mongodb://localhost:27017/?replicaSet=rs0") == {}


def test_explicit_tls_trusts_certifi_bundle():
    options = _mongo_tls_options("mongodb://localhost:27017/?tls=true")

    assert set(options) == {"tlsCAFile"}
    assert options["tlsCAFile"].endswith("cacert.pem")


def test_srv_uri_uses_tls_by_default():
    options = _mongo_tls_options("mongodb+srv://db.example.test/hearth")

    assert set(options) == {"tlsCAFile"}


def test_explicit_tls_false_overrides_srv_default():
    assert _mongo_tls_options("mongodb+srv://db.example.test/hearth?tls=false") == {}


def test_ssl_false_alias_does_not_enable_tls():
    assert _mongo_tls_options("mongodb://localhost:27017/?ssl=false") == {}
