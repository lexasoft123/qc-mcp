"""Offline Cortex Cloud HTTP contract checks; no account, network or device."""
import io
import json
import os
import struct
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from qc_mcp.cloud import CloudClient, CloudError  # noqa: E402


class Response:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class HTTP:
    """Record real urllib Requests and serve explicit ordered fake replies."""
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, request, *, timeout):
        assert timeout > 0
        self.requests.append(request)
        assert self.responses, f"unexpected request: {request.method} {request.full_url}"
        reply = self.responses.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Response(reply)

    def last(self):
        request = self.requests[-1]
        url = urlsplit(request.full_url)
        body = json.loads(request.data) if request.data else None
        return request.method, url.path, parse_qs(url.query), body


PROFILE = {"username": "ownername"}
CAPTURE = {"id": "capture-id", "type": "neural_capture", "author_id": "author-id",
           "author_username": "ownername", "owner_username": "ownername",
           "name": "Original", "description": "Keep", "tags": ["clean"],
           "metadata": {"device_type": "amp_head", "instrument_type": "guitar", "version": 2,
                        "unknown_field": {"nested_key": "preserve"}}}


def expect_error(fn, text=None):
    try:
        fn()
    except CloudError as error:
        if text:
            assert text.lower() in str(error).lower(), str(error)
        return str(error)
    raise AssertionError("expected CloudError")


def test_https_verifies_and_has_root_certificates():
    """On a Mac without its own root certificates the sign-in failed at once: certifi's are loaded there."""
    import ssl
    from qc_mcp import cloud
    context = cloud._tls_context()
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    if sys.platform == "darwin":
        assert context.cert_store_stats()["x509_ca"] > 50
    handlers = CloudClient(session_store=None)._opener.handlers
    https = [h for h in handlers if isinstance(h, cloud.urllib.request.HTTPSHandler)]
    assert len(https) == 1 and https[0]._context.verify_mode == ssl.CERT_REQUIRED


def test_an_unverified_certificate_is_not_called_a_network_failure():
    import ssl
    for error in (URLError(ssl.SSLCertVerificationError("private diagnostic")),
                  ssl.SSLCertVerificationError("private diagnostic")):
        said = expect_error(lambda: CloudClient(opener=HTTP(error), access_token="account-secret").search(),
                            "certificate")
        assert "private" not in said and "account-secret" not in said


def test_login_posts_credentials_and_never_returns_tokens():
    http = HTTP({"access_token": "login-secret", "refresh_token": "refresh-secret"})
    client = CloudClient(opener=http)
    result = client.login("person@example.com", "password-secret")
    method, path, _, body = http.last()
    assert (method, path) == ("POST", "/api/v1/user/signin")
    assert body == {"username": "person@example.com", "password": "password-secret"}
    assert "login-secret" not in repr(result)
    assert "refresh-secret" not in repr(result)
    assert "password-secret" not in repr(result)
    assert "login-secret" not in repr(client.status())


def test_auth_headers_are_sent_only_to_fixed_cloud_api():
    http = HTTP(PROFILE)
    client = CloudClient(opener=http, access_token="test-access-secret")
    client.profile()
    request = http.requests[-1]
    assert urlsplit(request.full_url).netloc == "cloud-api.neuraldsp.com"
    headers = {k.lower(): v for k, v in request.header_items()}
    assert headers["authorization"] == "Bearer test-access-secret"
    assert headers["x-cloud-api-client-type"] == "web-cloud"
    assert headers["user-agent"].split("/")[0] == "qc-mcp"


def test_user_profile_encodes_username_as_a_single_path_segment():
    http = HTTP(PROFILE)
    client = CloudClient(opener=http, access_token="token")
    client.profile("name@example.com")
    assert http.last()[1] == "/api/v1/users/name%40example.com"


def test_path_controls_and_empty_ids_are_rejected_before_network():
    http = HTTP()
    client = CloudClient(opener=http, access_token="token")
    for value in ("", "..", "../profile", "x?admin=true", "x#secret", "x\nheader", "x y"):
        expect_error(lambda value=value: client.product(value))
    assert not http.requests


