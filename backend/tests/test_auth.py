from agentia_gateway.auth import DeviceAuth, hash_token, new_token, parse_bearer


def test_parse_bearer():
    assert parse_bearer("Bearer abc") == "abc"
    assert parse_bearer("bearer abc") == "abc"
    assert parse_bearer("Basic abc") is None
    assert parse_bearer("Bearer ") is None
    assert parse_bearer(None) is None


def test_verify():
    token = new_token()
    auth = DeviceAuth(frozenset({hash_token(token)}))
    device = auth.verify(token)
    assert device and device == auth.verify(token)  # id estable
    assert auth.verify("otro") is None
    assert auth.verify("") is None
    assert auth.verify(None) is None


def test_sin_tokens_configurados_nadie_entra():
    assert DeviceAuth(frozenset()).verify("cualquiera") is None