def test_profile_nested_credentials_are_redacted():
    http = HTTP({**PROFILE, "nested": {"access_token": "hidden-access",
                "refresh_token": "hidden-refresh", "password": "hidden-password"}})
    client = CloudClient(opener=http, access_token="token")
    result = client.profile()
    assert result["username"] == "ownername"
    for secret in ("hidden-access", "hidden-refresh", "hidden-password"):
        assert secret not in repr(result), repr(result)


def test_invalid_search_arguments_do_not_make_requests():
    http = HTTP()
    client = CloudClient(opener=http, access_token="token")
    for kwargs in ({"category": "unknown"}, {"page": -1}, {"size": 0},
                   {"size": 51}, {"sort_dir": "sideways"}):
        expect_error(lambda kwargs=kwargs: client.search(**kwargs))
    assert not http.requests


def test_http_errors_do_not_expose_remote_response_or_tokens():
    error = HTTPError("https://cloud-api.neuraldsp.com/api/v1/user/profile", 500,
                      "private-token", {}, io.BytesIO(b'{"message":"private-password"}'))
    http = HTTP(error)
    client = CloudClient(opener=http, access_token="private-access")
    message = expect_error(client.profile)
    for secret in ("private-token", "private-password", "private-access"):
        assert secret not in message, message
    assert "500" in message


def test_network_failures_are_cloud_errors_without_transport_secrets():
    http = HTTP(URLError("password=private-password"))
    client = CloudClient(opener=http, access_token="token")
    message = expect_error(client.profile)
    assert "private-password" not in message


def test_search_categories_pagination_and_author_filter_match_api():
    http = HTTP({"items": []}, {"items": []}, {"items": []})
    client = CloudClient(opener=http, access_token="token")
    for category, route in (("presets", "preset"), ("captures", "neuralCapture"),
                            ("users", "user")):
        client.search(category=category, query="Fender & Vox", page=2, size=10)
        method, path, params, _ = http.last()
        assert (method, path) == ("GET", "/search/v1/for/" + route)
        assert params["query"] == ["Fender & Vox"]
        assert params["page"] == ["2"] and params["size"] == ["10"]
        assert params["sortDir"] == ["descending"]

    http.responses.append({"items": []})
    client.search(category="captures", username="artist", captureVersion=2)
    params = http.last()[2]
    assert params["ownedBy"] == ["artist"]
    assert params["captureVersion"] == ["2"]


def test_own_capture_scope_uses_owned_by_me_and_authentication():
    http = HTTP({"items": []})
    client = CloudClient(opener=http, access_token="token")
    client.search(category="captures", scope="owned")
    assert http.last()[2]["ownedByMe"] == ["true"]
    expect_error(lambda: client.search(category="captures", username="artist", scope="owned"))
    assert len(http.requests) == 1


def test_download_queues_product_instead_of_fetching_binary_data():
    http = HTTP({"queued": True})
    client = CloudClient(opener=http, access_token="token")
    assert client.queue_download("capture-id") == {"queued": True}
    assert http.last() == ("POST", "/api/v1/user/downloaded_products/capture-id", {}, None)


def test_expired_access_token_refreshes_without_bearer_then_retries_once():
    expired = HTTPError("https://cloud-api.neuraldsp.com/api/v1/user/profile", 401,
                        "expired", {}, io.BytesIO(b"{}"))
    http = HTTP(expired, {"access_token": "new-private-token"}, PROFILE)
    client = CloudClient(opener=http, access_token="old-private-token")
    assert client.profile() == PROFILE
    assert len(http.requests) == 3
    refresh = http.requests[1]
    assert refresh.method == "POST"
    assert urlsplit(refresh.full_url).path == "/api/v1/user/refresh_token"
    assert refresh.data is None
    assert "authorization" not in {k.lower() for k, _ in refresh.header_items()}
    headers = {k.lower(): v for k, v in http.requests[2].header_items()}
    assert headers["authorization"] == "Bearer new-private-token"


def test_malformed_refresh_does_not_retry_with_invalid_credentials():
    expired = HTTPError("https://cloud-api.neuraldsp.com/api/v1/user/profile", 401,
                        "expired", {}, io.BytesIO(b"{}"))
    http = HTTP(expired, {"access_token": 123})
    client = CloudClient(opener=http, access_token="old-token")
    expect_error(client.profile, "expired")
    assert len(http.requests) == 2
    assert client.status()["authenticated"] is False


def test_verified_status_refreshes_and_distinguishes_rejection_from_outage():
    def expired():
        return HTTPError("https://cloud-api.neuraldsp.com/api/v1/user/profile", 401,
                         "expired", {}, io.BytesIO())

    http = HTTP(expired(), {"access_token": "fresh"}, PROFILE)
    client = CloudClient(opener=http, access_token="old")
    assert client.status()["authenticated"] and not http.requests
    assert client.status(verify=True)["authenticated"] and len(http.requests) == 3

    http = HTTP(expired(), URLError("offline"))
    client = CloudClient(opener=http, access_token="old")
    status = client.status(verify=True)
    assert status["authenticated"] and "error" in status
    assert client.status()["authenticated"]

    http = HTTP(expired(), expired())
    client = CloudClient(opener=http, access_token="old")
    status = client.status(verify=True)
    assert not status["authenticated"] and "error" not in status
    assert not client.status()["authenticated"]


def test_follow_and_unfollow_use_observed_methods_and_validate_input():
    http = HTTP({}, {})
    client = CloudClient(opener=http, access_token="token")
    client.follow("artist")
    assert http.last()[:2] == ("PUT", "/api/v1/user/followings/artist")
    client.follow("artist", enabled=False)
    assert http.last()[:2] == ("DELETE", "/api/v1/user/followings/artist")
    expect_error(lambda: client.follow("artist", enabled="false"))
    assert len(http.requests) == 2


def test_metadata_update_preserves_unedited_values_and_nested_fields():
    http = HTTP(CAPTURE, PROFILE, {"updated": True})
    client = CloudClient(opener=http, access_token="token")
    assert client.update_capture("capture-id", name=" New name ", instrument_type="bass") == {"updated": True}
    method, path, _, body = http.last()
    assert (method, path) == ("PUT", "/api/v1/user/products/capture-id/metadata")
    assert body["name"] == "New name"
    assert body["description"] == "Keep" and body["tags"] == ["clean"]
    assert body["metadata"] == {**CAPTURE["metadata"], "instrument_type": "bass"}
    assert CAPTURE["metadata"]["instrument_type"] == "guitar"


def test_legacy_metadata_update_uses_wire_keys_without_aliases():
    legacy = {
        **{key: value for key, value in CAPTURE.items() if key not in {"author_id", "author_username"}},
        "authorId": "author-id",
        "authorUsername": "ownername",
        "metadata": {
            "deviceType": "amp_combo", "device_type": "amp_head", "instrumentType": "guitar",
            "version": 2, "unknownField": {"nestedKey": "preserve"},
        },
    }
    http = HTTP(legacy, {"userId": "author-id", "username": "ownername"}, {"updated": True},
                legacy, PROFILE, {"updated": True})
    client = CloudClient(opener=http, access_token="token")
    client.update_capture("capture-id", description="Updated")
    assert http.last()[3]["metadata"] == {
        "device_type": "amp_head", "instrument_type": "guitar", "version": 2,
        "unknownField": {"nestedKey": "preserve"},
    }
    client.update_capture("capture-id", device_type="cab")
    assert http.last()[3]["metadata"]["device_type"] == "cab"
    assert "deviceType" not in http.last()[3]["metadata"]


def test_capture_writes_reject_foreign_or_missing_ownership():
    owned_by_profile = {**PROFILE, "user_id": "different-author-id"}
    cases = (
        ({**CAPTURE, "author_username": "foreign-author"}, PROFILE, "own"),
        ({**CAPTURE, "author_id": None, "author_username": None}, PROFILE, "own"),
        (CAPTURE, owned_by_profile, "own"),
        (CAPTURE, {**PROFILE, "userId": "different-author-id"}, "own"),
        ({**CAPTURE, "authorId": "different-author-id"}, PROFILE, "conflicting"),
        ({**CAPTURE, "authorUsername": "foreign-author"}, PROFILE, "conflicting"),
    )
    for product, profile, error in cases:
        for operation in ("update", "publish", "unpublish", "delete"):
            http = HTTP(product, profile)
            client = CloudClient(opener=http, access_token="token")
            if operation == "update":
                call = lambda: client.update_capture("capture-id", description="Changed")
            elif operation == "delete":
                call = lambda: client.delete_capture("capture-id")
            else:
                call = lambda: client.publish_capture("capture-id", operation == "publish")
            expect_error(call, error)
            assert len(http.requests) == 2
            assert all(r.method == "GET" for r in http.requests)


def test_capture_writes_reject_presets_before_mutation():
    http = HTTP({**CAPTURE, "type": "preset"})
    client = CloudClient(opener=http, access_token="token")
    expect_error(lambda: client.delete_capture("capture-id"), "capture")
    assert len(http.requests) == 1 and http.requests[0].method == "GET"


def test_capture_metadata_validation_precedes_network():
    http = HTTP()
    client = CloudClient(opener=http, access_token="token")
    for kwargs in ({}, {"name": ""}, {"name": "x" * 33},
                   {"tags": ["same", "same"]}, {"tags": [1]},
                   {"description": "x" * 1001}, {"device_type": "unknown"},
                   {"instrument_type": "unknown"}):
        expect_error(lambda kwargs=kwargs: client.update_capture("capture-id", **kwargs))
    assert not http.requests


def test_publish_unpublish_and_delete_use_owned_product_routes():
    for operation, method, suffix in (("publish", "POST", "/publish"),
                                      ("unpublish", "DELETE", "/publish"),
                                      ("delete", "DELETE", "")):
        http = HTTP(CAPTURE, PROFILE, {})
        client = CloudClient(opener=http, access_token="token")
        if operation == "delete":
            client.delete_capture("capture-id")
        else:
            client.publish_capture("capture-id", operation == "publish")
        assert http.last() == (method, "/api/v1/user/products/capture-id" + suffix, {}, None)


def test_preset_visibility_checks_the_type_and_the_owner():
    preset = {**CAPTURE, "id": "preset-id", "type": "preset"}
    for published, method in ((True, "POST"), (False, "DELETE")):
        http = HTTP(preset, PROFILE, {})
        CloudClient(opener=http, access_token="token").publish_preset("preset-id", published)
        assert http.last() == (method, "/api/v1/user/products/preset-id/publish", {}, None)
    http = HTTP(CAPTURE)
    expect_error(lambda: CloudClient(opener=http, access_token="token").publish_preset("capture-id"), "preset")
    http = HTTP({**preset, "author_username": "someoneelse"}, PROFILE)
    expect_error(lambda: CloudClient(opener=http, access_token="token").publish_preset("preset-id"), "own")
    assert all(r.method == "GET" for r in http.requests)


def test_home_feed_irs_and_people_routes():
    home = {"sections": [
        {"title": "Staff Picks", "entries": [{"title": "Pack", "description": "Text", "products": [
            {"productId": "p1", "name": "One", "type": "preset", "authorUsername": "a", "images": ["big"]}]}]},
        {"title": "Featured Users", "entries": [{"type": "user", "username": "a", "followers": 3}]}]}
    http = HTTP(home, home, home, {}, {}, [], [])
    client = CloudClient(opener=http, access_token="token")
    assert client.home() == {"sections": [{"title": "Staff Picks", "entries": 1},
                                          {"title": "Featured Users", "entries": 1}]}
    assert client.home("staff picks") == {"title": "Staff Picks", "entries": [
        {"title": "Pack", "description": "Text", "products": [
            {"id": "p1", "name": "One", "type": "preset", "author": "a"}]}]}
    assert client.home("Featured Users")["entries"] == [{"username": "a", "type": "user"}]
    assert http.last()[:2] == ("GET", "/homefeed/v1")
    client.feed()
    assert http.last()[1] == "/search/v1/for/product" and http.last()[2]["byFollowing"] == ["true"]
    client.my_irs()
    assert http.last()[1] == "/search/v1/for/impulseResponse" and http.last()[2]["ownedByMe"] == ["true"]
    client.people("friends")
    assert http.last()[1] == "/api/v1/user/friends"
    expect_error(lambda: client.people("friends", page=1), "page 0")
    client.people("followers", "artist", page=1)
    assert http.last()[1:3] == ("/api/v1/users/artist/followers", {"page": ["1"], "size": ["50"]})
    for call in (lambda: client.people("everyone"), lambda: client.people("followers"), lambda: client.feed(size=51)):
        expect_error(call)
    assert len(http.requests) == 7


def ir_wav(encoding=1):
    fmt = struct.pack("<HHIIHH", encoding, 1, 48000, 192000, 4, 32)
    body = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<If", 4, 0.5)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def test_ir_upload_sends_the_file_once_and_explains_refusals():
    wav = ir_wav()
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "My cab.wav"
        path.write_bytes(wav)
        http = HTTP({"id": "ir-id", "name": "My cab"})
        assert CloudClient(opener=http, access_token="token").upload_ir(path)["id"] == "ir-id"
        request = http.requests[0]
        assert request.method == "POST" and request.full_url.endswith("/api/v1/user/products/impulse_response")
        kind, boundary = request.get_header("Content-type").split("; boundary=")
        assert kind == "multipart/form-data" and request.data.count(b"--" + boundary.encode()) == 2
        assert b'name="file"; filename="My cab.wav"' in request.data and wav in request.data
        for code, text in ((409, "already has"), (412, "no room")):
            refused = HTTPError("https://cloud-api.neuraldsp.com", code, "", {}, io.BytesIO(b""))
            expect_error(lambda: CloudClient(opener=HTTP(refused), access_token="token").upload_ir(path), text)
        path.write_bytes(ir_wav(3))
        expired = HTTPError("https://cloud-api.neuraldsp.com", 401, "", {}, io.BytesIO(b""))
        http = HTTP(expired, {"access_token": "new"}, {"id": "ir-id"})
        CloudClient(opener=http, access_token="token", session_store=None).upload_ir(path)
        first, refresh, retry = http.requests
        assert first.data == retry.data and ir_wav(3) in retry.data
        assert first.get_header("Content-type") == retry.get_header("Content-type")
        assert refresh.full_url.endswith("/refresh_token")
        http = HTTP()
        client = CloudClient(opener=http, access_token="token")
        for bad in (b"RIFF\x04\x00\x00\x00WAVE", wav[:-1], ir_wav(7), b"X" * 5_000_001, b"not audio"):
            path.write_bytes(bad)
            expect_error(lambda: client.upload_ir(path))
        if hasattr(os, "mkfifo"):
            fifo = Path(directory) / "stream.wav"
            os.mkfifo(fifo)
            expect_error(lambda: client.upload_ir(fifo), "regular")
        for bad in (path, Path(directory) / "missing.wav", Path(directory) / "notes.txt"):
            expect_error(lambda bad=bad: client.upload_ir(bad))
        assert not http.requests


def test_explicit_session_persistence_is_private_and_logout_clears_it():
    with tempfile.TemporaryDirectory() as directory:
        session = Path(directory) / "cloud-session.json"
        http = HTTP({"access_token": "saved-private-token"}, {})
        client = CloudClient(opener=http, session_file=session)
        client.login("person@example.com", "password", persist=True)
        assert session.exists()
        if os.name != "nt":
            assert session.stat().st_mode & 0o077 == 0
        restored = CloudClient(opener=HTTP(PROFILE), session_file=session)
        assert restored.profile() == PROFILE
        assert "saved-private-token" not in repr(restored.status())
        client.logout()
        assert not session.exists()
        assert not client.status()["authenticated"]


def test_persistence_requires_explicit_login_option_and_configured_path():
    with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
        session = Path(directory) / "cloud-session.json"
        http = HTTP({"access_token": "memory-only-token"})
        client = CloudClient(opener=http, session_file=session)
        client.login("person@example.com", "password")
        assert not session.exists()
        assert not client.status()["session_persisted"]
        no_path_http = HTTP()
        no_path = CloudClient(opener=no_path_http)
        expect_error(lambda: no_path.login("person@example.com", "password", persist=True), "session")
        assert not no_path_http.requests


def test_missing_login_and_authentication_fail_before_network():
    with patch.dict(os.environ, {}, clear=True):
        http = HTTP()
        client = CloudClient(opener=http)
        expect_error(client.login)
        expect_error(client.profile, "log in")
        assert not http.requests


if __name__ == "__main__":
    import traceback
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    ok = 0
    for fn in fns:
        try:
            fn(); ok += 1; print(f"PASS {fn.__name__}")
        except Exception:
            print(f"FAIL {fn.__name__}"); traceback.print_exc()
    print(f"\n{ok}/{len(fns)} passed")
    sys.exit(0 if ok == len(fns) else 1)
